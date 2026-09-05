import json
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
os.environ.setdefault("CACHE_DIR", "/tmp/stock-coffee-growth-seed-test")

try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class GrowthSeedTest(unittest.TestCase):
    def test_growth_rows_have_names_and_include_adjusted_otc(self):
        payload = json.loads(Path(app.GROWTH_SEED_FILE).read_text(encoding="utf-8"))
        empty = [row["code"] for row in payload["rows"]
                 if not str(row.get("name") or "").strip()]
        self.assertEqual(empty, [])
        by_code = {row["code"]: row for row in payload["rows"]}
        self.assertEqual(by_code["2359"]["name"], "所羅門")
        self.assertEqual(by_code["2359"]["industry"], "其他電子")
        self.assertEqual(by_code["2535"]["name"], "達欣工")
        self.assertEqual(by_code["2535"]["industry"], "建材營造")
        self.assertEqual(by_code["5274"]["name"], "信驊")
        self.assertGreater(by_code["5274"]["total_pct"], 1000)
        self.assertEqual(by_code["6488"]["name"], "環球晶")
        self.assertTrue(payload.get("dividend_adjusted"))

    def test_stamp_fills_empty_name_and_industry_from_identity_cache(self):
        identities = {
            "2359": {"name": "所羅門", "name_en": "SOLOMON", "industry": "其他電子"},
        }
        row = {"code": "2359", "name": "", "industry": ""}
        with mock.patch.object(app, "_stock_identity_lookup", return_value=identities):
            app._stamp_name_en_tree(row)
        self.assertEqual(row["name"], "所羅門")
        self.assertEqual(row["industry"], "其他電子")
        self.assertEqual(row["name_en"], "SOLOMON")


if __name__ == "__main__":
    unittest.main()
