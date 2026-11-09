"""六科學習提問索引（/study/）的公開註解 API。

不需登入：瀏覽器第一次載入頁面時產生隨機 token，存在 localStorage，
每次請求以 X-Study-Token 送出。伺服器只存 token 的雜湊，只有同一個 token
能編輯、刪除自己寫的註解。站長可設環境變數 STUDY_ADMIN_KEY，再用
/study/?admin=<金鑰> 開一次頁面，該瀏覽器就能刪除任何人的註解。

資料放在 DATA_ROOT/study/notes.db（SQLite），與其他站台資料同一個 volume。
"""
import hashlib
import hmac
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

from flask import jsonify, request

NOTE_KINDS = ("補充概念", "指正錯誤", "我的想法", "提問")
MAX_LEN = {"qid": 80, "secTitle": 120, "title": 120, "body": 8000, "quote": 2000, "author": 30}
MAX_NOTES = 5000
WRITE_LIMIT = 20          # 每個 IP 在視窗內最多的寫入次數
WRITE_WINDOW = 600        # 秒
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_QID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,80}$")

DB_PATH = None            # register() 設定；測試可直接覆寫
_hits = defaultdict(deque)
_lock = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS notes(
  id TEXT PRIMARY KEY, qid TEXT NOT NULL, sec INTEGER NOT NULL DEFAULT -1, sec_title TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', body TEXT NOT NULL, quote TEXT NOT NULL DEFAULT '',
  author TEXT NOT NULL DEFAULT '', owner TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS notes_qid ON notes(qid);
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


def _token():
    tok = request.headers.get("X-Study-Token", "")
    return tok if _TOKEN_RE.match(tok) else ""


def _owner_hash(tok):
    return hashlib.sha256(("study-notes:" + tok).encode("utf-8")).hexdigest()[:32]


def _is_admin():
    key = os.environ.get("STUDY_ADMIN_KEY", "")
    given = request.headers.get("X-Study-Admin", "")
    return bool(key) and bool(given) and hmac.compare_digest(key.encode("utf-8"), given.encode("utf-8"))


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
        if len(_hits) > 5000:  # 簡單清理，避免無限成長
            for k in [k for k, v in _hits.items() if not v or now - v[-1] > WRITE_WINDOW]:
                _hits.pop(k, None)
    return False


def _clean(payload):
    """驗證並整理使用者送來的註解欄位；回傳 (欄位, 錯誤回應)。"""
    if not isinstance(payload, dict):
        return None, _err("invalid", "資料格式不正確。")
    out = {}
    for key, limit in MAX_LEN.items():
        val = payload.get(key, "")
        if val is None:
            val = ""
        if not isinstance(val, str):
            return None, _err("invalid", "資料格式不正確。")
        val = val.replace("\x00", "").strip() if key != "body" else val.replace("\x00", "").rstrip()
        if len(val) > limit:
            return None, _err("too_long", f"「{key}」太長，上限 {limit} 字。")
        out[key] = val
    if not _QID_RE.match(out["qid"]):
        return None, _err("invalid", "找不到這則提問。")
    if not out["body"].strip():
        return None, _err("empty", "註解內容不能是空的。")
    kind = payload.get("kind", "")
    if kind not in NOTE_KINDS:
        return None, _err("invalid", "註解類型不正確。")
    out["kind"] = kind
    sec = payload.get("sec", -1)
    out["sec"] = sec if isinstance(sec, int) and not isinstance(sec, bool) and -1 <= sec <= 200 else -1
    return out, None


def _row_json(row, tok_owner):
    return {
        "id": row["id"], "qid": row["qid"], "sec": row["sec"], "secTitle": row["sec_title"],
        "kind": row["kind"], "title": row["title"], "body": row["body"], "quote": row["quote"],
        "author": row["author"], "createdAt": row["created_at"], "updatedAt": row["updated_at"],
        "mine": bool(tok_owner) and hmac.compare_digest(row["owner"], tok_owner),
    }


def register(app, data_root):
    global DB_PATH
    DB_PATH = Path(data_root) / "study" / "notes.db"

    def _no_store(resp):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        return resp

    @app.get("/api/study/notes")
    def study_notes_list():
        tok = _token()
        owner = _owner_hash(tok) if tok else ""
        with _db() as conn:
            rows = conn.execute("SELECT * FROM notes ORDER BY created_at").fetchall()
        return _no_store(jsonify({"notes": [_row_json(r, owner) for r in rows], "admin": _is_admin()}))

    @app.post("/api/study/notes")
    def study_notes_create():
        tok = _token()
        if not tok:
            return _err("no_token", "瀏覽器不允許儲存資料，無法新增註解。請關閉無痕模式後再試。")
        fields, bad = _clean(request.get_json(silent=True))
        if bad:
            return bad
        if _rate_limited():
            return _err("rate_limited", "新增太頻繁，請十分鐘後再試。", 429)
        now = _now()
        note_id = secrets.token_urlsafe(9)
        with _db() as conn:
            if conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0] >= MAX_NOTES:
                return _err("full", "註解數量已達上限，請聯絡站長。", 507)
            conn.execute(
                "INSERT INTO notes(id,qid,sec,sec_title,kind,title,body,quote,author,owner,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (note_id, fields["qid"], fields["sec"], fields["secTitle"], fields["kind"], fields["title"],
                 fields["body"], fields["quote"], fields["author"], _owner_hash(tok), now, now))
        return _no_store(jsonify({"id": note_id}))

    def _own_or_admin(conn, note_id):
        row = conn.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
        if row is None:
            return None, _err("not_found", "找不到這則註解，可能已被刪除。", 404)
        tok = _token()
        if _is_admin() or (tok and hmac.compare_digest(row["owner"], _owner_hash(tok))):
            return row, None
        return None, _err("forbidden", "只有寫下這則註解的瀏覽器可以修改或刪除它。", 403)

    @app.put("/api/study/notes/<note_id>")
    def study_notes_update(note_id):
        fields, bad = _clean(request.get_json(silent=True))
        if bad:
            return bad
        if _rate_limited():
            return _err("rate_limited", "操作太頻繁，請十分鐘後再試。", 429)
        with _db() as conn:
            row, denied = _own_or_admin(conn, note_id)
            if denied:
                return denied
            conn.execute(
                "UPDATE notes SET sec=?,sec_title=?,kind=?,title=?,body=?,quote=?,author=?,updated_at=? WHERE id=?",
                (fields["sec"], fields["secTitle"], fields["kind"], fields["title"], fields["body"],
                 fields["quote"], fields["author"], _now(), note_id))
        return _no_store(jsonify({"id": note_id}))

    @app.delete("/api/study/notes/<note_id>")
    def study_notes_delete(note_id):
        if _rate_limited():
            return _err("rate_limited", "操作太頻繁，請十分鐘後再試。", 429)
        with _db() as conn:
            row, denied = _own_or_admin(conn, note_id)
            if denied:
                return denied
            conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
        return _no_store(jsonify({"id": note_id}))
