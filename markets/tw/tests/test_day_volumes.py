import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.modules.setdefault(
    "holidays", types.SimpleNamespace(country_holidays=lambda *args, **kwargs: {}))
import app


TWSE = {"stat": "OK", "tables": [
    {"fields": ["指數", "收盤指數"], "data": [["發行量加權股價指數", "27,000"]]},
    {"fields": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "收盤價"],
     "data": [["2330", "台積電", "31,234,567", "1", "1", "1,200.00"],
              ["0050", "元大台灣50", "9,000,000", "1", "1", "190"],
              ["2454", "聯發科", "--", "1", "1", "1,500"]]},
]}


class VolumeParserTests(unittest.TestCase):
    def test_reads_volume_column_by_header_name(self):
        got = app._volume_map_from_json(TWSE)
        # 與 day_*.json 同一套代號規則（四位數字）；"--" 空值略過
        self.assertEqual(got, {"2330": 31234567, "0050": 9000000})

    def test_tpex_new_format_and_legacy_aadata(self):
        new = {"tables": [{"fields": ["代號", "名稱", "收盤", "漲跌", "開盤", "最高", "最低",
                                       "均價 ", "成交股數  ", "成交金額(元)"],
                           "data": [["6488", "環球晶", "500", "+1", "1", "1", "1", "1",
                                     "1,250,000", "1"]]}]}
        legacy = {"aaData": [["8069", "元太", "200", "+1", "1", "1", "1", "1", "3,400,000"]]}
        self.assertEqual(app._volume_map_from_json(new), {"6488": 1250000})
        self.assertEqual(app._volume_map_from_json(legacy), {"8069": 3400000})
        self.assertEqual(app._volume_map_from_json({"stat": "很抱歉"}), {})


class DayVolumeCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(app, "CACHE_DIR", self.tmp.name)
        self.patch.start()
        self.sleep = mock.patch.object(app.time, "sleep")
        self.sleep.start()

    def tearDown(self):
        self.sleep.stop()
        self.patch.stop()
        self.tmp.cleanup()

    def read(self, ymd):
        with open(os.path.join(self.tmp.name, "dayvol_%s.json" % ymd), encoding="utf-8") as f:
            return json.load(f)

    def test_merges_listed_and_otc_and_caches(self):
        with mock.patch.object(app, "_twse_day_volumes", return_value={"2330": 1000}), \
                mock.patch.object(app, "_tpex_day_volumes", return_value={"6488": 2000}), \
                mock.patch.object(app, "_finmind_day_volumes") as fm:
            got = app._get_day_volumes(datetime(2026, 11, 3))
        self.assertEqual(got, {"2330": 1000, "6488": 2000})
        fm.assert_not_called()
        self.assertEqual(self.read("20261103"), {"volumes": got, "otc": True, "opens": {}})
        # 第二次只讀檔
        with mock.patch.object(app, "_twse_day_volumes") as twse:
            self.assertEqual(app._get_day_volumes(datetime(2026, 11, 3)), got)
        twse.assert_not_called()

    def test_holiday_is_cached_but_failure_is_not(self):
        with mock.patch.object(app, "_twse_day_volumes", return_value=None), \
                mock.patch.object(app, "_tpex_day_volumes", return_value={}), \
                mock.patch.object(app, "_finmind_day_volumes", return_value={}):
            self.assertIsNone(app._get_day_volumes(datetime(2026, 10, 10)))
        self.assertEqual(self.read("20261010"), {"volumes": None})
        with mock.patch.object(app, "_twse_day_volumes", side_effect=OSError("down")), \
                mock.patch.object(app, "_tpex_day_volumes", return_value={}), \
                mock.patch.object(app, "_finmind_day_volumes", side_effect=OSError("down")):
            self.assertEqual(app._get_day_volumes(datetime(2026, 11, 2)), {})
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "dayvol_20261102.json")))

    def test_finmind_fills_missing_otc(self):
        with mock.patch.object(app, "_twse_day_volumes", return_value={"2330": 1000}), \
                mock.patch.object(app, "_tpex_day_volumes", return_value={}), \
                mock.patch.object(app, "_finmind_day_volumes",
                                  return_value={"2330": 999, "6488": 2000}):
            got = app._get_day_volumes(datetime(2026, 11, 3))
        self.assertEqual(got, {"2330": 1000, "6488": 2000})   # 官方值優先
        self.assertTrue(self.read("20261103")["otc"])

    def test_read_only_series_in_lots_and_prefetch_uses_trading_days(self):
        app._save_cache("day_20261103.json", {"closes": {"2330": 1200}})
        app._save_cache("day_20261010.json", {"closes": None})
        app._save_cache("dayvol_20261103.json", {"volumes": {"2330": 31234567}, "otc": True,
                                                 "opens": {"2330": 1180.0}})
        with mock.patch.object(app, "_twse_day_volumes") as twse:
            series = app.get_volume_series("2330", ["2026-11-03", "2026-11-04"])
            self.assertEqual(app._prefetch_day_volumes(), 1)
        twse.assert_not_called()
        self.assertEqual(series, {"2026-11-03": 31235})


