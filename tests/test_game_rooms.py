import json
import os
import sys
import types

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import pytest
from werkzeug.test import Client

import app as gateway
import game_rooms


@pytest.fixture(autouse=True)
def _fresh_rooms(monkeypatch):
    game_rooms._rooms.clear()
    clock = {"t": 1000.0}
    monkeypatch.setattr(game_rooms, "_now", lambda: clock["t"])
    yield clock
    game_rooms._rooms.clear()


def _c():
    return Client(gateway.app)


def _join(c, room="abcde"):
    r = c.post(f"/api/game/rooms/{room}/join")
    assert r.status_code == 200
    return r.get_json()


def _emit(c, token, msgs, room="abcde"):
    return c.post(f"/api/game/rooms/{room}/emit", json={"token": token, "msgs": msgs})


def _poll(c, token, since=0, room="abcde"):
    return c.get(f"/api/game/rooms/{room}/poll?since={since}", headers={"X-Game-Token": token})


def test_join_emit_poll_round_trip_stamps_sender():
    c = _c()
    host, guest = _join(c), _join(c)
    assert host["token"] != guest["token"] and host["peer"] != guest["peer"]
    assert _emit(c, guest["token"], [{"topic": "act", "data": {"n": "roll", "a": []}}]).status_code == 200
    r = _poll(c, host["token"], since=host["cursor"])
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    body = r.get_json()
    assert [m["topic"] for m in body["msgs"]] == ["act"]
    assert body["msgs"][0]["peer"] == guest["peer"]          # 伺服器蓋上的發送者，無法偽造
    assert body["msgs"][0]["data"] == {"n": "roll", "a": []}
    assert set(body["peers"]) == {host["peer"], guest["peer"]}
    again = _poll(c, host["token"], since=body["cursor"]).get_json()
    assert again["msgs"] == []


def test_api_game_is_not_rerouted_to_market_apps():
    # ApiMarketFallback 會把 /api/* 依 Referer 轉進 /tw；/api/game/ 必須留在 gateway。
    r = _c().post("/api/game/rooms/abcde/join", headers={"Referer": "https://stock-coffee.com/us/"})
    assert r.status_code == 200 and "token" in r.get_json()


def test_requires_valid_token_and_room_name():
    c = _c()
    _join(c)
    assert _poll(c, "nope").status_code == 401
    assert _emit(c, "nope", [{"topic": "act", "data": 1}]).status_code == 401
    assert c.post("/api/game/rooms/Bad Name!/join").status_code in (400, 404)
    assert c.post("/api/game/rooms/UPPER/join").status_code == 400


def test_rejects_bad_topics_and_oversized_messages():
    c = _c()
    t = _join(c)["token"]
    assert _emit(c, t, [{"topic": "bad:topic", "data": 1}]).status_code == 400
    assert _emit(c, t, [{"topic": "st", "data": "x" * (game_rooms.MAX_MSG_BYTES + 10)}]).status_code == 413
    assert _emit(c, t, []).status_code == 400


def test_rate_limit_per_peer():
    c = _c()
    t = _join(c)["token"]
    batch = [{"topic": "st", "data": i} for i in range(game_rooms.MAX_BATCH)]
    assert _emit(c, t, batch).status_code == 200
    assert _emit(c, t, batch).status_code == 429


def test_idle_peer_drops_out_and_empty_room_expires(_fresh_rooms):
    c = _c()
    host, guest = _join(c), _join(c)
    _fresh_rooms["t"] += game_rooms.PEER_TIMEOUT - 1
    _poll(c, host["token"])                      # 房主還在
    _fresh_rooms["t"] += 2                       # 朋友超過逾時沒輪詢
    peers = _poll(c, host["token"]).get_json()["peers"]
    assert peers == [host["peer"]]
    assert _poll(c, guest["token"]).status_code == 401
    c.post("/api/game/rooms/abcde/leave", data=json.dumps({"token": host["token"]}), content_type="application/json")
    _fresh_rooms["t"] += game_rooms.EMPTY_ROOM_TTL + 1
    _join(c, "other")                            # 觸發清理
    assert "abcde" not in game_rooms._rooms


def test_room_capacity():
    c = _c()
    for _ in range(game_rooms.MAX_PEERS):
        _join(c)
    assert c.post("/api/game/rooms/abcde/join").status_code == 429


def _meta(c, token, room="sm-abcde", **kw):
    body = {"token": token, "public": True, "host": "境", "board": "tw", "rounds": 12, "humans": 1}
    body.update(kw)
    return c.post(f"/api/game/rooms/{room}/meta", json=body)


def test_public_room_listed_only_after_owner_publishes():
    c = _c()
    host = _join(c, "sm-abcde")
    assert c.get("/api/game/rooms").get_json()["rooms"] == []
    assert _meta(c, host["token"]).status_code == 200
    rooms = c.get("/api/game/rooms").get_json()["rooms"]
    assert rooms == [{"code": "abcde", "host": "境", "board": "tw", "rounds": 12, "humans": 1, "started": False, "viewers": 1}]
    assert _meta(c, host["token"], public=False).status_code == 200
    assert c.get("/api/game/rooms").get_json()["rooms"] == []


def test_only_room_owner_can_publish_and_names_are_sanitised():
    c = _c()
    host, guest = _join(c, "sm-abcde"), _join(c, "sm-abcde")
    assert _meta(c, guest["token"]).status_code == 403
    assert _meta(c, host["token"], board="xx").status_code == 400
    assert _meta(c, host["token"], humans=9).status_code == 400
    _meta(c, host["token"], host='<b>"超長的房主名稱一二三四五六七"</b>')
    name = c.get("/api/game/rooms").get_json()["rooms"][0]["host"]
    assert "<" not in name and '"' not in name and len(name) <= 12


def test_room_drops_from_list_when_host_times_out(_fresh_rooms):
    c = _c()
    host = _join(c, "sm-abcde")
    guest = _join(c, "sm-abcde")
    _meta(c, host["token"])
    _fresh_rooms["t"] += game_rooms.PEER_TIMEOUT - 1
    _poll(c, guest["token"], room="sm-abcde")
    _fresh_rooms["t"] += 2   # 房主停止輪詢超過逾時
    assert c.get("/api/game/rooms").get_json()["rooms"] == []
