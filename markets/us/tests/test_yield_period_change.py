import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class YieldPeriodChangeTest(unittest.TestCase):
    def test_us_yield_period_buttons_show_matching_period_change_values(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("function yieldPeriodChange(rows,key)", source)
        self.assertIn("bp:(end-start)*100", source)
        self.assertIn('class="yield-period-change"', source)
        self.assertIn('class="yield-change-value"', source)
        self.assertIn('class="yield-change-range"', source)
        for label in ("3個月", "1年", "3年"):
            self.assertIn(label, source)
        self.assertIn("US_YIELD_DAYS=Number(button.dataset.yieldDays)||756", source)

    def test_yield_period_change_uses_bp_and_endpoint_yields(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("ch.bp.toFixed(0)", source)
        self.assertIn("ch.start.toFixed(2)", source)
        self.assertIn("ch.end.toFixed(2)", source)
        self.assertIn("% → ", source)


if __name__ == "__main__":
    unittest.main()
