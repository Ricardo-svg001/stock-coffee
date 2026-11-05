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
        self.assertEqual(self.read("20261103"), {"volumes": got, "otc": True})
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
        app._save_cache("dayvol_20261103.json", {"volumes": {"2330": 31234567}, "otc": True})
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
