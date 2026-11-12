"""六科講義（/study/）的公開編輯、待審核准與版本。

任何人都能送出編輯，不需登入，用的是與註解相同的 X-Study-Token（瀏覽器第一次
載入頁面時產生、存在 localStorage）。送出的編輯只是「待審」，不會立刻改動講義；
只有站長用自己的 Google 帳號登入並核准後，才會成為下一版。

版本放在哪裡
  講義的原始檔是 static/study/handouts/<id>.md，一份一個檔案，所以 GitHub 的提交
  歷史就是講義的版本歷史。核准時若伺服器設了 GITHUB_TOKEN，會直接把該檔案提交到
  GitHub；沒設時版本只先存在本機資料庫，API 會回 synced=false，等有人把檔案同步
  進 repo。還原只開放最近兩個版本，再舊的請到 GitHub 上處理。提交失敗時版本仍會成立，
  只是標成 synced=false；修好權杖後可以對最新的那一版按補推，不必重做一次編輯。

  index.html 內嵌的講義內容由 scripts/build_study_page.py 從這些檔案重建。核准後
  到重建、部署之間，頁面靠 /api/study/overrides 取得已核准但尚未重建進頁面的版本，
  所以核准完立刻看得到新內容。比對的基準是 index.html 內嵌的那一份，不是磁碟上的
  原始檔：原始檔會先被 GitHub 的自動部署更新，index.html 要重建後才會跟上。

環境變數（都沒設時，網站只會收集待審編輯，不會有人能核准）
  STUDY_OWNER_EMAIL     站長的 Google 帳號，可用逗號分隔多個
  GOOGLE_CLIENT_ID      Google Identity Services 用戶端 ID，前端登入按鈕與後端驗證共用
  GITHUB_TOKEN          有這個 repo 內容寫入權的 token
  GITHUB_REPO           預設 Ricardo-svg001/stock-coffee
  GITHUB_BRANCH         預設 main
  STUDY_SESSION_SECRET  登入簽章用；未設定時每次啟動隨機產生，伺服器重啟後要重新登入
"""
import base64
import difflib
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import requests
from flask import jsonify, make_response, request

