import json
import sys
import types
import unittest
from pathlib import Path

sys.modules.setdefault(
    "holidays", types.SimpleNamespace(country_holidays=lambda *args, **kwargs: {}))
import app


ROOT = Path(__file__).resolve().parents[1]


class DeductionBacktestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.history = json.loads(
            (ROOT / "deduction_index_10y_seed.json").read_text(encoding="utf-8"))
        cls.result = app._deduction_index_backtest(sorted(cls.history.items()))

    def test_flat_deduction_has_only_period_results(self):
        result = app._ma_deduction(list(range(100, 240)), 239)
        self.assertEqual(set(result), {"60", "120"})
        self.assertTrue(all("days" in row and "ma" in row for row in result.values()))

    def test_seed_backtest_is_stable_and_has_complete_horizon_denominators(self):
        self.assertEqual(self.result["event_count"], 13)
        self.assertEqual(set(self.result["horizons"]),
                         {str(month) for month in range(3, 13)})
        for month in range(3, 13):
            months, sessions = str(month), month * 21
            expected = sum(
                event["followup_sessions"] >= sessions
                or (event["half_break"]["sessions"] is not None
                    and event["half_break"]["sessions"] <= sessions)
                for event in self.result["events"])
            self.assertEqual(self.result["horizons"][months]["eligible"], expected)
            self.assertNotIn("short_breaks", self.result["horizons"][months])

    def test_contract_contains_only_half_year_break_events(self):
        self.assertNotIn("short_median_months", self.result)
        self.assertTrue(all("short_break" not in event
                            for event in self.result["events"]))

    def test_every_reported_half_year_break_meets_three_day_five_percent_rule(self):
        ordered = sorted((date, float(close)) for date, close in self.history.items())
        dates = [row[0] for row in ordered]
        closes = [row[1] for row in ordered]
        period = 120
        moving = {}
        total = sum(closes[:period])
        moving[dates[period - 1]] = total / period
        for index in range(period, len(closes)):
            total += closes[index] - closes[index - period]
            moving[dates[index]] = total / period
        for event in self.result["events"]:
            end_date = event["half_break"]["date"]
            if not end_date:
                continue
            end = dates.index(end_date)
            for index in range(end - 2, end + 1):
                self.assertLessEqual(closes[index], moving[dates[index]] * 0.95)

    def test_2021_signal_links_to_the_2022_bear_break(self):
        event = next(row for row in self.result["events"]
                     if row["signal_date"] == "2021-07-26")
        self.assertEqual(event["half_break"]["date"], "2022-04-27")
        self.assertEqual(event["half_break"]["sessions"], 183)

    def test_march_2022_is_not_a_five_percent_break(self):
        ordered = sorted((date, float(close)) for date, close in self.history.items())
        dates = [row[0] for row in ordered]
        closes = [row[1] for row in ordered]
        end = dates.index("2022-03-07")
        ma120 = sum(closes[end - 119:end + 1]) / 120
        self.assertGreater(closes[end], ma120 * 0.95)

    def test_ten_to_twelve_month_breaks_are_included(self):
        event = next(row for row in self.result["events"]
                     if row["signal_date"] == "2021-05-12")
        self.assertEqual(event["half_break"]["date"], "2022-04-27")
        self.assertEqual(event["half_break"]["sessions"], 235)
        self.assertEqual(self.result["horizons"]["12"]["half_pct"], 41.7)

    def test_interface_explains_method_before_event_and_probability_tables(self):
        with app.app.test_client() as client:
            body = client.get("/deduction").get_data(as_text=True)
        conditions = body.index("回測條件")
        events = body.index("首次回檔與首次跌破時間")
        probabilities = body.index("時間推移與累積跌破機率")
        self.assertLess(conditions, events)
        self.assertLess(events, probabilities)
        self.assertIn("超過 12 個月後，與原始回檔的因果關聯已不足", body)


if __name__ == "__main__":
    unittest.main()
