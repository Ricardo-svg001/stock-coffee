import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TW = ROOT / "markets" / "tw" / "app.py"
US = ROOT / "markets" / "us" / "app.py"


class BroadInflationIntegrationTest(unittest.TestCase):
    def test_gateway_no_longer_injects_broad_inflation_client(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("extra_head=VERSION_UPDATES_HEAD", source)
        self.assertIn("extra_head=US_HEAD + VERSION_UPDATES_HEAD", source)
        self.assertNotIn("extra_head=BROAD_INFLATION_HEAD + VERSION_UPDATES_HEAD", source)
        self.assertNotIn("US_HEAD + BROAD_INFLATION_HEAD + VERSION_UPDATES_HEAD", source)

    def test_tw_macro_owns_broad_inflation_and_required_housing_anchors(self):
        source = TW.read_text(encoding="utf-8")
        self.assertIn("def _tw_broad_inflation_data():", source)
        self.assertIn('"broad_inflation": broad_inflation', source)
        self.assertIn("html += broadInflationCard(d.broad_inflation);", source)
        self.assertIn('MACRO_CACHE_FILE = "risk_free_rates_v8.json"', source)
        for pair in (
            '"2016Q1": 99.32',
            '"2021Q1": 110.61',
            '"2025Q1": 149.03',
            '"2025Q4": 145.52',
            '"2026Q1": 143.85',
        ):
            self.assertIn(pair, source)

    def test_us_macro_owns_broad_inflation_with_cache_and_deploy_fallback(self):
        source = US.read_text(encoding="utf-8")
        self.assertIn("def _cached_us_hpi_series():", source)
        self.assertIn("def _us_broad_inflation_data(cpi_rows, hpi_rows):", source)
        self.assertIn('"broad_inflation": broad_inflation', source)
        self.assertIn("html += broadInflationCard(data.broad_inflation);", source)
        self.assertIn('MACRO_CACHE_FILE = "us_rate_inflation_v7.json"', source)
        for pair in (
            '"2016-06": 226.57',
            '"2021-06": 336.42',
            '"2025-06": 432.56',
            '"2025-12": 439.97',
            '"2026-06": 442.53',
        ):
            self.assertIn(pair, source)

    def test_broad_inflation_card_keeps_four_periods_and_two_bold_source_lines(self):
        for path in (TW, US):
            source = path.read_text(encoding="utf-8")
            for label in ("近一年", "本年度", "近五年", "近十年"):
                self.assertIn(label, source)
            self.assertIn("broad-source-line", source)
            self.assertIn("font-weight:800", source)
            self.assertIn("CPI 75% + 住宅價格 25%", source)
            self.assertIn("推估通膨資料暫時無法完成計算", source)


if __name__ == "__main__":
    unittest.main()
