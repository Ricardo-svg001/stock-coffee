"""講義公開編輯、站長核准與版本還原。"""
import json
import os
import sys
import types

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(country_holidays=lambda *args, **kwargs: {})

import pytest
from werkzeug.test import Client

import app as gateway
import study_edits

TOK_A = "a" * 32
TOK_B = "b" * 32
OWNER = "seer51000@gmail.com"
META = {"id": "demo", "seq": 0, "order": 1, "title": "（一）示範", "subject_code": "criminal_law",
        "subject_name": "刑法", "status": "測試用", "pill": ""}
BODY = "## 一、原本的內容\n\n一句話：原本。\n"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    hd = tmp_path / "handouts"
    hd.mkdir()
    (hd / "demo.md").write_text("---\n" + json.dumps(META, ensure_ascii=False, indent=2) + "\n---\n" + BODY,
                                encoding="utf-8")
    monkeypatch.setattr(study_edits, "DB_PATH", tmp_path / "study" / "edits.db")
    monkeypatch.setattr(study_edits, "HANDOUT_DIR", hd)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("STUDY_OWNER_EMAIL", OWNER)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid.apps.googleusercontent.com")
    study_edits._hits.clear()
    return Client(gateway.app)


def _h(tok=TOK_A):
    return {"X-Study-Token": tok}


def _submit(client, body="## 一、改過的內容\n", summary="修正錯字", tok=TOK_A, hid="demo", base=None):
    if base is None:
        src = client.get(f"/api/study/handouts/{hid}/source").get_json()
        base = src.get("sha", "")
    return client.post(f"/api/study/handouts/{hid}/edits",
                       json={"body": body, "summary": summary, "author": "路人", "baseSha": base},
                       headers=_h(tok))


def _login(client, monkeypatch, email=OWNER, aud="cid.apps.googleusercontent.com"):
    def fake_get(url, params=None, headers=None, timeout=None):
        assert url == study_edits.TOKENINFO
        return types.SimpleNamespace(
            status_code=200, headers={"content-type": "application/json"},
            json=lambda: {"aud": aud, "email": email, "email_verified": "true",
                          "exp": str(int(study_edits.time.time()) + 600)})
    monkeypatch.setattr(study_edits.requests, "get", fake_get)
    return client.post("/api/study/auth/google", json={"credential": "x" * 40})


def test_anyone_can_submit_but_handout_is_unchanged(client):
    assert _submit(client).status_code == 200
    edits = client.get("/api/study/edits").get_json()["edits"]
    assert len(edits) == 1 and edits[0]["status"] == "pending" and edits[0]["summary"] == "修正錯字"
    assert client.get("/api/study/handouts/demo/source").get_json()["body"] == BODY
    assert client.get("/api/study/overrides").get_json() == {"overrides": {}, "pending": {"demo": 1}}


def test_submission_validation(client):
    assert client.post("/api/study/handouts/demo/edits", json={"body": "x", "summary": "s"}).status_code == 400
    assert _submit(client, body="   ").status_code == 400
    assert _submit(client, summary="").status_code == 400
    assert _submit(client, body=BODY).status_code == 400              # 沒有改動
    assert _submit(client, hid="nope", base="").status_code == 404
    assert _submit(client, hid="../etc", base="").status_code in (404, 405)
    assert _submit(client, body="x" * (study_edits.MAX_BODY + 1)).status_code == 400


def test_only_submitter_or_owner_can_withdraw(client, monkeypatch):
    eid = _submit(client).get_json()["id"]
    assert client.delete(f"/api/study/edits/{eid}", headers=_h(TOK_B)).status_code == 403
    assert client.delete(f"/api/study/edits/{eid}", headers=_h(TOK_A)).status_code == 200
    eid2 = _submit(client, body="## 二\n").get_json()["id"]
    _login(client, monkeypatch)
    assert client.delete(f"/api/study/edits/{eid2}", headers=_h(TOK_B)).status_code == 200


