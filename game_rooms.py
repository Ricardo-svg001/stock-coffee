"""股市大富翁線上房間：輕量 HTTP 輪詢訊息中繼。

遊戲規則在房主的瀏覽器執行；伺服器只負責在同一房間的玩家之間轉送訊息
（房主廣播盤面、其他玩家送出操作），不解讀訊息內容。

設計取捨：
- 使用短請求輪詢而非 WebSocket，避免長連線佔住 gunicorn 的執行緒，
  影響台股／美股頁面。
- 房間存在記憶體中，需搭配單一 worker（目前 `--workers 1`）；
  服務重啟或改成多個 worker 時，進行中的房間會消失。
"""
from __future__ import annotations

import json
import re
import secrets
import threading
import time

from flask import Blueprint, jsonify, request

bp = Blueprint("game_rooms", __name__)

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,47}$")
TOPIC_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,47}$")

MAX_ROOMS = 300           # 同時存在的房間上限
MAX_PEERS = 12            # 每間房的連線上限（4 位玩家＋觀戰）
MAX_MSG_BYTES = 8192      # 單則訊息 JSON 上限
MAX_BATCH = 40            # 單次送出的訊息數上限
LOG_KEEP = 400            # 每間房保留的最近訊息數
PEER_TIMEOUT = 12.0       # 超過幾秒沒輪詢視為離線
EMPTY_ROOM_TTL = 120.0    # 沒人的房間保留秒數
RATE_PER_SEC = 60         # 每位玩家每秒最多送出訊息數

_lock = threading.Lock()
_rooms: dict[str, "_Room"] = {}


def _now() -> float:
    return time.monotonic()


class _Room:
    __slots__ = ("seq", "log", "peers", "empty_since", "owner", "meta", "created")

    def __init__(self, now: float = 0.0):
        self.seq = 0
        self.log: list[dict] = []
        self.peers: dict[str, dict] = {}   # token -> {peer, seen, win, count}
        self.empty_since: float | None = None
        self.owner: str | None = None      # 建立房間者（房主）的 token，只有房主能更新房間資訊
        self.meta: dict | None = None      # 公開房間列表顯示的資訊；None 表示不公開
        self.created = now

    def labels(self) -> list[str]:
        return [p["peer"] for p in self.peers.values()]


def _gc(now: float) -> None:
    for name in list(_rooms):
        room = _rooms[name]
        for token in [t for t, p in room.peers.items() if now - p["seen"] > PEER_TIMEOUT]:
            del room.peers[token]
        if room.peers:
            room.empty_since = None
        else:
            room.empty_since = room.empty_since or now
            if now - room.empty_since > EMPTY_ROOM_TTL:
                del _rooms[name]


def _no_store(resp, status=200):
    resp.status_code = status
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _error(code: str, status: int):
    return _no_store(jsonify({"error": code}), status)


def _auth(room_name: str, token: str | None):
    room = _rooms.get(room_name)
    if room is None or not token or token not in room.peers:
        return None, None
    return room, room.peers[token]


@bp.post("/api/game/rooms/<name>/join")
def join(name: str):
    if not NAME_RE.match(name):
        return _error("invalid_name", 400)
    now = _now()
    with _lock:
        _gc(now)
        room = _rooms.get(name)
        if room is None:
            if len(_rooms) >= MAX_ROOMS:
                return _error("too_many_rooms", 503)
            room = _rooms[name] = _Room(now)
        if len(room.peers) >= MAX_PEERS:
            return _error("room_full", 429)
        token = secrets.token_urlsafe(18)
        peer = secrets.token_hex(6)
        room.peers[token] = {"peer": peer, "seen": now, "win": int(now), "count": 0}
        if room.owner is None or room.owner not in room.peers:
            room.owner = token
            room.meta = None
        room.empty_since = None
        return _no_store(jsonify({"token": token, "peer": peer, "cursor": room.seq, "peers": room.labels()}))


