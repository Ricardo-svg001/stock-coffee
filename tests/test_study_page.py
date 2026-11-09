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
import study_notes

TOK_A = "a" * 32
TOK_B = "b" * 32


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(study_notes, "DB_PATH", tmp_path / "study" / "notes.db")
    study_notes._hits.clear()
    monkeypatch.delenv("STUDY_ADMIN_KEY", raising=False)
    return Client(gateway.app)


def _note(**kw):
    d = {"qid": "q-1", "sec": -1, "secTitle": "", "kind": "補充概念", "title": "標題", "body": "內容", "quote": "", "author": "甲"}
    d.update(kw)
    return d


def _h(tok=TOK_A, **extra):
    return {"X-Study-Token": tok, **extra}


def test_study_page_served_without_login_and_noindex(client):
    assert client.get("/study").status_code == 301
    r = client.get("/study/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "學習提問索引" in html and "/api/study/notes" in html
    assert "claude.use" not in html and "window.claude" not in html
    assert "noindex" in r.headers["X-Robots-Tag"]
    assert client.get("/study/學習提問資料.json").status_code == 200
    assert client.get("/study/attachments/criminal-error-theory.png").status_code == 200


def test_anyone_can_add_note_and_only_owner_can_edit_or_delete(client):
    r = client.post("/api/study/notes", json=_note(), headers=_h())
    assert r.status_code == 200
    nid = r.get_json()["id"]
    mine = client.get("/api/study/notes", headers=_h()).get_json()["notes"]
    other = client.get("/api/study/notes", headers=_h(TOK_B)).get_json()["notes"]
    anon = client.get("/api/study/notes").get_json()["notes"]
    assert [n["mine"] for n in mine] == [True]
    assert [n["mine"] for n in other] == [False] and [n["mine"] for n in anon] == [False]
    assert "owner" not in mine[0] and "uid" not in mine[0]
    assert client.put(f"/api/study/notes/{nid}", json=_note(body="改"), headers=_h(TOK_B)).status_code == 403
    assert client.delete(f"/api/study/notes/{nid}", headers=_h(TOK_B)).status_code == 403
    assert client.delete(f"/api/study/notes/{nid}").status_code == 403
    assert client.put(f"/api/study/notes/{nid}", json=_note(body="改了"), headers=_h()).status_code == 200
    assert client.get("/api/study/notes").get_json()["notes"][0]["body"] == "改了"
    assert client.delete(f"/api/study/notes/{nid}", headers=_h()).status_code == 200
    assert client.get("/api/study/notes").get_json()["notes"] == []


def test_validation_rejects_bad_notes(client):
    assert client.post("/api/study/notes", json=_note()).status_code == 400            # 沒有 token
    assert client.post("/api/study/notes", json=_note(body="  "), headers=_h()).status_code == 400
    assert client.post("/api/study/notes", json=_note(kind="亂寫"), headers=_h()).status_code == 400
    assert client.post("/api/study/notes", json=_note(qid="../x"), headers=_h()).status_code == 400
    assert client.post("/api/study/notes", json=_note(body="x" * 8001), headers=_h()).status_code == 400
    assert client.post("/api/study/notes", json=_note(author=5), headers=_h()).status_code == 400
    assert client.post("/api/study/notes", data="not json", headers=_h()).status_code == 400
    assert client.post("/api/study/notes", json=_note(body="<script>alert(1)</script>"), headers=_h()).status_code == 200


def test_rate_limit_and_admin_delete(client, monkeypatch):
    monkeypatch.setenv("STUDY_ADMIN_KEY", "secret-key")
    nid = client.post("/api/study/notes", json=_note(), headers=_h()).get_json()["id"]
    assert client.delete(f"/api/study/notes/{nid}", headers=_h(TOK_B, **{"X-Study-Admin": "wrong"})).status_code == 403
    assert client.get("/api/study/notes", headers=_h(TOK_B, **{"X-Study-Admin": "secret-key"})).get_json()["admin"] is True
    assert client.delete(f"/api/study/notes/{nid}", headers=_h(TOK_B, **{"X-Study-Admin": "secret-key"})).status_code == 200
    study_notes._hits.clear()
    codes = [client.post("/api/study/notes", json=_note(), headers=_h()).status_code for _ in range(study_notes.WRITE_LIMIT + 1)]
    assert codes[:-1] == [200] * study_notes.WRITE_LIMIT and codes[-1] == 429


def test_admin_disabled_without_env_key(client):
    assert client.get("/api/study/notes", headers={"X-Study-Admin": ""}).get_json()["admin"] is False
    assert client.get("/api/study/notes", headers={"X-Study-Admin": "anything"}).get_json()["admin"] is False
