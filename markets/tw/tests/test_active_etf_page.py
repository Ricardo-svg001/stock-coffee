import importlib.util
import sys
import unittest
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


class ActiveEtfPageTest(unittest.TestCase):
    def test_active_etf_page_renders_top_five_chart_and_holdings(self):
        mod = load_module()
        payload = {
            "period": "6m",
            "universe_count": 12,
            "leaders": [{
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
            }],
        }
        html = mod.render_page(payload)
        self.assertIn("主動式 ETF 報酬率統計", html)
        self.assertIn("00981A", html)
        self.assertIn("58.53%", html)
        self.assertIn("台積電(2330.TW)", html)
        self.assertIn("同期投報率", html)
        self.assertIn("const DATA=", html)

    def test_active_etf_navigation_and_route_are_registered(self):
        self.assertIn('href="/active-etfs"', APP_TEXT)
        self.assertIn('@app.route("/active-etfs")', APP_TEXT)
        self.assertIn("page_payload(period)", APP_TEXT)


if __name__ == "__main__":
    unittest.main()
