import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = ROOT / "markets" / "tw" / "active_etf.py"
APP_TEXT = (ROOT / "markets" / "tw" / "app.py").read_text()


def load_module():
    spec = importlib.util.spec_from_file_location("tw_active_etf_test_mod", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_active_etf_page_renders_top_five_chart_and_holdings():
    mod = load_module()
    payload = {
        "period": "6m",
        "universe_count": 12,
        "leaders": [
            {
                "rank": 1,
                "symbol": "00981A",
                "name": "主動統一台股增長",
                "returns": {"6m": 58.53},
                "nav": [
                    {"date": "2026/08/01", "nav": 20.0, "return_pct": 0.0},
                    {"date": "2026/09/01", "nav": 23.0, "return_pct": 15.0},
                ],
                "holdings": {"rows": [
                    {"name": "台積電(2330.TW)", "weight": 10.12},
                    {"name": "聯發科(2454.TW)", "weight": 9.18},
                ]},
            }
        ],
    }
    html = mod.render_page(payload)
    assert "主動式 ETF 報酬率統計" in html
    assert "00981A" in html
    assert "58.53%" in html
    assert "台積電(2330.TW)" in html
    assert "同期投報率" in html
    assert "const DATA=" in html


def test_active_etf_navigation_and_route_are_registered():
    assert 'href="/active-etfs"' in APP_TEXT
    assert '@app.route("/active-etfs")' in APP_TEXT
    assert "page_payload(period)" in APP_TEXT
