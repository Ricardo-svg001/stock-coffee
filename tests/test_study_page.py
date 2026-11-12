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
    assert client.get("/study/attachments/criminal-error-theory.png").status_code == 404   # 講義照片已移除
    assert "attachments/" not in html


def test_anyone_can_add_and_delete_note_but_only_owner_can_edit(client):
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
    assert client.put(f"/api/study/notes/{nid}", json=_note(body="改"), headers=_h(TOK_B)).status_code == 403
    assert client.put(f"/api/study/notes/{nid}", json=_note(body="改了"), headers=_h()).status_code == 200
    assert client.get("/api/study/notes").get_json()["notes"][0]["body"] == "改了"
    # 刪除開放給任何人：別的瀏覽器、甚至沒有 token 都可以
    assert client.delete(f"/api/study/notes/{nid}", headers=_h(TOK_B)).status_code == 200
    assert client.get("/api/study/notes").get_json()["notes"] == []
    assert client.delete(f"/api/study/notes/{nid}").status_code == 404
    nid2 = client.post("/api/study/notes", json=_note(), headers=_h()).get_json()["id"]
    assert client.delete(f"/api/study/notes/{nid2}").status_code == 200


def test_validation_rejects_bad_notes(client):
    assert client.post("/api/study/notes", json=_note()).status_code == 400            # 沒有 token
    assert client.post("/api/study/notes", json=_note(body="  "), headers=_h()).status_code == 400
    assert client.post("/api/study/notes", json=_note(kind="亂寫"), headers=_h()).status_code == 400
    assert client.post("/api/study/notes", json=_note(qid="../x"), headers=_h()).status_code == 400
    assert client.post("/api/study/notes", json=_note(body="x" * 8001), headers=_h()).status_code == 400
    assert client.post("/api/study/notes", json=_note(author=5), headers=_h()).status_code == 400
    assert client.post("/api/study/notes", data="not json", headers=_h()).status_code == 400
    assert client.post("/api/study/notes", json=_note(body="<script>alert(1)</script>"), headers=_h()).status_code == 200


def test_rate_limit(client):
    codes = [client.post("/api/study/notes", json=_note(), headers=_h()).status_code for _ in range(study_notes.WRITE_LIMIT + 1)]
    assert codes[:-1] == [200] * study_notes.WRITE_LIMIT and codes[-1] == 429
    assert client.delete("/api/study/notes/nope").status_code == 429   # 刪除也算在頻率限制內


def test_no_admin_key_feature(client):
    assert "admin" not in client.get("/api/study/notes").get_json()


def test_exam_view_defaults_to_civil_law_with_collapsed_help(client):
    html = client.get("/study/").get_data(as_text=True)
    assert "s.value='civil_law'" in html
    assert '<details class="dir-help"><summary>說明</summary>' in html
    assert "<small>民國 106–115 年六科申論題" in html


def test_handouts_have_note_button_and_per_handout_note_id(client):
    html = client.get("/study/").get_data(as_text=True)
    assert "function hx(h)" in html and "id:'h:'+h.id" in html
    r = client.post("/api/study/notes", json=_note(qid="h:k5", sec=1, secTitle="二、共同正犯（§28） ★★★★★"), headers=_h())
    assert r.status_code == 200


def test_succession_is_merged_into_the_coperpetrator_section(client):
    html = client.get("/study/").get_data(as_text=True)
    assert "## 二之一" not in html
    assert "爭點一　承繼共同正犯：最晚什麼時候還能加入" in html
    assert "本節爭點**：①承繼共同正犯的加入時機" in html


def test_page_explains_editing_and_markdown(client):
    html = client.get("/study/").get_data(as_text=True)
    assert "任何人都可以編輯講義" in html and "站長用 Google 帳號登入核准" in html
    assert "Markdown 語法說明（這一頁支援的寫法）" in html
    assert "openEditDialog" in html and "openVersionsDialog" in html and "openPendingDialog" in html
    assert "'/api/study'+path" in html and "eApi('GET','/overrides')" in html
    # 「Markdown 原檔」要指向真正版控的檔案，而且那個檔案拿得到
    assert "link('Markdown 原檔','handouts/'+h.id+'.md')" in html
    r = client.get("/study/handouts/k5.md")
    assert r.status_code == 200 and "共同正犯" in r.get_data(as_text=True)