@bp.post("/api/game/rooms/<name>/emit")
def emit(name: str):
    body = request.get_json(silent=True) or {}
    msgs = body.get("msgs")
    if not isinstance(msgs, list) or not msgs or len(msgs) > MAX_BATCH:
        return _error("invalid_batch", 400)
    now = _now()
    with _lock:
        room, me = _auth(name, body.get("token"))
        if room is None:
            return _error("not_joined", 401)
        sec = int(now)
        if me["win"] != sec:
            me["win"], me["count"] = sec, 0
        if me["count"] + len(msgs) > RATE_PER_SEC:
            return _error("rate_limited", 429)
        accepted = []
        for m in msgs:
            if not isinstance(m, dict) or not TOPIC_RE.match(str(m.get("topic", ""))):
                return _error("invalid_topic", 400)
            data = m.get("data")
            if len(json.dumps(data, ensure_ascii=False).encode("utf-8")) > MAX_MSG_BYTES:
                return _error("message_too_large", 413)
            accepted.append((m["topic"], data))
        for topic, data in accepted:
            room.seq += 1
            room.log.append({"seq": room.seq, "peer": me["peer"], "topic": topic, "data": data})
        if len(room.log) > LOG_KEEP:
            del room.log[: len(room.log) - LOG_KEEP]
        me["count"] += len(accepted)
        me["seen"] = now
        return _no_store(jsonify({"cursor": room.seq}))


@bp.get("/api/game/rooms/<name>/poll")
def poll(name: str):
    try:
        since = int(request.args.get("since", "0"))
    except ValueError:
        return _error("invalid_cursor", 400)
    now = _now()
    with _lock:
        _gc(now)
        room, me = _auth(name, request.headers.get("X-Game-Token"))
        if room is None:
            return _error("not_joined", 401)
        me["seen"] = now
        msgs = [m for m in room.log if m["seq"] > since]
        return _no_store(jsonify({"cursor": room.seq, "msgs": msgs, "peers": room.labels()}))


@bp.post("/api/game/rooms/<name>/leave")
def leave(name: str):
    body = request.get_json(silent=True, force=True) or {}
    with _lock:
        room, _ = _auth(name, body.get("token"))
        if room is not None:
            room.peers.pop(body.get("token"), None)
            if not room.peers:
                room.empty_since = _now()
    return _no_store(jsonify({"ok": True}))


# ---------- 公開房間列表 ----------
# 房主可把房間登記為公開，讓大廳的「找一張空位，一起開局」列出來；
# 伺服器只保存這幾個顯示欄位，房主離線（輪詢逾時）後就不再列出。

BOARDS = {"tw", "us", "jp"}
MAX_LISTED = 30
HOST_NAME_RE = re.compile(r"[<>&\"'`\x00-\x1f]")


def _clean_name(v) -> str:
    return HOST_NAME_RE.sub("", str(v or "")).strip()[:12]


@bp.post("/api/game/rooms/<name>/meta")
def set_meta(name: str):
    body = request.get_json(silent=True) or {}
    now = _now()
    with _lock:
        room, me = _auth(name, body.get("token"))
        if room is None:
            return _error("not_joined", 401)
        if room.owner != body.get("token"):
            return _error("not_owner", 403)
        me["seen"] = now
        if not body.get("public"):
            room.meta = None
            return _no_store(jsonify({"ok": True}))
        board = body.get("board")
        rounds = body.get("rounds")
        humans = body.get("humans")
        if board not in BOARDS or rounds not in (0, 12, 24) or not isinstance(humans, int) or not 1 <= humans <= 4:
            return _error("invalid_meta", 400)
        room.meta = {
            "host": _clean_name(body.get("host")) or "房主",
            "board": board,
            "rounds": rounds,
            "humans": humans,
            "started": bool(body.get("started")),
        }
        return _no_store(jsonify({"ok": True}))


@bp.get("/api/game/rooms")
def list_rooms():
    now = _now()
    with _lock:
        _gc(now)
        rows = []
        for name, room in _rooms.items():
            if room.meta is None or room.owner not in room.peers or not name.startswith("sm-"):
                continue
            rows.append({"code": name[3:], **room.meta, "viewers": len(room.peers), "_t": room.created})
        rows.sort(key=lambda r: (r["started"], -r["_t"]))
        for r in rows:
            del r["_t"]
        return _no_store(jsonify({"rooms": rows[:MAX_LISTED]}))