def test_approval_needs_owner_login(client, monkeypatch):
    eid = _submit(client).get_json()["id"]
    assert client.get("/api/study/me").get_json()["owner"] is False
    assert client.post(f"/api/study/edits/{eid}/approve").status_code == 403
    assert client.post(f"/api/study/edits/{eid}/reject").status_code == 403
    assert client.post("/api/study/handouts/demo/restore", json={"version": 1}).status_code == 403
    assert _login(client, monkeypatch, email="someone@else.com").status_code == 403
    assert _login(client, monkeypatch, aud="other-app").status_code == 403
    assert client.get("/api/study/me").get_json()["owner"] is False
    assert _login(client, monkeypatch).status_code == 200
    me = client.get("/api/study/me").get_json()
    assert me["owner"] is True and me["email"] == OWNER and me["canCommit"] is False
    assert client.post(f"/api/study/edits/{eid}/approve").status_code == 200


def test_approve_publishes_version_and_override(client, monkeypatch):
    eid = _submit(client, body="## 一、改過的內容\n").get_json()["id"]
    _login(client, monkeypatch)
    out = client.post(f"/api/study/edits/{eid}/approve").get_json()
    assert out["version"] == 1 and out["synced"] is False and "GITHUB_TOKEN" in out["warning"]
    assert client.get("/api/study/handouts/demo/source").get_json()["body"] == "## 一、改過的內容\n"
    assert client.get("/api/study/edits").get_json()["edits"] == []
    assert (study_edits.HANDOUT_DIR / "demo.md").read_text(encoding="utf-8").endswith("## 一、改過的內容\n")
    # 檔案已同步，就不需要 override
    assert client.get("/api/study/overrides").get_json()["overrides"] == {}
    vs = client.get("/api/study/handouts/demo/versions").get_json()
    assert [v["n"] for v in vs["versions"]] == [1] and vs["versions"][0]["current"] is True
    assert "github.com" in vs["historyUrl"]


def test_override_compares_against_the_page_not_the_file(client, monkeypatch, tmp_path):
    """index.html 內嵌的才是頁面顯示的版本；原始檔會先被部署更新，不能拿來比對。"""
    page = tmp_path / "index.html"
    page.write_text('<script id="handout-data" type="application/json">'
                    + json.dumps({"handouts": [{"id": "demo", "body": BODY}]}, ensure_ascii=False)
                    + "</script>", encoding="utf-8")
    monkeypatch.setattr(study_edits, "PAGE_PATH", page)
    study_edits._page_cache.update(key=None, bodies={})
    eid = _submit(client, body="## 核准後的內容\n").get_json()["id"]
    _login(client, monkeypatch)
    client.post(f"/api/study/edits/{eid}/approve")
    # 原始檔已被寫新，但頁面內嵌的還是舊的，所以要給 override
    ov = client.get("/api/study/overrides").get_json()["overrides"]
    assert ov["demo"]["body"] == "## 核准後的內容\n"
    page.write_text('<script id="handout-data" type="application/json">'
                    + json.dumps({"handouts": [{"id": "demo", "body": "## 核准後的內容\n"}]}, ensure_ascii=False)
                    + "</script>", encoding="utf-8")
    study_edits._page_cache.update(key=None, bodies={})
    assert client.get("/api/study/overrides").get_json()["overrides"] == {}


def test_override_served_when_file_is_behind(client, monkeypatch):
    eid = _submit(client, body="## 新內容\n").get_json()["id"]
    _login(client, monkeypatch)
    client.post(f"/api/study/edits/{eid}/approve")
    (study_edits.HANDOUT_DIR / "demo.md").write_text(
        "---\n" + json.dumps(META, ensure_ascii=False, indent=2) + "\n---\n" + BODY, encoding="utf-8")
    ov = client.get("/api/study/overrides").get_json()["overrides"]
    assert ov["demo"]["body"] == "## 新內容\n" and ov["demo"]["version"] == 1


