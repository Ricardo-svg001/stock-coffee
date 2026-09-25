import importlib.util
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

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
            "captured_at": "2026-09-25T14:30:00+08:00",
            "leaders": [{
                "rank": 1,
                "symbol": "00981A",
                "name": "主動統一台股增長",
                "returns": {"6m": 58.53},
                "nav": [
                    {"date": "2026/08/01", "nav": 20.0, "return_pct": 0.0},
                    {"date": "2026/09/01", "nav": 23.0, "return_pct": 15.0},
                ],
                "holdings": {"as_of": "2026/09/24", "rows": [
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
        self.assertIn('"holdings_as_of": "2026/09/24"', html)
        self.assertIn("同期投報率", html)
        self.assertIn("const DATA=", html)
        self.assertIn("資料擷取時間：2026/09/25 14:30", html)
        self.assertIn("每月 1 日與 16 日起重新整理", html)
        self.assertIn("href='/active-etfs?period=1m'", html)
        for period in ("1m", "3m", "6m", "1y"):
            self.assertIn(f"data-chart-period='{period}'", html)
        self.assertIn("const CHART_MONTHS=", html)
        self.assertIn("chartSvg.addEventListener('pointermove'", html)
        self.assertIn("區間報酬 ", html)
        self.assertNotIn("__DATA_TIME__", html)
        self.assertNotIn("__AUTO_REFRESH__", html)
        self.assertNotIn("__CHART_PERIOD__", html)

    def test_half_month_boundary_and_stale_snapshot_are_nonblocking(self):
        mod = load_module()
        tz = ZoneInfo("Asia/Taipei")
        self.assertEqual(mod._half_month_slot(datetime(2026, 9, 15, 23, 59, tzinfo=tz)), "2026-09-01")
        self.assertEqual(mod._half_month_slot(datetime(2026, 9, 16, 0, 0, tzinfo=tz)), "2026-09-16")
        self.assertEqual(mod._half_month_slot(datetime(2026, 10, 1, 0, 0, tzinfo=tz)), "2026-10-01")
        self.assertTrue(mod._source_date("09/24").endswith("/09/24"))
        snapshot = {"slot": "2026-09-01", "captured_at": "2026-09-01T08:00:00+08:00",
                    "universe_count": 1, "rankings": {"6m": ["00981A"]},
                    "profiles": {"00981A": {"symbol": "00981A", "returns": {"6m": 12.3}}},
                    "details": {}}
        with tempfile.TemporaryDirectory() as cache_dir, patch.dict(os.environ, {"TW_CACHE_DIR": cache_dir}), \
                patch.object(mod, "_half_month_slot", return_value="2026-09-16"), \
                patch.object(mod, "_schedule_refresh") as schedule:
            mod._write_snapshot(snapshot)
            payload = mod.page_payload("6m")
            schedule.assert_called_once()
            self.assertTrue(payload["stale"])
            self.assertEqual(payload["leaders"][0]["returns"]["6m"], 12.3)
            self.assertIn("顯示上次資料", mod.render_page(payload))

    def test_snapshot_uses_taiwan_cache_in_combined_app(self):
        mod = load_module()
        with tempfile.TemporaryDirectory() as data_root, patch.dict(os.environ, {
            "DATA_ROOT": data_root, "CACHE_DIR": os.path.join(data_root, "us")}, clear=True):
            self.assertEqual(mod._snapshot_path(), os.path.join(data_root, "tw", "active_etf_snapshot.json"))

    def test_old_snapshot_refreshes_to_gain_year_history(self):
        mod = load_module()
        snapshot = {"slot": "2026-09-16", "captured_at": "2026-09-24T08:00:00+08:00",
                    "rankings": {"6m": []}, "profiles": {}, "details": {}}
        with tempfile.TemporaryDirectory() as cache_dir, patch.dict(os.environ, {"TW_CACHE_DIR": cache_dir}), \
                patch.object(mod, "_half_month_slot", return_value="2026-09-16"), \
                patch.object(mod, "_schedule_refresh") as schedule:
            mod._write_snapshot(snapshot)
            self.assertTrue(mod.page_payload("6m")["stale"])
            schedule.assert_called_once()

    def test_nav_chart_source_keeps_more_than_thirty_days(self):
        mod = load_module()
        dates = [datetime(2026, 7, 1) + timedelta(days=i) for i in range(45)]
        body = " ".join((",".join(d.strftime("%Y%m%d") for d in dates),
                         ",".join(str(10 + i / 10) for i in range(45)),
                         ",".join(str(9 + i / 10) for i in range(45))))

        def get_chart(url, min_length=200):
            self.assertIn("Basic0003BCD.xdjbcd", url)
            self.assertEqual(min_length, 1)
            return body

        with patch.object(mod, "_get_html", side_effect=get_chart):
            rows = mod.fetch_nav_history("00981A")
        self.assertEqual(len(rows), 45)
        self.assertEqual(rows[-1]["nav"], 14.4)
        self.assertNotIn("return_pct", rows[-1])

    def test_snapshot_fetches_each_profile_once_for_all_periods(self):
        mod = load_module()
        profiles = {
            "00981A": {"symbol": "00981A", "returns": {"1m": 2.0, "3m": 3.0, "6m": 4.0, "1y": 5.0}},
            "00982A": {"symbol": "00982A", "returns": {"1m": 4.0, "3m": 2.0, "6m": 1.0, "1y": 3.0}},
        }
        calls = []

        def fetch_profile(symbol):
            calls.append(symbol)
            return profiles[symbol]

        with patch.object(mod, "discover_active_etfs", return_value=list(profiles)), \
                patch.object(mod, "fetch_return_profile", side_effect=fetch_profile), \
                patch.object(mod, "fetch_nav_history", return_value=[]), \
                patch.object(mod, "fetch_holdings", return_value={"rows": []}):
            snapshot = mod._build_snapshot()
        self.assertCountEqual(calls, list(profiles))
        self.assertEqual(snapshot["rankings"]["1m"][0], "00982A")
        self.assertEqual(snapshot["rankings"]["6m"][0], "00981A")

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

    def test_moneydj_declared_utf8_overrides_http_default(self):
        mod = load_module()

        class Response:
            content = '<meta charset="UTF-8"><p>淨值</p>'.encode("utf-8") + b" " * 200
            encoding = "ISO-8859-1"

            def raise_for_status(self):
                pass

            @property
            def text(self):
                return self.content.decode(self.encoding)

        class Session:
            def get(self, url, timeout):
                return Response()

        mod._HTTP_LOCAL.session = Session()
        self.assertIn("淨值", mod._get_html("https://example.test/etf"))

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