class StockChartVolumeTests(unittest.TestCase):
    def test_chart_rendering_has_volume_tooltip_hooks(self):
        self.assertIn("function stockChartGeo(rows)", app.PAGE)
        self.assertIn("stock-chart-tip-vol", app.PAGE)
        self.assertIn("成交量 ${Number(v).toLocaleString()} 張", app.PAGE)
        self.assertIn('_stage("個股成交量（個股頁走勢圖）")', app.APP_SOURCE
                      if hasattr(app, "APP_SOURCE") else open(app.__file__, encoding="utf-8").read())


if __name__ == "__main__":
    unittest.main()


class FinmindVolumeFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(app, "CACHE_DIR", self.tmp.name)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_finmind_download_keeps_volume_and_stock_page_falls_back(self):
        resp = mock.Mock()
        resp.raise_for_status = lambda: None
        resp.json.return_value = {"status": 200, "data": [
            {"date": "2026-11-03", "close": 100, "Trading_Volume": 1234567},
            {"date": "2026-11-04", "close": 101, "Trading_Volume": 2000400}]}
        with mock.patch.object(app.requests, "get", return_value=resp):
            app._finmind_stock_long_close("6488")
        # dayvol 有的那天用 dayvol，沒有的那天退回 FinMind 逐檔成交量
        app._save_cache("dayvol_20261104.json", {"volumes": {"6488": 9000000}, "otc": True})
        got = app.get_volume_bulk(["6488"], ["2026-11-03", "2026-11-04"])
        self.assertEqual(got, {"6488": {"2026-11-03": 1235, "2026-11-04": 9000}})
        self.assertEqual(app.get_volume_series("6488", ["2026-11-03"]), {"2026-11-03": 1235})

    def test_canslim_chart_rows_include_volume(self):
        self.assertIn("canslimWireCharts(list)", app.PAGE)
        self.assertIn("data-cs-chart-box", app.PAGE)


class DayOpenTests(unittest.TestCase):
    def test_open_map_reads_twse_and_tpex_layouts(self):
        twse = {"tables": [{"fields": ["證券代號", "證券名稱", "成交股數", "開盤價", "收盤價"],
                            "data": [["2330", "台積電", "1,000", "1,180.00", "1,200.00"]]}]}
        self.assertEqual(app._open_map_from_json(twse), {"2330": 1180.0})
        tpex = {"aaData": [["6488", "環球晶", "500.00", "+5", "495.00"]]}
        self.assertEqual(app._open_map_from_json(tpex), {"6488": 495.0})

    def test_old_dayvol_without_opens_is_refetched_once(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(app, "CACHE_DIR", tmp), \
                mock.patch.object(app.time, "sleep"):
            app._save_cache("dayvol_20261103.json", {"volumes": {"2330": 1}, "otc": True})
            with mock.patch.object(app, "_twse_day_volumes", return_value={"2330": 2}) as twse, \
                    mock.patch.object(app, "_tpex_day_volumes", return_value={"6488": 3}):
                app._get_day_volumes(datetime(2026, 11, 3))
            twse.assert_called_once()
            self.assertIn("opens", app._load_cache("dayvol_20261103.json", None))
            self.assertEqual(app._get_day_volumes(datetime(2026, 11, 3), fetch=False), {"2330": 2, "6488": 3})