DB_PATH = None            # register() 設定；測試可直接覆寫
HANDOUT_DIR = None        # register() 設定
PAGE_PATH = None          # register() 設定：index.html，用來判斷頁面內嵌的是哪一版
COOKIE = "study_owner"
SESSION_HOURS = 12
MAX_BODY = 200_000        # 單份講義上限，目前最長的一份約 2.7 萬字
MAX_PENDING_PER_HANDOUT = 20
MAX_PENDING_TOTAL = 300
KEEP_VERSIONS = 50        # 本機保留的版本數，超過的只留在 GitHub
RESTORE_WINDOW = 2        # 只開放還原最近兩個版本
WRITE_LIMIT = 10
WRITE_WINDOW = 600
GITHUB_API = "https://api.github.com"
TOKENINFO = "https://oauth2.googleapis.com/tokeninfo"

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_HID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_hits = defaultdict(deque)
_lock = threading.Lock()
_SESSION_SECRET = (os.environ.get("STUDY_SESSION_SECRET") or secrets.token_urlsafe(32)).encode()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS edits(
  id TEXT PRIMARY KEY, hid TEXT NOT NULL, body TEXT NOT NULL, base_sha TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '', owner TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL,
  decided_at TEXT NOT NULL DEFAULT '', decided_by TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS edits_hid ON edits(hid, status);
CREATE TABLE IF NOT EXISTS versions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, hid TEXT NOT NULL, n INTEGER NOT NULL, body TEXT NOT NULL,
  summary TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '', approved_by TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'edit', commit_sha TEXT NOT NULL DEFAULT '',
  commit_url TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS versions_hid ON versions(hid, n);
"""


@contextmanager
def _db():
    path = Path(DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(_SCHEMA)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _err(code, message, status=400):
    resp = jsonify({"error": code, "message": message})
    resp.status_code = status
    return resp


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _token():
    tok = request.headers.get("X-Study-Token", "")
    return tok if _TOKEN_RE.match(tok) else ""


def _owner_hash(tok):
    return hashlib.sha256(("study-edits:" + tok).encode("utf-8")).hexdigest()[:32]


def _client_ip():
    return (request.headers.get("CF-Connecting-IP")
            or (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            or request.remote_addr or "?")


def _rate_limited():
    now = time.monotonic()
    ip = _client_ip()
    with _lock:
        q = _hits[ip]
        while q and now - q[0] > WRITE_WINDOW:
            q.popleft()
        if len(q) >= WRITE_LIMIT:
            return True
        q.append(now)
        if len(_hits) > 5000:
            for k in [k for k, v in _hits.items() if not v or now - v[-1] > WRITE_WINDOW]:
                _hits.pop(k, None)
    return False


# ---------------------------------------------------------------- 站長身分

def owner_emails():
    raw = os.environ.get("STUDY_OWNER_EMAIL", "")
    return [e.strip().lower() for e in raw.split(",") if e.strip()]


def google_client_id():
    return os.environ.get("GOOGLE_CLIENT_ID", "").strip()


def _sign(value):
    return hmac.new(_SESSION_SECRET, value.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def _make_cookie(email):
    exp = str(int(time.time()) + SESSION_HOURS * 3600)
    body = email + "|" + exp
    return body + "|" + _sign(body)


def current_owner():
    """登入中的站長 email；沒登入或簽章過期時回空字串。"""
    raw = request.cookies.get(COOKIE, "")
    parts = raw.split("|")
    if len(parts) != 3:
        return ""
    email, exp, sig = parts
    if not hmac.compare_digest(sig, _sign(email + "|" + exp)):
        return ""
    if not exp.isdigit() or int(exp) < time.time():
        return ""
    return email if email.lower() in owner_emails() else ""


def _verify_google(credential):
    """用 Google 的 tokeninfo 驗 ID token；回傳 (email, 錯誤訊息)。"""
    cid = google_client_id()
    if not cid:
        return "", "伺服器還沒設定 GOOGLE_CLIENT_ID，無法用 Google 登入。"
    if not owner_emails():
        return "", "伺服器還沒設定 STUDY_OWNER_EMAIL，沒有人能核准版本。"
    try:
        r = requests.get(TOKENINFO, params={"id_token": credential}, timeout=10)
    except requests.RequestException:
        return "", "無法連線 Google 驗證服務，請稍後再試。"
    if r.status_code != 200:
        return "", "Google 登入憑證無效。"
    data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if data.get("aud") != cid:
        return "", "這個登入憑證不是發給本站的。"
    if str(data.get("email_verified", "")).lower() not in ("true", "1"):
        return "", "這個 Google 帳號尚未驗證電子郵件。"
    try:
        if int(data.get("exp", 0)) < time.time():
            return "", "登入憑證已過期，請重新登入。"
    except (TypeError, ValueError):
        return "", "登入憑證格式不正確。"
    email = (data.get("email") or "").strip()
    if email.lower() not in owner_emails():
        return "", "這個 Google 帳號沒有核准版本的權限。"
    return email, ""


# ---------------------------------------------------------------- 講義內容

def _file_path(hid):
    return Path(HANDOUT_DIR) / (hid + ".md")


def _split(text):
    end = text.index("\n---\n", 3)
    return json.loads(text[4:end]), text[end + 5:]


def read_file(hid):
    """回傳 (meta, body)；檔案不存在時回 (None, None)。"""
    path = _file_path(hid)
    if not _HID_RE.match(hid) or not path.is_file():
        return None, None
    try:
        return _split(path.read_text(encoding="utf-8"))
    except (ValueError, json.JSONDecodeError):
        return None, None


def _write_file(hid, body):
    meta, _ = read_file(hid)
    if meta is None:
        return False
    try:
        _file_path(hid).write_text(
            "---\n" + json.dumps(meta, ensure_ascii=False, indent=2) + "\n---\n" + body,
            encoding="utf-8")
    except OSError:
        return False   # 容器內可能是唯讀；版本仍在資料庫與 GitHub
    return True


_PAGE_BLOCK = re.compile(r'<script id="handout-data" type="application/json">(.*?)</script>', re.S)
_page_cache = {"key": None, "bodies": {}}


def embedded_bodies():
    """index.html 內嵌的講義內容；以檔案的 mtime 與大小當快取鍵，只在換版時重讀。"""
    if not PAGE_PATH:
        return {}
    path = Path(PAGE_PATH)
    try:
        st = path.stat()
    except OSError:
        return {}
    key = (st.st_mtime_ns, st.st_size)
    if _page_cache["key"] != key:
        bodies = {}
        try:
            m = _PAGE_BLOCK.search(path.read_text(encoding="utf-8"))
            if m:
                bodies = {h["id"]: h.get("body", "") for h in json.loads(m.group(1)).get("handouts", [])}
        except (OSError, ValueError, KeyError, TypeError):
            bodies = {}
        _page_cache.update(key=key, bodies=bodies)
    return _page_cache["bodies"]


def reference_body(hid):
    """頁面現在顯示的內容：以 index.html 內嵌的為準，沒有這一份時退回原始檔。"""
    embedded = embedded_bodies()
    if hid in embedded:
        return embedded[hid]
    _, body = read_file(hid)
    return body


def current_body(conn, hid):
    """目前生效的內容：有已核准的版本就用它，否則用檔案。"""
    row = conn.execute("SELECT body FROM versions WHERE hid=? ORDER BY n DESC LIMIT 1", (hid,)).fetchone()
    if row is not None:
        return row["body"]
    _, body = read_file(hid)
    return body


def _next_n(conn, hid):
    row = conn.execute("SELECT MAX(n) AS m FROM versions WHERE hid=?", (hid,)).fetchone()
    return (row["m"] or 0) + 1


# ---------------------------------------------------------------- GitHub

def github_conf():
    return (os.environ.get("GITHUB_TOKEN", "").strip(),
            os.environ.get("GITHUB_REPO", "Ricardo-svg001/stock-coffee").strip(),
            os.environ.get("GITHUB_BRANCH", "main").strip())


def commit_to_github(hid, body, message):
    """把講義檔案提交到 GitHub；回傳 (commit_sha, commit_url, 錯誤訊息)。"""
    token, repo, branch = github_conf()
    if not token:
        return "", "", "伺服器未設定 GITHUB_TOKEN，版本先存在本機。"
    meta, _ = read_file(hid)
    if meta is None:
        return "", "", "找不到這份講義的原始檔。"
    path = "static/study/handouts/%s.md" % hid
    text = "---\n" + json.dumps(meta, ensure_ascii=False, indent=2) + "\n---\n" + body
    head = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"}
    url = "%s/repos/%s/contents/%s" % (GITHUB_API, repo, path)
    try:
        cur = requests.get(url, params={"ref": branch}, headers=head, timeout=15)
        sha = cur.json().get("sha") if cur.status_code == 200 else None
        payload = {"message": message, "branch": branch,
                   "content": base64.b64encode(text.encode("utf-8")).decode("ascii")}
        if sha:
            payload["sha"] = sha
        put = requests.put(url, json=payload, headers=head, timeout=20)
    except requests.RequestException:
        return "", "", "連線 GitHub 失敗，版本先存在本機。"
    if put.status_code not in (200, 201):
        detail = ""
        try:
            detail = str(put.json().get("message") or "")[:120]
        except ValueError:
            pass
        if put.status_code in (401, 403, 404):
            detail = (detail + "　" if detail else "") + "請確認權杖對這個 repo 有 Contents 的寫入權、且尚未過期。"
        return "", "", "GitHub 回應 %d%s，版本先存在本機。" % (
            put.status_code, ("：" + detail) if detail else "")
    info = put.json().get("commit", {})
    return info.get("sha", ""), info.get("html_url", ""), ""


# ---------------------------------------------------------------- 序列化

def _edit_json(row, mine_owner, is_owner):
    out = {"id": row["id"], "hid": row["hid"], "summary": row["summary"], "author": row["author"],
           "status": row["status"], "createdAt": row["created_at"], "baseSha": row["base_sha"],
           "chars": len(row["body"]), "mine": bool(mine_owner) and hmac.compare_digest(row["owner"], mine_owner)}
    if row["decided_at"]:
        out["decidedAt"] = row["decided_at"]
    if is_owner:
        out["decidedBy"] = row["decided_by"]
    return out


def _version_json(row, latest_n):
    return {"n": row["n"], "summary": row["summary"], "author": row["author"],
            "source": row["source"], "createdAt": row["created_at"],
            "commit": row["commit_sha"][:7], "commitUrl": row["commit_url"],
            "synced": bool(row["commit_sha"]), "current": row["n"] == latest_n,
            "restorable": latest_n - RESTORE_WINDOW <= row["n"] < latest_n,
            "chars": len(row["body"])}


def _diff(old, new, hid):
    lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(),
                                      fromfile=hid + "（目前）", tofile=hid + "（編輯後）",
                                      lineterm="", n=2))
    return "\n".join(lines[:600])


# ---------------------------------------------------------------- 路由

def register(app, data_root, handout_dir, page_path):
    global DB_PATH, HANDOUT_DIR, PAGE_PATH
    DB_PATH = Path(data_root) / "study" / "edits.db"
    HANDOUT_DIR = Path(handout_dir)
    PAGE_PATH = Path(page_path)

    def _no_store(resp):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        return resp

    def _need_owner():
        email = current_owner()
        if not email:
            return None, _err("forbidden", "只有站長登入後才能做這個動作。", 403)
        return email, None

    @app.get("/api/study/me")
    def study_me():
        email = current_owner()
        token, _, _ = github_conf()
        return _no_store(jsonify({
            "owner": bool(email), "email": email,
            "googleClientId": google_client_id(),
            "loginReady": bool(google_client_id() and owner_emails()),
            "canCommit": bool(token),
        }))

    @app.post("/api/study/auth/google")
    def study_login():
        payload = request.get_json(silent=True) or {}
        credential = payload.get("credential")
        if not isinstance(credential, str) or not 20 < len(credential) < 4000:
            return _err("invalid", "登入資料不正確。")
        if _rate_limited():
            return _err("rate_limited", "嘗試太頻繁，請十分鐘後再試。", 429)
        email, bad = _verify_google(credential)
        if bad:
            return _err("denied", bad, 403)
        resp = _no_store(jsonify({"owner": True, "email": email}))
        resp.set_cookie(COOKIE, _make_cookie(email), max_age=SESSION_HOURS * 3600,
                        httponly=True, samesite="Lax", secure=request.is_secure, path="/")
        return resp

    @app.post("/api/study/auth/logout")
    def study_logout():
        resp = _no_store(jsonify({"owner": False}))
        resp.delete_cookie(COOKIE, path="/")
        return resp

    @app.get("/api/study/overrides")
    def study_overrides():
        """已核准但還沒重建進 index.html 的講義內容。"""
        out = {}
        with _db() as conn:
            rows = conn.execute(
                "SELECT v.hid, v.n, v.body, v.created_at FROM versions v "
                "JOIN (SELECT hid, MAX(n) AS m FROM versions GROUP BY hid) t "
                "ON v.hid=t.hid AND v.n=t.m").fetchall()
            pend = dict(conn.execute(
                "SELECT hid, COUNT(*) FROM edits WHERE status='pending' GROUP BY hid").fetchall())
        for row in rows:
            shown = reference_body(row["hid"])
            if shown is not None and shown != row["body"]:
                out[row["hid"]] = {"body": row["body"], "version": row["n"], "updatedAt": row["created_at"]}
        return _no_store(jsonify({"overrides": out, "pending": pend}))

    @app.get("/api/study/handouts/<hid>/source")
    def study_source(hid):
        with _db() as conn:
            body = current_body(conn, hid)
            n = conn.execute("SELECT MAX(n) AS m FROM versions WHERE hid=?", (hid,)).fetchone()["m"] or 0
        if body is None:
            return _err("not_found", "找不到這份講義。", 404)
        return _no_store(jsonify({"hid": hid, "body": body, "sha": _sha(body), "version": n}))

    @app.get("/api/study/edits")
    def study_edits_list():
        hid = request.args.get("hid", "")
        owner = _owner_hash(_token()) if _token() else ""
        is_owner = bool(current_owner())
        sql = "SELECT * FROM edits WHERE status='pending'"
        args = []
        if hid:
            sql += " AND hid=?"
            args.append(hid)
        with _db() as conn:
            rows = conn.execute(sql + " ORDER BY created_at", args).fetchall()
        return _no_store(jsonify({"edits": [_edit_json(r, owner, is_owner) for r in rows]}))

    @app.get("/api/study/edits/<eid>")
    def study_edit_detail(eid):
        owner = _owner_hash(_token()) if _token() else ""
        with _db() as conn:
            row = conn.execute("SELECT * FROM edits WHERE id=?", (eid,)).fetchone()
            if row is None:
                return _err("not_found", "找不到這筆編輯。", 404)
            now_body = current_body(conn, row["hid"]) or ""
        out = _edit_json(row, owner, bool(current_owner()))
        out["body"] = row["body"]
        out["diff"] = _diff(now_body, row["body"], row["hid"])
        out["stale"] = bool(row["base_sha"]) and row["base_sha"] != _sha(now_body)
        return _no_store(jsonify(out))

    @app.post("/api/study/handouts/<hid>/edits")
    def study_edit_create(hid):
        tok = _token()
        if not tok:
            return _err("no_token", "瀏覽器不允許儲存資料，無法送出編輯。請關閉無痕模式後再試。")
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _err("invalid", "資料格式不正確。")
        body = payload.get("body")
        if not isinstance(body, str) or not body.strip():
            return _err("empty", "講義內容不能是空的。")
        body = body.replace("\x00", "").replace("\r\n", "\n").rstrip() + "\n"
        if len(body) > MAX_BODY:
            return _err("too_long", "講義內容太長，上限 %d 字。" % MAX_BODY)
        summary = str(payload.get("summary") or "").replace("\x00", "").strip()[:200]
        author = str(payload.get("author") or "").replace("\x00", "").strip()[:30]
        base_sha = str(payload.get("baseSha") or "")[:32]
        if not summary:
            return _err("no_summary", "請用一句話說明改了什麼，站長審核時會看到。")
        if _rate_limited():
            return _err("rate_limited", "送出太頻繁，請十分鐘後再試。", 429)
        with _db() as conn:
            now_body = current_body(conn, hid)
            if now_body is None:
                return _err("not_found", "找不到這份講義。", 404)
            if body.strip() == now_body.strip():
                return _err("no_change", "內容和目前版本一樣，沒有要送出的修改。")
            if conn.execute("SELECT COUNT(*) FROM edits WHERE status='pending'").fetchone()[0] >= MAX_PENDING_TOTAL:
                return _err("full", "待審編輯已達上限，請等站長處理後再送。", 507)
            if conn.execute("SELECT COUNT(*) FROM edits WHERE status='pending' AND hid=?",
                            (hid,)).fetchone()[0] >= MAX_PENDING_PER_HANDOUT:
                return _err("full", "這份講義的待審編輯已達上限，請等站長處理後再送。", 507)
            eid = secrets.token_urlsafe(9)
            conn.execute(
                "INSERT INTO edits(id,hid,body,base_sha,summary,author,owner,status,created_at) "
                "VALUES(?,?,?,?,?,?,?,'pending',?)",
                (eid, hid, body, base_sha, summary, author, _owner_hash(tok), _now()))
        return _no_store(jsonify({"id": eid, "status": "pending"}))

    @app.delete("/api/study/edits/<eid>")
    def study_edit_withdraw(eid):
        if _rate_limited():
            return _err("rate_limited", "操作太頻繁，請十分鐘後再試。", 429)
        tok = _token()
        with _db() as conn:
            row = conn.execute("SELECT * FROM edits WHERE id=? AND status='pending'", (eid,)).fetchone()
            if row is None:
                return _err("not_found", "找不到這筆待審編輯。", 404)
            mine = tok and hmac.compare_digest(row["owner"], _owner_hash(tok))
            if not mine and not current_owner():
                return _err("forbidden", "只有送出的瀏覽器或站長可以收回這筆編輯。", 403)
            conn.execute("DELETE FROM edits WHERE id=?", (eid,))
        return _no_store(jsonify({"id": eid, "status": "withdrawn"}))

    def _publish(conn, hid, body, summary, author, email, source):
        n = _next_n(conn, hid)
        msg = "study(%s): v%d %s" % (hid, n, summary or source)
        sha, url, warn = commit_to_github(hid, body, msg)
        _write_file(hid, body)
        conn.execute(
            "INSERT INTO versions(hid,n,body,summary,author,approved_by,source,commit_sha,commit_url,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (hid, n, body, summary, author, email, source, sha, url, _now()))
        conn.execute("DELETE FROM versions WHERE hid=? AND n <= ?", (hid, n - KEEP_VERSIONS))
        return n, sha, url, warn

    @app.post("/api/study/edits/<eid>/approve")
    def study_edit_approve(eid):
        email, denied = _need_owner()
        if denied:
            return denied
        with _db() as conn:
            row = conn.execute("SELECT * FROM edits WHERE id=? AND status='pending'", (eid,)).fetchone()
            if row is None:
                return _err("not_found", "找不到這筆待審編輯。", 404)
            n, sha, url, warn = _publish(conn, row["hid"], row["body"], row["summary"],
                                         row["author"], email, "edit")
            conn.execute("UPDATE edits SET status='approved', decided_at=?, decided_by=? WHERE id=?",
                         (_now(), email, eid))
        out = {"id": eid, "hid": row["hid"], "version": n, "commit": sha[:7],
               "commitUrl": url, "synced": bool(sha)}
        if warn:
            out["warning"] = warn
        return _no_store(jsonify(out))

    @app.post("/api/study/edits/<eid>/reject")
    def study_edit_reject(eid):
        email, denied = _need_owner()
        if denied:
            return denied
        with _db() as conn:
            if conn.execute("UPDATE edits SET status='rejected', decided_at=?, decided_by=? "
                            "WHERE id=? AND status='pending'", (_now(), email, eid)).rowcount == 0:
                return _err("not_found", "找不到這筆待審編輯。", 404)
        return _no_store(jsonify({"id": eid, "status": "rejected"}))

    @app.get("/api/study/handouts/<hid>/versions")
    def study_versions(hid):
        with _db() as conn:
            rows = conn.execute("SELECT * FROM versions WHERE hid=? ORDER BY n DESC LIMIT 20",
                                (hid,)).fetchall()
        latest = rows[0]["n"] if rows else 0
        _, repo, _ = github_conf()
        return _no_store(jsonify({
            "hid": hid, "versions": [_version_json(r, latest) for r in rows],
            "restoreWindow": RESTORE_WINDOW,
            "historyUrl": "https://github.com/%s/commits/main/static/study/handouts/%s.md" % (repo, hid),
        }))

    @app.post("/api/study/handouts/<hid>/versions/<int:n>/sync")
    def study_sync(hid, n):
        """把當時沒能提交成功的版本補推到 GitHub（例如權杖當下權限不足）。"""
        email, denied = _need_owner()
        if denied:
            return denied
        with _db() as conn:
            latest = conn.execute("SELECT MAX(n) AS m FROM versions WHERE hid=?", (hid,)).fetchone()["m"]
            row = conn.execute("SELECT * FROM versions WHERE hid=? AND n=?", (hid, n)).fetchone()
            if row is None:
                return _err("not_found", "找不到這個版本。", 404)
            if row["commit_sha"]:
                return _err("already_synced", "這一版已經提交過 GitHub 了。", 409)
            if n != latest:
                return _err("not_latest",
                            "只能補推最新的一版（目前是 v%d）。較舊的版本內容已被後面的版本取代，"
                            "補推會把檔案改回舊內容。" % latest, 409)
            sha, url, warn = commit_to_github(
                hid, row["body"], "study(%s): v%d %s（補推）" % (hid, n, row["summary"] or ""))
            if not sha:
                return _err("github_failed", warn or "提交 GitHub 失敗。", 502)
            conn.execute("UPDATE versions SET commit_sha=?, commit_url=? WHERE hid=? AND n=?",
                         (sha, url, hid, n))
        return _no_store(jsonify({"hid": hid, "version": n, "commit": sha[:7],
                                  "commitUrl": url, "synced": True}))

    @app.post("/api/study/handouts/<hid>/restore")
    def study_restore(hid):
        email, denied = _need_owner()
        if denied:
            return denied
        payload = request.get_json(silent=True) or {}
        target = payload.get("version")
        if not isinstance(target, int) or isinstance(target, bool):
            return _err("invalid", "要還原的版本號不正確。")
        with _db() as conn:
            latest = conn.execute("SELECT MAX(n) AS m FROM versions WHERE hid=?", (hid,)).fetchone()["m"]
            if not latest:
                return _err("not_found", "這份講義還沒有版本紀錄。", 404)
            if not latest - RESTORE_WINDOW <= target < latest:
                return _err("out_of_window",
                            "只開放還原最近 %d 個版本（v%d、v%d）。更舊的版本請到 GitHub 上還原。"
                            % (RESTORE_WINDOW, latest - 1, latest - RESTORE_WINDOW), 409)
            row = conn.execute("SELECT * FROM versions WHERE hid=? AND n=?", (hid, target)).fetchone()
            if row is None:
                return _err("not_found", "找不到這個版本。", 404)
            n, sha, url, warn = _publish(conn, hid, row["body"], "還原到 v%d" % target,
                                         row["author"], email, "restore")
        out = {"hid": hid, "version": n, "restoredFrom": target, "commit": sha[:7],
               "commitUrl": url, "synced": bool(sha)}
        if warn:
            out["warning"] = warn
        return _no_store(jsonify(out))
