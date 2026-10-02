"""Stock Coffee account layer: Firebase Authentication + PostgreSQL user data.

This module deliberately stays separate from the large market applications. It
adds account-scoped APIs to a Flask app while leaving anonymous/free browsing
unchanged.
"""
from __future__ import annotations

import json
import os
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from typing import Any

import psycopg2
from psycopg2.extras import Json, RealDictCursor
from flask import jsonify, request

from eps_forecast_metrics import future_eps_cagr

_FIREBASE_APP = None


def _database_url() -> str:
    return (os.environ.get("DATABASE_URL") or "").strip()


def _db_conn():
    url = _database_url()
    if not url:
        raise RuntimeError("DATABASE_URL is not configured")
    return psycopg2.connect(url)


def _init_schema() -> None:
    """Create additive account tables. Safe to call repeatedly."""
    statements = [
        """
        CREATE TABLE IF NOT EXISTS member_users (
            id uuid PRIMARY KEY,
            firebase_uid text UNIQUE NOT NULL,
            email text,
            display_name text,
            avatar_url text,
            role text NOT NULL DEFAULT 'user',
            plan text NOT NULL DEFAULT 'free',
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            last_login_at timestamptz
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS member_subscriptions (
            id uuid PRIMARY KEY,
            user_id uuid NOT NULL REFERENCES member_users(id) ON DELETE CASCADE,
            provider text NOT NULL,
            provider_subscription_id text,
            plan text NOT NULL,
            status text NOT NULL,
            current_period_start timestamptz,
            current_period_end timestamptz,
            cancel_at_period_end boolean NOT NULL DEFAULT false,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE(provider, provider_subscription_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS watchlist_items (
            user_id uuid NOT NULL REFERENCES member_users(id) ON DELETE CASCADE,
            market text NOT NULL,
            symbol text NOT NULL,
            metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, market, symbol)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS member_state (
            user_id uuid NOT NULL REFERENCES member_users(id) ON DELETE CASCADE,
            market text NOT NULL,
            state_key text NOT NULL,
            payload jsonb NOT NULL DEFAULT '{}'::jsonb,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, market, state_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS saved_screeners (
            user_id uuid NOT NULL REFERENCES member_users(id) ON DELETE CASCADE,
            market text NOT NULL,
            preset_id text NOT NULL,
            name text NOT NULL,
            slot text NOT NULL,
            conditions jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, market, preset_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS price_alerts (
            id uuid PRIMARY KEY,
            user_id uuid NOT NULL REFERENCES member_users(id) ON DELETE CASCADE,
            market text NOT NULL,
            code text NOT NULL,
            name text NOT NULL DEFAULT '',
            target_price numeric(18,4) NOT NULL,
            tolerance_pct numeric(8,4) NOT NULL DEFAULT 2,
            push_subscription jsonb,
            status text NOT NULL DEFAULT 'active',
            expires_at date NOT NULL,
            last_triggered_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_price_alerts_active
        ON price_alerts (market, status, expires_at)
        """,
    ]
    with _db_conn() as conn:
        with conn.cursor() as cur:
            for sql in statements:
                cur.execute(sql)
        conn.commit()


def _firebase_client_config() -> dict[str, str]:
    mapping = {
        "apiKey": "FIREBASE_API_KEY",
        "authDomain": "FIREBASE_AUTH_DOMAIN",
        "projectId": "FIREBASE_PROJECT_ID",
        "appId": "FIREBASE_APP_ID",
        "messagingSenderId": "FIREBASE_MESSAGING_SENDER_ID",
    }
    return {
        out: os.environ.get(env, "").strip()
        for out, env in mapping.items()
        if os.environ.get(env, "").strip()
    }


def _firebase_ready() -> bool:
    cfg = _firebase_client_config()
    return all(cfg.get(k) for k in ("apiKey", "authDomain", "projectId", "appId"))


