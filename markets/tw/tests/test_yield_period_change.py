import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class YieldPeriodChangeTest(unittest.TestCase):
    def test_tw_us_treasury_chart_matches_us_period_change_behavior(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("function yieldPeriodChange(rows,key)", source)
        self.assertIn("bp:(end-start)*100", source)
        self.assertIn('class="yield-period-change"', source)
        self.assertIn('class="yield-change-value"', source)
        self.assertIn('class="yield-change-range"', source)
        for label in ("3個月", "1年", "3年"):
            self.assertIn(label, source)
        self.assertIn("US_YIELD_DAYS=Number(button.dataset.yieldDays)||756", source)

    def test_tw_period_change_uses_same_visible_range_as_chart(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("rows = market==='us' ? rows.slice(-Math.min(rows.length, Number(days)||756)) : rows;", source)
        self.assertIn("yieldPeriodChange(rows,k)", source)
        self.assertIn("ch.bp.toFixed(0)", source)
        self.assertIn("ch.start.toFixed(2)", source)
        self.assertIn("ch.end.toFixed(2)", source)


if __name__ == "__main__":
    unittest.main()