def test_restore_only_covers_last_two_versions(client, monkeypatch):
    _login(client, monkeypatch)
    for i in range(1, 5):
        eid = _submit(client, body="## 第%d版\n" % i, summary="第%d次" % i).get_json()["id"]
        assert client.post(f"/api/study/edits/{eid}/approve").status_code == 200
    vs = client.get("/api/study/handouts/demo/versions").get_json()["versions"]
    assert [v["n"] for v in vs] == [4, 3, 2, 1]
    assert [v["restorable"] for v in vs] == [False, True, True, False]
    assert client.post("/api/study/handouts/demo/restore", json={"version": 1}).status_code == 409
    assert client.post("/api/study/handouts/demo/restore", json={"version": 4}).status_code == 409
    out = client.post("/api/study/handouts/demo/restore", json={"version": 3}).get_json()
    assert out["version"] == 5 and out["restoredFrom"] == 3
    assert client.get("/api/study/handouts/demo/source").get_json()["body"] == "## 第3版\n"
    assert client.get("/api/study/handouts/demo/versions").get_json()["versions"][0]["source"] == "restore"


def test_diff_and_stale_flag(client, monkeypatch):
    eid = _submit(client, body="## 一、原本的內容\n\n一句話：改過。\n").get_json()["id"]
    d = client.get(f"/api/study/edits/{eid}").get_json()
    assert "一句話：改過。" in d["diff"], d
    assert d["diff"].startswith("---"), d["diff"][:80]
    assert d["stale"] is False, d
    other = _submit(client, body="## 別人先改\n", summary="插隊").get_json()["id"]
    _login(client, monkeypatch)
    client.post(f"/api/study/edits/{other}/approve")
    assert client.get(f"/api/study/edits/{eid}").get_json()["stale"] is True


def test_commit_to_github_when_token_is_set(client, monkeypatch):
    calls = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        if url == study_edits.TOKENINFO:
            return types.SimpleNamespace(status_code=200, headers={"content-type": "application/json"},
                                         json=lambda: {"aud": "cid.apps.googleusercontent.com", "email": OWNER,
                                                       "email_verified": "true",
                                                       "exp": str(int(study_edits.time.time()) + 600)})
        calls["get"] = url
        return types.SimpleNamespace(status_code=200, json=lambda: {"sha": "oldsha"})

    def fake_put(url, json=None, headers=None, timeout=None):
        calls["put"] = (url, json, headers)
        return types.SimpleNamespace(status_code=200,
                                     json=lambda: {"commit": {"sha": "newsha123456", "html_url": "https://x/c"}})

    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")
    monkeypatch.setattr(study_edits.requests, "get", fake_get)
    monkeypatch.setattr(study_edits.requests, "put", fake_put)
    eid = _submit(client, body="## 要提交\n").get_json()["id"]
    client.post("/api/study/auth/google", json={"credential": "x" * 40})
    out = client.post(f"/api/study/edits/{eid}/approve").get_json()
    assert out["synced"] is True and out["commit"] == "newsha1" and "warning" not in out
    url, payload, headers = calls["put"]
    assert url.endswith("/contents/static/study/handouts/demo.md")
    assert payload["sha"] == "oldsha" and payload["branch"] == "main"
    assert headers["Authorization"] == "Bearer ghp_test"
    assert "要提交" in study_edits.base64.b64decode(payload["content"]).decode("utf-8")
    assert client.get("/api/study/me").get_json()["canCommit"] is True


def test_rate_limit_on_submissions(client):
    codes = [_submit(client, body="## 版本%d\n" % i, summary="s%d" % i).status_code
             for i in range(study_edits.WRITE_LIMIT + 1)]
    assert codes[-1] == 429 and codes[:-1] == [200] * study_edits.WRITE_LIMIT


def test_logout_clears_owner(client, monkeypatch):
    _login(client, monkeypatch)
    assert client.get("/api/study/me").get_json()["owner"] is True
    client.post("/api/study/auth/logout")
    assert client.get("/api/study/me").get_json()["owner"] is False


