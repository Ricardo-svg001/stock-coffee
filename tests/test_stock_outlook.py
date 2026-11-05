"""Publication, month rollover, scope and real US page rendering regressions."""
import ast
from copy import deepcopy
from datetime import date, datetime
from html import escape
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import stock_outlook as outlook

TODAY = date(2026, 10, 3)


def report(updated_at="2026-10-03"):
    return {
        "status": "published", "updated_at": updated_at,
        "sections": {key: {"text": ("研究測試文字" * 30), "source_ids": ["ir", "news"]}
                     for key, _ in outlook.SECTIONS},
        "sources": [
            {"id": "ir", "title": "公司公告", "publisher": "投資人關係",
             "url": "https://example.com/ir", "primary": True, "accessed_at": updated_at},
            {"id": "news", "title": "產業資料", "publisher": "資料機構",
             "url": "https://example.com/news", "primary": False, "accessed_at": updated_at},
        ],
    }


def tw_stocks():
    return [(str(1000 + i), "測試公司" + str(i), 300 - i, "產業") for i in range(60)]


def us_stocks():
    return [{"symbol": s, "name": s, "mktcap": 300 - i}
            for i, s in enumerate(["GOOGL", "GOOG"] + ["S" + str(i) for i in range(60)])]


def month_data(month="2026-10"):
    return {"schema_version": 1, "month": month,
            "selection": {
                "tw": {"as_of": "2026-08-27", "companies": outlook.select_companies("tw", tw_stocks())},
                "us": {"as_of": "2026-08-24", "companies": outlook.select_companies("us", us_stocks())}},
            "reports": {"tw": {}, "us": {}}}


