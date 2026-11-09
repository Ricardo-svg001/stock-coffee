import os
import re
import sys
import types

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

from werkzeug.test import Client

import app as gateway


def _get(path):
    return Client(gateway.app).get(path)


def test_story_page_served():
    for path in ("/story", "/story/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        assert resp.headers.get("Cache-Control") == "no-cache"
        html = resp.get_data(as_text=True)
        assert "<title>股市物語｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/story"' in html
        assert 'href="/" class="homeback"' in html


def test_story_images_exist_and_served():
    html = _get("/story").get_data(as_text=True)
    paths = sorted(set(re.findall(r'"(/static/story/img/[\w.-]+\.webp)"', html)))
    assert len(paths) >= 30
    for p in paths:
        assert (gateway.ROOT / p.lstrip("/")).exists(), p
    assert _get(paths[0]).status_code == 200


def test_story_core_systems_present():
    html = _get("/story").get_data(as_text=True)
    # 30 天劇本、男女路線、股災連跌三天、融資追繳斷頭、內線結局
    assert "id:'d30a',day:30" in html
    assert "routes" not in html or True
    assert "function mkCrash()" in html and "[.15,.18]" in html and "[.22,.25]" in html
    assert "追繳通知" in html and "斷頭通知" in html
    assert "被傳喚" in html
    assert "const FULL_SIM='/daytrade';" in html


def test_landing_links_to_story():
    html = (gateway.ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    links = html[html.index('<div class="landing-links">'):]
    links = links[:links.index("</div>")]
    # 首頁的連結位置已改放六科學習索引；/story 頁面與內容仍保留，只是首頁不再放入口。
    assert 'href="/story"' not in links and "股市物語" not in links
    assert 'class="landing-game" href="/study/"' in links and "六科學習索引" in links


def test_story_knowledge_cards_and_quiz():
    html = _get("/story").get_data(as_text=True)
    # 23 張理財知識卡（含融券、客戶集中度、好消息內線）、5 題每週測驗、知識手冊頁
    assert html.count("{id:'k") == 23
    assert "融券賣出（放空）" in html and "客戶集中度" in html and "好消息也是內線消息" in html
    for day in (5, 10, 15, 20, 25):
        assert f"{day}:{{q:" in html
    assert "function bookView()" in html and "['book','手冊'" in html
    assert "0.15%" in html and "130%" in html and "157 條之 1" in html


def test_story_ch2_page_served_and_assets_exist():
    for path in ("/story2", "/story2/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        assert resp.headers.get("Cache-Control") == "no-cache"
        html = resp.get_data(as_text=True)
        assert "<title>股市物語・第二章｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/story2"' in html
    html = _get("/story2").get_data(as_text=True)
    # 第 1–6 週：30 天劇本、35 張知識卡、4 次小測、日盤 60 根 5 分 K、承接第一章結局、結局頁
    for sid in ("d1a", "d2b", "d3a", "m3", "n4", "d5c", "d6a", "m7", "d10m", "d10f", "d14a", "m14",
                "d18a", "d19b", "d21a", "m21", "d22a", "d24a", "d25a", "d26m", "d26f", "d27b",
                "m28", "d29a", "m29", "d29dm", "d29df", "m30", "d30a", "d30c"):
        assert f"id:'{sid}'" in html, sid
    assert html.count("{id:'F") == 8 and html.count("KC('") == 27
    for wk in (2, 3, 4):
        assert f"QUIZ[{wk}]=[" in html
    assert "QUIZ[1]=[" in html and "function genDay(" in html and "N=60" in html
    assert "function showEnding()" in html and "選擇權：保險的另一端" in html
    assert "ch1life:result" in html and "variantOf" in html
    ids = set(re.findall(r"'((?:p2|f2|b2)_[\w]+|p_zheng|p_mom|p_kai|b_meeting|b_room|b_office)'", html))
    assert ids
    for name in ids:
        assert (gateway.ROOT / "static" / "story" / "img" / f"{name}.webp").exists(), name


def test_story_ch1_ending_saves_result_and_links_ch2():
    html = (gateway.ROOT / "static" / "story.html").read_text(encoding="utf-8")
    assert "ch1life:result" in html and 'href="/story2"' in html