def test_github_failure_surfaces_the_reason(client, monkeypatch):
    """GitHub 拒絕時要把原因帶回來，否則只看到狀態碼無從判斷。"""
    def fake_get(url, params=None, headers=None, timeout=None):
        if url == study_edits.TOKENINFO:
            return types.SimpleNamespace(status_code=200, headers={"content-type": "application/json"},
                                         json=lambda: {"aud": "cid.apps.googleusercontent.com", "email": OWNER,
                                                       "email_verified": "true",
                                                       "exp": str(int(study_edits.time.time()) + 600)})
        return types.SimpleNamespace(status_code=404, json=lambda: {})

    def fake_put(url, json=None, headers=None, timeout=None):
        return types.SimpleNamespace(
            status_code=403, json=lambda: {"message": "Resource not accessible by personal access token"})

    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")
    monkeypatch.setattr(study_edits.requests, "get", fake_get)
    monkeypatch.setattr(study_edits.requests, "put", fake_put)
    eid = _submit(client, body="## 要提交\n").get_json()["id"]
    client.post("/api/study/auth/google", json={"credential": "x" * 40})
    out = client.post(f"/api/study/edits/{eid}/approve").get_json()
    assert out["synced"] is False and out["version"] == 1
    assert "Resource not accessible" in out["warning"]
    assert "Contents 的寫入權" in out["warning"]


def _gh(monkeypatch, put_status=200, message=""):
    def fake_get(url, params=None, headers=None, timeout=None):
        if url == study_edits.TOKENINFO:
            return types.SimpleNamespace(status_code=200, headers={"content-type": "application/json"},
                                         json=lambda: {"aud": "cid.apps.googleusercontent.com", "email": OWNER,
                                                       "email_verified": "true",
                                                       "exp": str(int(study_edits.time.time()) + 600)})
        return types.SimpleNamespace(status_code=404, json=lambda: {})

    def fake_put(url, json=None, headers=None, timeout=None):
        if put_status in (200, 201):
            return types.SimpleNamespace(status_code=put_status,
                                         json=lambda: {"commit": {"sha": "abcdef1234", "html_url": "https://x/c"}})
        return types.SimpleNamespace(status_code=put_status, json=lambda: {"message": message})

    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")
    monkeypatch.setattr(study_edits.requests, "get", fake_get)
    monkeypatch.setattr(study_edits.requests, "put", fake_put)


def test_failed_version_can_be_pushed_later(client, monkeypatch):
    """權杖權限一開始不足時版本照樣成立，修好後補推，不必重做編輯。"""
    _gh(monkeypatch, 403, "Resource not accessible by personal access token")
    eid = _submit(client, body="## 第一版\n").get_json()["id"]
    client.post("/api/study/auth/google", json={"credential": "x" * 40})
    assert client.post(f"/api/study/edits/{eid}/approve").get_json()["synced"] is False
    assert client.post("/api/study/handouts/demo/versions/1/sync").status_code == 502
    _gh(monkeypatch, 200)   # 權限修好
    out = client.post("/api/study/handouts/demo/versions/1/sync").get_json()
    assert out["synced"] is True and out["commit"] == "abcdef1"
    v = client.get("/api/study/handouts/demo/versions").get_json()["versions"][0]
    assert v["synced"] is True and v["commitUrl"] == "https://x/c"
    assert client.post("/api/study/handouts/demo/versions/1/sync").status_code == 409


def test_sync_only_covers_the_latest_version(client, monkeypatch):
    _gh(monkeypatch, 403, "nope")
    client.post("/api/study/auth/google", json={"credential": "x" * 40})
    for i in (1, 2):
        eid = _submit(client, body="## 第%d版\n" % i, summary="s%d" % i).get_json()["id"]
        client.post(f"/api/study/edits/{eid}/approve")
    _gh(monkeypatch, 200)
    r = client.post("/api/study/handouts/demo/versions/1/sync")
    assert r.status_code == 409 and "v2" in r.get_json()["message"]
    assert client.post("/api/study/handouts/demo/versions/2/sync").status_code == 200


def test_sync_needs_owner(client, monkeypatch):
    _gh(monkeypatch, 403, "nope")
    client.post("/api/study/auth/google", json={"credential": "x" * 40})
    eid = _submit(client, body="## 一版\n").get_json()["id"]
    client.post(f"/api/study/edits/{eid}/approve")
    client.post("/api/study/auth/logout")
    assert client.post("/api/study/handouts/demo/versions/1/sync").status_code == 403
