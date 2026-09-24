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

    def test_active_etf_route_returns_200_with_loaded_module(self):
        import importlib.util
        app_path = ROOT / "markets" / "tw" / "app.py"
        spec = importlib.util.spec_from_file_location("tw_app_active_etf_route_test", app_path)
        app_mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = app_mod
        spec.loader.exec_module(app_mod)

        class FakeModule:
            @staticmethod
            def page_payload(period):
                return {"period": period, "universe_count": 1, "leaders": []}

            @staticmethod
            def render_page(payload):
                return "<html><body>active etf ok</body></html>"

        app_mod._active_etf_module = lambda: FakeModule
        resp = app_mod.app.test_client().get("/active-etfs?period=6m")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("active etf ok", resp.get_data(as_text=True))

    def test_moneydj_multiindex_columns_are_parsed(self):
        mod = load_module()
        import pandas as pd
        table = pd.DataFrame(
            [["市價(09/24)", 10.78, 0.19, 60.83, 139.59],
             ["淨值(09/24)", 11.70, 1.01, 63.00, 140.68]],
            columns=pd.MultiIndex.from_tuples([
                ("項目(單位: %)", ""),
                ("一個月", ""),
                ("三個月", ""),
                ("六個月", ""),
                ("一年", ""),
            ])
        )
        html = "<html><title>主動統一台股增長 - MoneyDJ</title></html>"
        mod._get_html = lambda url: html
        original_read_html = pd.read_html
        pd.read_html = lambda *args, **kwargs: [table]
        try:
            row = mod.fetch_return_profile("00981A")
        finally:
            pd.read_html = original_read_html
        self.assertEqual(row["returns"]["6m"], 63.0)
        self.assertEqual(row["returns"]["1y"], 140.68)

    def test_twse_short_name_column_discovers_active_etf(self):
        mod = load_module()
        import pandas as pd
        table = pd.DataFrame(
            [["00981A", "主動統一台股增長"], ["0050", "元大台灣50"]],
            columns=["證券代號", "證券簡稱"],
        )
        mod._read_tables = lambda url: [table]
        mod._CACHE.clear()
        self.assertEqual(mod.discover_active_etfs(), ["00981A"])

    def test_active_etf_navigation_and_route_are_registered(self):
        self.assertIn('href="/active-etfs"', APP_TEXT)
        self.assertIn('@app.route("/active-etfs")', APP_TEXT)
        self.assertIn("page_payload(period)", APP_TEXT)


if __name__ == "__main__":
    unittest.main()