def _firebase_admin_app():
    global _FIREBASE_APP
    if _FIREBASE_APP is not None:
        return _FIREBASE_APP

    import firebase_admin
    from firebase_admin import credentials

    raw = (os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON") or "").strip()
    if raw:
        info = json.loads(raw)
        cred = credentials.Certificate(info)
        _FIREBASE_APP = firebase_admin.initialize_app(cred)
    else:
        project_id = (os.environ.get("FIREBASE_PROJECT_ID") or "").strip() or None
        opts = {"projectId": project_id} if project_id else None
        _FIREBASE_APP = firebase_admin.initialize_app(options=opts)
    return _FIREBASE_APP


def _verify_id_token(token: str) -> dict[str, Any]:
    from firebase_admin import auth

    _firebase_admin_app()
    return auth.verify_id_token(token)


def _bearer_token() -> str:
    raw = request.headers.get("Authorization", "")
    if not raw.lower().startswith("bearer "):
        return ""
    return raw.split(None, 1)[1].strip()


def _auth_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        token = _bearer_token()
        if not token:
            return jsonify(error="authentication required"), 401
        try:
            claims = _verify_id_token(token)
        except Exception:
            return jsonify(error="invalid or expired authentication token"), 401
        request.firebase_claims = claims
        return fn(*args, **kwargs)
    return wrapped


def _private_research_allowlists() -> tuple[set[str], set[str]]:
    """Return normalized private-research emails and Firebase UIDs.

    Accept common deployment-console input shapes such as:
    - owner@example.com
    - "owner@example.com"
    - PRIVATE_RESEARCH_EMAILS=owner@example.com
    - newline / semicolon / comma separated values

    Any value containing "@" is matched as an email; other values are treated
    as Firebase UIDs. Empty or malformed entries are ignored.
    """
    raw_values = []
    for env_name in ("PRIVATE_RESEARCH_EMAILS", "PRIVATE_RESEARCH_UIDS"):
        raw = (os.environ.get(env_name) or "").strip()
        if not raw:
            continue
        for part in raw.replace("\n", ",").replace(";", ",").split(","):
            value = part.strip().strip('"').strip("'").strip()
            if not value:
                continue
            if "=" in value:
                key, maybe_value = value.split("=", 1)
                if key.strip() in ("PRIVATE_RESEARCH_EMAILS", "PRIVATE_RESEARCH_UIDS"):
                    value = maybe_value.strip().strip('"').strip("'").strip()
            if value:
                raw_values.append(value)
    allowed_emails = {x.lower() for x in raw_values if "@" in x}
    allowed_uids = {x for x in raw_values if "@" not in x}
    return allowed_emails, allowed_uids


def _private_research_configured() -> bool:
    allowed_emails, allowed_uids = _private_research_allowlists()
    return bool(allowed_emails or allowed_uids)


def _private_research_allowed(claims: dict[str, Any]) -> bool:
    """Fail-closed owner allowlist for licensed/private research data."""
    email = str(claims.get("email") or "").strip().lower()
    uid = str(claims.get("uid") or claims.get("sub") or "").strip()
    allowed_emails, allowed_uids = _private_research_allowlists()
    return bool((email and email in allowed_emails) or (uid and uid in allowed_uids))


def _clean_symbol(value: Any) -> str:
    return str(value or "").strip().upper()[:20]


def _clean_name(value: Any, max_len: int = 80) -> str:
    return str(value or "").strip()[:max_len]


def _upsert_user(claims: dict[str, Any]) -> dict[str, Any]:
    uid = str(claims.get("uid") or claims.get("sub") or "").strip()
    if not uid:
        raise ValueError("Firebase token has no uid")
    email = claims.get("email")
    name = claims.get("name")
    picture = claims.get("picture")
    with _db_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                INSERT INTO member_users
                    (id, firebase_uid, email, display_name, avatar_url, last_login_at)
                VALUES (%s, %s, %s, %s, %s, now())
                ON CONFLICT (firebase_uid) DO UPDATE SET
                    email = EXCLUDED.email,
                    display_name = COALESCE(EXCLUDED.display_name, member_users.display_name),
                    avatar_url = COALESCE(EXCLUDED.avatar_url, member_users.avatar_url),
                    last_login_at = now(),
                    updated_at = now()
                RETURNING id, firebase_uid, email, display_name, avatar_url, role, plan,
                          created_at, last_login_at
                """,
                (str(uuid.uuid4()), uid, email, name, picture),
            )
            row = dict(cur.fetchone())
        conn.commit()
    return row


def _current_user() -> dict[str, Any]:
    return _upsert_user(request.firebase_claims)


def _jsonify_user(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for key, value in list(out.items()):
        if isinstance(value, (datetime, date)):
            out[key] = value.isoformat()
        elif isinstance(value, uuid.UUID):
            out[key] = str(value)
    return out


def _plan_limits(plan: str) -> dict[str, int]:
    if plan and plan.lower() not in {"free", "guest"}:
        return {"watchlist": 100, "screeners": 100, "alerts": 100}
    return {"watchlist": 10, "screeners": 20, "alerts": 3}


def _load_state(user_id: str, market: str, key: str, default: Any):
    with _db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT payload FROM member_state WHERE user_id=%s AND market=%s AND state_key=%s",
                (user_id, market, key),
            )
            row = cur.fetchone()
    return row[0] if row else default


def _save_state(user_id: str, market: str, key: str, payload: Any) -> None:
    with _db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO member_state (user_id, market, state_key, payload, updated_at)
                VALUES (%s, %s, %s, %s, now())
                ON CONFLICT (user_id, market, state_key) DO UPDATE SET
                    payload=EXCLUDED.payload, updated_at=now()
                """,
                (user_id, market, key, Json(payload)),
            )
        conn.commit()


