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
        self.assertIn("展開今日市場", page)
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
        self.assertIn("border-radius:var(--radius-full)", self.page)

    def test_default_results_are_sparse_with_why_and_expand(self):
        self.assertIn("t('col.why','為什麼入選')", self.page)
        self.assertIn("function whySelected(", self.page)
        self.assertIn("function momentumCommonKey(", self.page)
        self.assertIn("(n/rows.length)>=0.7", self.page)
        self.assertIn("tbody class=\"res-pair\"", self.page)
        self.assertIn("toggleResDetail", self.page)
        self.assertNotIn("<th>RS60</th>", self.page)
        self.assertNotIn("t('col.strength','近期強弱')}</th>", self.page)

    def test_desktop_screener_aligns_filters_cards_and_sparse_table(self):
        page = self.page
        self.assertIn(
            "#p1>.ptitle,#p1>.pgintro,#p1>.screen-summary,#p1>.screen-presets,#p1>.screen-grid,#p1>.screen-advanced,",
            page,
        )
        self.assertIn(
            "#p1>.screen-tools,#p1>.screen-runbar,#p1>.status,#p1>#result1{max-width:none;margin-left:0;margin-right:0}",
            page,
        )
        self.assertIn(
            "#p1>.screen-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:stretch}",
            page,
        )
        self.assertIn("#p1>.screen-grid>.card{max-width:none;min-width:0;min-height:184px}", page)
        self.assertIn("#p1>.screen-advanced .pgintro-b{display:flex;flex-wrap:wrap;", page)
        self.assertNotIn(
            "#p1>.screen-advanced .pgintro-b{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));column-gap:16px}",
            page,
        )
        self.assertIn(
            "#p1>#result1 .resfilter-primary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px 16px;align-items:center}",
            page,
        )
        self.assertIn("@media(min-width:641px){", page)
        self.assertIn("#p1 .res-wide table,#p3 .res-wide table{table-layout:fixed}", page)
        self.assertIn(
            "width:9.75rem;text-align:right;font-variant-numeric:tabular-nums",
            page,
        )
        self.assertIn("#p1 .res-wide .res-why,#p3 .res-wide .res-why{max-width:none}", page)
        self.assertIn(".res-wide table { width:100%; min-width:0;", page)
        self.assertNotIn(".res-wide table { width:max-content; min-width:100%; }", page)
        self.assertIn("min-height:44px", page)
        self.assertIn(".res-cafe", page)
        self.assertIn("t('col.why','為什麼入選')", page)
        self.assertNotIn("<th>RS60</th>", page)



if __name__ == "__main__":
    unittest.main()
