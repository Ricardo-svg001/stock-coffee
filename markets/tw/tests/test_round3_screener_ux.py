import os
import pathlib
import sys
import types
import unittest

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class Round3ScreenerUxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = (pathlib.Path(__file__).resolve().parents[1] / "app.py").read_text(
            encoding="utf-8")
        cls.page = app.PAGE

    def test_round2_first_fold_and_nav_untouched(self):
        page = self.page
        self.assertIn("展開市場狀態", page)
        self.assertIn('data-i18n="nav.sec.picks">選股</div>', page)
        self.assertIn('data-i18n="nav.tab.picks">選股</span>', page)
        self.assertIn('data-i18n="p1.title">強勢股篩選</h2>', page)
        self.assertIn(
            "#home:not(.market-data-view) .market-returns-card,#home:not(.market-data-view) .market-breadth-card",
            page,
        )

    def test_cafe_grain_and_warm_results_chrome(self):
        self.assertIn("body::before", self.page)
        self.assertIn("feTurbulence", self.page)
        self.assertIn(".res-cafe", self.page)
        self.assertIn("color-mix(in srgb,var(--milk) 70%,var(--foam))", self.page)

    def test_primary_filters_are_large_pills_with_rfgroup(self):
        self.assertIn("function rfGroup(", self.page)
        self.assertIn("resfilter-primary", self.page)
        self.assertIn("resfilter-more", self.page)
        self.assertIn("t('flt.more','更多條件')", self.page)
        self.assertIn("min-height:44px", self.page)
        self.assertIn("border-radius:999px", self.page)

    def test_default_results_are_sparse_with_why_and_expand(self):
        self.assertIn("t('col.why','為什麼入選')", self.page)
        self.assertIn("function whySelected(", self.page)
        self.assertIn("function momentumCommonKey(", self.page)
        self.assertIn("(n/rows.length)>=0.7", self.page)
        self.assertIn("tbody class=\"res-pair\"", self.page)
        self.assertIn("toggleResDetail", self.page)
        self.assertNotIn("<th>RS60</th>", self.page)
        self.assertNotIn("t('col.strength','近期強弱')}</th>", self.page)


if __name__ == "__main__":
    unittest.main()