def attach_member_api(app, *, market: str = "tw", market_module=None) -> None:
    """Attach Firebase-backed account APIs to one market Flask app."""
    market = (market or "tw").strip().lower()

    @app.get("/api/account/config")
    def account_config():
        cfg = _firebase_client_config()
        return jsonify(
            enabled=_firebase_ready(),
            firebase=cfg,
            market=market,
            login_methods={"google": True, "emailPassword": True},
        )

    @app.get("/api/account/me")
    @_auth_required
    def account_me():
        try:
            _init_schema()
            user = _current_user()
            return jsonify(ok=True, user=_jsonify_user(user), limits=_plan_limits(user.get("plan")))
        except RuntimeError as exc:
            return jsonify(ok=False, error=str(exc)), 503

    if market == "tw" and market_module is not None:
        @app.get("/api/account/tw-eps-forecast/<symbol>")
        @_auth_required
        def account_tw_eps_forecast(symbol):
            symbol = _clean_symbol(symbol)
            if not symbol.isdigit() or len(symbol) != 4:
                return jsonify(ok=False, error="invalid Taiwan stock symbol"), 400
            stocks = list(market_module.get_top_stocks(300))[:300]
            allowed = {str(row[0]) for row in stocks if row}
            if symbol not in allowed:
                return jsonify(ok=False, error="symbol is outside the top-300 universe"), 404
            return jsonify(ok=True, data=market_module.get_tw_eps_forecast(symbol) or {})

        @app.get("/api/account/tw-eps-coverage")
        @_auth_required
        def account_tw_eps_coverage():
            data = market_module.tw_eps_forecast_coverage()
            return jsonify(ok=True, data=data)

    if market == "us" and market_module is not None:
        @app.get("/api/account/private-research-access")
        @_auth_required
        def account_private_research_access():
            allowed_emails, allowed_uids = _private_research_allowlists()
            claims = request.firebase_claims
            email = str(claims.get("email") or "").strip().lower()
            uid = str(claims.get("uid") or claims.get("sub") or "").strip()
            configured = bool(allowed_emails or allowed_uids)
            allowed = bool(
                configured
                and ((email and email in allowed_emails) or (uid and uid in allowed_uids))
            )
            return jsonify(
                ok=True,
                allowed=allowed,
                configured=configured,
                matched_by=(
                    "email" if email and email in allowed_emails
                    else "uid" if uid and uid in allowed_uids
                    else None
                ),
                allowlist_email_count=len(allowed_emails),
                allowlist_uid_count=len(allowed_uids),
                signed_in_email_present=bool(email),
                signed_in_uid_present=bool(uid),
            )

        @app.get("/api/account/semiconductor-2x-signal")
        @_auth_required
        def account_semiconductor_2x_signal():
            if not _private_research_configured():
                return jsonify(
                    ok=False,
                    error="private research allowlist is not configured",
                    code="private_research_not_configured",
                ), 503
            if not _private_research_allowed(request.firebase_claims):
                return jsonify(
                    ok=False,
                    error="private research access denied",
                    code="private_research_access_denied",
                ), 403
            try:
                payload = market_module.get_semiconductor_2x_signal() or {}
            except Exception as exc:
                return jsonify(
                    ok=False,
                    error="semiconductor strategy data unavailable: %s" % type(exc).__name__,
                    code="semiconductor_2x_data_unavailable",
                ), 503
            return jsonify(ok=True, data=payload)

        @app.get("/api/account/eps-forecast/<symbol>")
        @_auth_required
        def account_eps_forecast(symbol):
            if not _private_research_configured():
                return jsonify(
                    ok=False,
                    error="private research allowlist is not configured",
                    code="private_research_not_configured",
                ), 503
            if not _private_research_allowed(request.firebase_claims):
                return jsonify(
                    ok=False,
                    error="private research access denied",
                    code="private_research_access_denied",
                ), 403
            symbol = _clean_symbol(symbol)
            universe = market_module._load_cache("universe.json", None) or []
            allowed = {
                str(row.get("symbol") or "").upper()
                for row in list(universe)[:300]
                if row.get("symbol")
            }
            if symbol not in allowed:
                return jsonify(ok=False, error="symbol is outside the top-300 universe"), 404
            # Authorized private research requests may fill a missing cache immediately.
            # This avoids making the owner wait for the daily top-300 background rotation.
            payload = market_module.get_eps_forecast(symbol, allow_network=False) or {}
            if not payload.get("estimates"):
                payload = market_module.get_eps_forecast(
                    symbol, max_age_hours=0, allow_network=True
                ) or {}
            return jsonify(ok=True, data=payload)

        @app.get("/api/account/eps-coverage")
        @_auth_required
        def account_eps_coverage():
            if not _private_research_configured():
                return jsonify(
                    ok=False,
                    error="private research allowlist is not configured",
                    code="private_research_not_configured",
                ), 503
            if not _private_research_allowed(request.firebase_claims):
                return jsonify(
                    ok=False,
                    error="private research access denied",
                    code="private_research_access_denied",
                ), 403

            universe = market_module._load_cache("universe.json", None) or []
            rows = []
            provider_counts = {}
            covered = 0
            for rank, stock in enumerate(list(universe)[:300], 1):
                symbol = str(stock.get("symbol") or "").upper()
                if not symbol:
                    continue
                payload = market_module.get_eps_forecast(symbol, allow_network=False) or {}
                estimates = payload.get("estimates") or []
                provider = str(payload.get("provider") or payload.get("source") or "").strip()
                has_data = bool(estimates)
                if has_data:
                    covered += 1
                    key = provider or "unknown"
                    provider_counts[key] = provider_counts.get(key, 0) + 1
                fiscal_years = []
                for estimate in estimates[:3]:
                    year = estimate.get("fiscal_year") or estimate.get("fiscal_end")
                    if year not in (None, ""):
                        fiscal_years.append(str(year))
                rows.append({
                    "rank": rank,
                    "symbol": symbol,
                    "name": stock.get("name") or symbol,
                    "name_zh": market_module.zh_company(symbol, stock.get("name") or symbol),
                    "has_data": has_data,
                    "provider": provider or None,
                    "source": payload.get("source"),
                    "fetched_at": payload.get("fetched_at"),
                    "source_updated_at": payload.get("source_updated_at"),
                    "estimate_count": len(estimates),
                    "fiscal_years": fiscal_years,
                    **future_eps_cagr(estimates, datetime.now(timezone.utc).year),
                })

            total = len(rows)
            return jsonify(
                ok=True,
                data={
                    "covered": covered,
                    "missing": max(0, total - covered),
                    "total": total,
                    "coverage_pct": round((covered / total * 100), 1) if total else 0,
                    "provider_counts": provider_counts,
                    "rows": rows,
                },
            )

    @app.route("/api/account/watchlist", methods=["GET", "PUT"])
    @_auth_required
    def account_watchlist():
        try:
            _init_schema()
            user = _current_user()
            user_id = str(user["id"])
            if request.method == "GET":
                with _db_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            SELECT symbol
                            FROM watchlist_items
                            WHERE user_id=%s AND market=%s
                            ORDER BY created_at, symbol
                            """,
                            (user_id, market),
                        )
                        symbols = [r[0] for r in cur.fetchall()]
                positions = _load_state(user_id, market, "risk_positions", {})
                return jsonify(ok=True, symbols=symbols, risk_positions=positions)

            data = request.get_json(silent=True) or {}
            raw_symbols = data.get("symbols") or []
            seen = set()
            symbols = []
            for raw in raw_symbols:
                symbol = _clean_symbol(raw)
                if symbol and symbol not in seen:
                    seen.add(symbol)
                    symbols.append(symbol)
            limit = _plan_limits(user.get("plan"))["watchlist"]
            if len(symbols) > limit:
                return jsonify(ok=False, error=f"watchlist limit is {limit}"), 400

            positions = data.get("risk_positions")
            if not isinstance(positions, dict):
                positions = {}
            positions = {
                _clean_symbol(k): v
                for k, v in positions.items()
                if _clean_symbol(k) in seen and isinstance(v, dict)
            }

            with _db_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM watchlist_items WHERE user_id=%s AND market=%s",
                        (user_id, market),
                    )
                    for symbol in symbols:
                        cur.execute(
                            """
                            INSERT INTO watchlist_items (user_id, market, symbol)
                            VALUES (%s, %s, %s)
                            """,
                            (user_id, market, symbol),
                        )
                conn.commit()
            _save_state(user_id, market, "risk_positions", positions)
            return jsonify(ok=True, symbols=symbols, risk_positions=positions)
        except RuntimeError as exc:
            return jsonify(ok=False, error=str(exc)), 503

    @app.route("/api/account/screeners", methods=["GET", "PUT"])
    @_auth_required
    def account_screeners():
        try:
            _init_schema()
            user = _current_user()
            user_id = str(user["id"])

            if request.method == "GET":
                with _db_conn() as conn:
                    with conn.cursor(cursor_factory=RealDictCursor) as cur:
                        cur.execute(
                            """
                            SELECT preset_id, name, slot, conditions, updated_at
                            FROM saved_screeners
                            WHERE user_id=%s AND market=%s
                            ORDER BY created_at, preset_id
                            """,
                            (user_id, market),
                        )
                        rows = cur.fetchall()
                presets = []
                for row in rows:
                    conditions = dict(row["conditions"] or {})
                    conditions.update({
                        "id": row["preset_id"],
                        "name": row["name"],
                        "slot": row["slot"],
                    })
                    presets.append(conditions)
                return jsonify(ok=True, presets=presets)

            data = request.get_json(silent=True) or {}
            raw_presets = data.get("presets") or []
            if not isinstance(raw_presets, list):
                return jsonify(ok=False, error="presets must be a list"), 400
            limit = _plan_limits(user.get("plan"))["screeners"]
            if len(raw_presets) > limit:
                return jsonify(ok=False, error=f"screener limit is {limit}"), 400

            cleaned = []
            seen = set()
            for raw in raw_presets:
                if not isinstance(raw, dict):
                    continue
                preset_id = _clean_name(raw.get("id") or uuid.uuid4().hex, 80)
                if not preset_id or preset_id in seen:
                    continue
                seen.add(preset_id)
                name = _clean_name(raw.get("name") or "Preset", 40)
                slot = _clean_name(raw.get("slot") or "1", 20)
                conditions = {
                    str(k): v
                    for k, v in raw.items()
                    if k not in {"id", "name", "slot"}
                }
                cleaned.append((preset_id, name, slot, conditions))

            with _db_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM saved_screeners WHERE user_id=%s AND market=%s",
                        (user_id, market),
                    )
                    for preset_id, name, slot, conditions in cleaned:
                        cur.execute(
                            """
                            INSERT INTO saved_screeners
                                (user_id, market, preset_id, name, slot, conditions)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            (user_id, market, preset_id, name, slot, Json(conditions)),
                        )
                conn.commit()
            return jsonify(ok=True, count=len(cleaned))
        except RuntimeError as exc:
            return jsonify(ok=False, error=str(exc)), 503

    @app.route("/api/account/alerts", methods=["GET", "POST"])
    @_auth_required
    def account_alerts():
        try:
            _init_schema()
            user = _current_user()
            user_id = str(user["id"])
            if request.method == "GET":
                with _db_conn() as conn:
                    with conn.cursor(cursor_factory=RealDictCursor) as cur:
                        cur.execute(
                            """
                            SELECT id, code, name, target_price, expires_at
                            FROM price_alerts
                            WHERE user_id=%s AND market=%s
                              AND status='active' AND expires_at >= CURRENT_DATE
                            ORDER BY created_at
                            """,
                            (user_id, market),
                        )
                        rows = cur.fetchall()
                return jsonify([
                    {
                        "id": str(r["id"]),
                        "code": r["code"],
                        "name": r["name"],
                        "price": float(r["target_price"]),
                        "expires": r["expires_at"].isoformat(),
                    }
                    for r in rows
                ])

            data = request.get_json(silent=True) or {}
            code = _clean_symbol(data.get("code"))
            name = _clean_name(data.get("name"), 80)
            try:
                target = float(data.get("price"))
            except (TypeError, ValueError):
                target = 0
            if not code or target <= 0:
                return jsonify(ok=False, error="資料不完整"), 400

            limit = _plan_limits(user.get("plan"))["alerts"]
            with _db_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT count(*)
                        FROM price_alerts
                        WHERE user_id=%s AND market=%s
                          AND status='active' AND expires_at >= CURRENT_DATE
                        """,
                        (user_id, market),
                    )
                    active = int(cur.fetchone()[0])
                    if active >= limit:
                        return jsonify(ok=False, error=f"目前方案最多設定 {limit} 檔提醒"), 400

                    alert_id = str(uuid.uuid4())
                    expires = date.today() + timedelta(days=90)
                    sub = data.get("subscription")
                    cur.execute(
                        """
                        INSERT INTO price_alerts
                            (id, user_id, market, code, name, target_price,
                             tolerance_pct, push_subscription, expires_at)
                        VALUES (%s, %s, %s, %s, %s, %s, 2, %s, %s)
                        """,
                        (
                            alert_id,
                            user_id,
                            market,
                            code,
                            name,
                            target,
                            Json(sub) if isinstance(sub, dict) else None,
                            expires,
                        ),
                    )
                conn.commit()
            return jsonify(ok=True, id=alert_id, expires=expires.isoformat())
        except RuntimeError as exc:
            return jsonify(ok=False, error=str(exc)), 503

    @app.delete("/api/account/alerts/<alert_id>")
    @_auth_required
    def account_alert_delete(alert_id):
        try:
            _init_schema()
            user = _current_user()
            with _db_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        DELETE FROM price_alerts
                        WHERE id=%s AND user_id=%s AND market=%s
                        """,
                        (alert_id, str(user["id"]), market),
                    )
                conn.commit()
            return jsonify(ok=True)
        except (ValueError, RuntimeError):
            return jsonify(ok=False, error="invalid alert"), 400

    @app.post("/api/account/alerts/check")
    def account_alert_check():
        """Cron endpoint. Sends at most one push per alert per Taipei calendar day."""
        expected = (os.environ.get("ALERT_CRON_SECRET") or "").strip()
        supplied = request.headers.get("X-Cron-Secret", "")
        if not expected or not secrets.compare_digest(expected, supplied):
            return jsonify(error="forbidden"), 403
        if market_module is None or not hasattr(market_module, "_get_day_closes"):
            return jsonify(ok=False, error="market price provider unavailable"), 503

        try:
            _init_schema()
            now_tpe = market_module._tpe_now()
            closes = market_module._get_day_closes(now_tpe)
            if not closes:
                return jsonify(ok=True, checked=0, sent=0, note="no close data")

            with _db_conn() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT id, code, name, target_price, tolerance_pct,
                               push_subscription, last_triggered_at
                        FROM price_alerts
                        WHERE market=%s AND status='active'
                          AND expires_at >= CURRENT_DATE
                        """,
                        (market,),
                    )
                    alerts = cur.fetchall()

            checked = len(alerts)
            sent = 0
            today_tpe = now_tpe.date()
            for alert in alerts:
                close = closes.get(alert["code"])
                if close is None:
                    continue
                target = float(alert["target_price"])
                tolerance = float(alert["tolerance_pct"] or 2) / 100.0
                if target <= 0 or abs(float(close) - target) / target > tolerance:
                    continue

                last = alert["last_triggered_at"]
                if last is not None:
                    if last.tzinfo is None:
                        last = last.replace(tzinfo=timezone.utc)
                    if (last.astimezone(timezone(timedelta(hours=8))).date()
                            == today_tpe):
                        continue

                body = (
                    f"{alert['code']} {alert['name']} 今日收盤 {close}，"
                    f"已進入目標價 {target:g} 的 ±{tolerance * 100:g}% 範圍"
                )
                subscription = alert["push_subscription"]
                pushed = False
                if subscription and hasattr(market_module, "_send_push"):
                    pushed = bool(market_module._send_push(
                        subscription, "台股到價提醒", body
                    ))
                if pushed:
                    sent += 1
                    with _db_conn() as conn:
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                UPDATE price_alerts
                                SET last_triggered_at=now(), updated_at=now()
                                WHERE id=%s
                                """,
                                (str(alert["id"]),),
                            )
                        conn.commit()
            return jsonify(ok=True, checked=checked, sent=sent)
        except RuntimeError as exc:
            return jsonify(ok=False, error=str(exc)), 503