@pytest.fixture
def archives(tmp_path, monkeypatch):
    monkeypatch.setattr(outlook, "DATA_DIR", tmp_path)
    def write(data):
        tmp_path.joinpath(data["month"] + ".json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return write


def test_tw_scope_is_first_fifty_companies(archives):
    archives(month_data())
    assert outlook.get_outlook("tw", "1049", tw_stocks(), TODAY)["eligible"]
    assert not outlook.get_outlook("tw", "1050", tw_stocks(), TODAY)["eligible"]
    assert outlook.render_outlook(outlook.get_outlook("tw", "1050", tw_stocks(), TODAY), "tw") == ""


def test_us_share_classes_share_report_and_keep_fifty_companies(archives):
    data = month_data()
    data["reports"]["us"]["GOOGL"] = report()
    archives(data)
    companies = outlook.select_companies("us", us_stocks())
    assert len(companies) == 50
    assert companies[-1]["market_rank"] == 51
    assert outlook.get_outlook("us", "goog", us_stocks(), TODAY)["status"] == "published"
    assert outlook.get_outlook("us", "S48", us_stocks(), TODAY)["eligible"]
    assert not outlook.get_outlook("us", "S49", us_stocks(), TODAY)["eligible"]


def test_current_cache_wins_over_old_selection(archives):
    archives(month_data())
    assert not outlook.get_outlook("us", "GOOGL", [{"symbol": "NEW"}], TODAY)["eligible"]
    assert outlook.get_outlook("us", "NEW", [{"symbol": "NEW"}], TODAY)["selection_basis"] == "current_cache"


def test_snapshot_discloses_actual_date_and_pending_state(archives):
    archives(month_data())
    result = outlook.get_outlook("tw", "1000", today=TODAY)
    html = outlook.render_outlook(result, "tw")
    assert result["status"] == "pending"
    assert "2026-08-27" in html
    assert "尚未更新" in html


def test_new_draft_month_keeps_previous_reviewed_report(archives):
    previous = month_data("2026-09")
    previous["reports"]["tw"]["1000"] = report("2026-09-20")
    archives(previous)
    current = month_data()
    current["reports"]["tw"]["1000"] = {"status": "draft"}
    archives(current)
    result = outlook.get_outlook("tw", "1000", tw_stocks(), TODAY)
    assert result["report_month"] == "2026-09"
    assert result["needs_update"] is True
    assert "2026-09-20" in outlook.render_outlook(result, "tw")
    assert "本月尚待更新" in outlook.render_outlook(result, "tw")


def test_current_report_replaces_older_report(archives):
    previous = month_data("2026-09")
    previous["reports"]["tw"]["1000"] = report("2026-09-20")
    archives(previous)
    current = month_data()
    current["reports"]["tw"]["1000"] = report()
    archives(current)
    result = outlook.get_outlook("tw", "1000", tw_stocks(), TODAY)
    assert result["updated_at"] == "2026-10-03"
    assert result["needs_update"] is False


def test_future_and_corrupt_archives_do_not_hide_previous_month(archives):
    previous = month_data("2026-09")
    previous["reports"]["tw"]["1000"] = report("2026-09-20")
    archives(previous)
    outlook.DATA_DIR.joinpath("2026-10.json").write_text("{", encoding="utf-8")
    future = month_data("2026-11")
    future["reports"]["tw"]["1000"] = report("2026-11-01")
    archives(future)
    assert outlook.get_outlook("tw", "1000", tw_stocks(), TODAY)["updated_at"] == "2026-09-20"


@pytest.mark.parametrize("mutation", [
    lambda r: r.update(status="draft"),
    lambda r: r.update(updated_at="2026-10-04"),
    lambda r: r.update(sources=[]),
    lambda r: r["sources"][0].update(primary=False),
    lambda r: r["sources"][0].update(url="javascript:alert(1)"),
    lambda r: r["sources"][0].update(url="https://[broken"),
    lambda r: r["sources"][1].update(id="ir"),
    lambda r: r["sources"][0].update(accessed_at="2026-10-04"),
    lambda r: r["sources"][0].update(published_at="2026-10-04"),
    lambda r: r["sections"]["industry_trends"].update(source_ids=["missing"]),
    lambda r: r["sections"]["industry_trends"].update(source_ids=[{}]),
    lambda r: r["sections"]["industry_trends"].update(text=""),
    lambda r: r.update(sections=[]),
    lambda r: r.update(sections={key: {"text": "短文", "source_ids": ["ir"]} for key, _ in outlook.SECTIONS}),
])
def test_invalid_article_is_never_published(mutation, archives):
    invalid = report()
    mutation(invalid)
    assert outlook.validate_report(invalid, TODAY)
    data = month_data()
    data["reports"]["tw"]["1000"] = invalid
    archives(data)
    assert outlook.get_outlook("tw", "1000", tw_stocks(), TODAY)["status"] == "pending"


def test_html_escapes_source_and_article_text(archives):
    data = month_data()
    article = report()
    article["sections"]["industry_trends"]["text"] += "<script>alert(1)</script> 25%"
    article["sources"][0]["title"] = "<img src=x onerror=alert(1)>"
    article["sources"][0]["url"] = 'https://example.com/?q="><script>'
    data["reports"]["us"]["GOOGL"] = article
    archives(data)
    html = outlook.render_outlook(outlook.get_outlook("us", "GOOG", us_stocks(), TODAY), "us")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "&lt;img" in html
    assert 'rel="noopener noreferrer"' in html
    assert "25%" in html


def test_complete_release_requires_all_hundred_articles():
    data = month_data()
    assert not outlook.validate_month(data, TODAY)
    errors = outlook.validate_month(data, TODAY, require_complete=True)
    assert len(errors) == 100
    for market in ("tw", "us"):
        for company in data["selection"][market]["companies"]:
            data["reports"][market][company["symbol"]] = report()
    assert not outlook.validate_month(data, TODAY, require_complete=True)


def test_month_validation_rejects_wrong_dates_and_duplicate_companies():
    data = month_data()
    data["selection"]["tw"]["companies"][-1] = deepcopy(data["selection"]["tw"]["companies"][0])
    data["reports"]["us"]["GOOGL"] = report("2026-09-20")
    assert outlook.validate_month(data, TODAY)


def test_repository_archives_validate_but_are_not_assumed_complete():
    for path in (ROOT / "research/outlooks").glob("*.json"):
        data = json.loads(path.read_text())
        assert not outlook.validate_month(data, TODAY)
        if data.get("publication_status") == "published":
            assert not outlook.validate_month(data, TODAY, require_complete=True)


@pytest.mark.parametrize("symbol,expected", [("GOOG", True), ("S49", False)])
def test_us_stock_page_actually_renders_scoped_outlook(symbol, expected, archives):
    data = month_data()
    data["reports"]["us"]["GOOGL"] = report()
    archives(data)
    # Execute the actual route body with local caches; no live finance calls.
    source = (ROOT / "markets/us/app.py").read_text()
    tree = ast.parse(source)
    fn = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "stock_page")
    fn.decorator_list = []
    namespace = {
        "request": SimpleNamespace(args={"code": symbol}),
        "_load_cache": lambda key, fallback: us_stocks() if key == "universe.json" else fallback,
        "_utcnow": lambda: datetime(2026, 10, 3),
        "zh_company": lambda code, name: name,
        "html_escape": escape,
        "re": re,
        "_active_etf_module": lambda: SimpleNamespace(add_cafe_navigation=lambda html, *a: html),
        "_public_base_path": lambda: "/us",
        "STOCK_PAGE_DESKTOP_CSS": "",
        "us_volume_history": lambda *args, **kwargs: {},
        "json": __import__("json"),
        "US_PRICE_CHART_JS": "",
        "US_PRICE_CHART_CSS": "",
        "app": SimpleNamespace(response_class=lambda html, **kwargs: SimpleNamespace(body=html, headers={})),
    }
    with pytest.MonkeyPatch.context() as patch:
        original = outlook.get_outlook
        patch.setattr(outlook, "get_outlook", lambda market, code, stocks=None:
                      original(market, code, stocks, TODAY))
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(ROOT / "markets/us/app.py"), "exec"), namespace)
        response = namespace["stock_page"]()
    assert ("stock-outlook-card" in response.body) is expected
    assert "__STOCK_OUTLOOK__" not in response.body
    assert "今年與去年季度 EPS" in response.body
    assert response.headers["Cache-Control"] == "private, no-store"


def test_published_month_automatically_requires_all_hundred_articles():
    data = month_data()
    data["publication_status"] = "published"
    assert len(outlook.validate_month(data, TODAY)) == 100
    for market in ("tw", "us"):
        for company in data["selection"][market]["companies"]:
            data["reports"][market][company["symbol"]] = report()
    assert not outlook.validate_month(data, TODAY)
    missing = data["selection"]["us"]["companies"][-1]["symbol"]
    del data["reports"]["us"][missing]
    assert any(missing + " 缺少文章" in error for error in outlook.validate_month(data, TODAY))
