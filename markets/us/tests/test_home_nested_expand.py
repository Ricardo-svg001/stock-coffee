import os
import pathlib
import sys
import types
import unittest

US_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(US_ROOT) not in sys.path:
    sys.path.insert(0, str(US_ROOT))

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class HomeNestedExpandTest(unittest.TestCase):
    def test_fed_detail_fold_lives_inside_market_details_wrapper(self):
        page = app.PAGE
        src = pathlib.Path(app.__file__).read_text(encoding="utf-8")
        self.assertIn('id="marketDetails"', page)
        self.assertIn('id="marketViewBtn"', page)
        self.assertIn("__FED_POLICY_PANEL__", page)
        self.assertLess(page.find('id="marketDetails"'),
                        page.find("__FED_POLICY_PANEL__"))
        self.assertIn('class="fed-policy-fold policy-detail-fold"', src)
        self.assertIn("政策與財政詳細數據<small>點擊展開</small>", src)
        self.assertIn("Fed 總資產", src)
        self.assertIn("財政部現金 TGA", src)
        self.assertIn("隔夜逆回購", src)

    def test_collapsed_fold_does_not_display_none_the_fed_panel_details(self):
        page = app.PAGE
        self.assertNotIn(
            "#home:not(.market-data-view) .fed-policy-panel{display:none!important}",
            page)
        self.assertIn(
            "#home:not(.market-data-view) #marketDetails{display:none!important}",
            page)
        self.assertIn("#marketDetails{display:contents}", page)
        self.assertIn(
            "#home.market-data-view .fed-policy-fold>summary{pointer-events:auto",
            page)
        self.assertIn(
            "#home.market-data-view .fed-policy-fold>summary>*{pointer-events:none}",
            page)
        self.assertIn(
            "#home.market-data-view .fed-policy-fold[open]>:not(summary){display:block}",
            page)

    def test_hidden_index_chart_does_not_stop_outer_expand(self):
        page = app.PAGE
        self.assertNotIn("function wireHomeNestedDetails(", page)
        self.assertNotIn("d.open=!d.open;", page)
        self.assertIn("if(!(r.width>=2))return", page)
        self.assertIn("try{drawHomeIndex();}catch(e){}", page)
        self.assertIn("function revealHomeMarketCharts(", page)
        self.assertIn("if(on) revealHomeMarketCharts();", page)
        self.assertIn(
            "if(btn)btn.onclick=()=>apply(!home.classList.contains(\"market-data-view\"))",
            page)
        self.assertLess(
            page.find("if(btn)btn.onclick="),
            page.find("try{drawHomeIndex();}catch(e){}"))
        self.assertIn(
            "document.querySelectorAll('.liquidity-fold').forEach(fold=>fold.addEventListener('toggle'",
            page)
        self.assertIn(
            "document.querySelectorAll('.policy-detail-fold').forEach(fold=>fold.addEventListener('toggle'",
            page)
        self.assertIn("if(panel) nest.appendChild(panel);", page)

    def test_round2_first_fold_still_hides_heavy_stats(self):
        page = app.PAGE
        self.assertIn("展開市場狀態", page)
        self.assertIn("#home:not(.market-data-view) .market-chart-card", page)
        self.assertNotIn("#home:not(.market-data-view) .home-industry", page)
        self.assertIn('<details class="card home-industry" id="homeIndustryFold">', page)
        self.assertNotIn('id="homeIndustryFold" open', page)


if __name__ == "__main__":
    unittest.main()
