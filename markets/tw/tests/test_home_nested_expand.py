import os
import pathlib
import sys
import types
import unittest

TW_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(TW_ROOT) not in sys.path:
    sys.path.insert(0, str(TW_ROOT))

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


class HomeNestedExpandTest(unittest.TestCase):
    def test_margin_details_live_inside_market_details_wrapper(self):
        page = app.PAGE
        self.assertIn('id="marketDetails"', page)
        self.assertIn('id="baroBox"', page)
        self.assertIn('id="marketViewBtn"', page)
        self.assertLess(page.find('id="marketDetails"'), page.find('id="baroBox"'))
        self.assertLess(page.find('id="baroBox"'),
                        page.find("</details>", page.find('id="baroBox"')))
        wrap_at = page.find('id="marketDetails"')
        baro_at = page.find('id="baroBox"')
        wrap_close = page.find("</div>", baro_at)
        self.assertGreater(wrap_close, baro_at)
        self.assertGreater(baro_at, wrap_at)

    def test_collapsed_fold_does_not_display_none_the_margin_details(self):
        page = app.PAGE
        self.assertNotIn(
            "#home:not(.market-data-view) #baroBox{display:none!important}",
            page)
        self.assertIn(
            "#home:not(.market-data-view) #marketDetails{display:none!important}",
            page)
        self.assertIn("#marketDetails{display:contents}", page)
        self.assertIn(
            "#home.market-data-view #baroBox>summary{pointer-events:auto",
            page)
        self.assertIn(
            "#home.market-data-view #baroBox>summary>*{pointer-events:none}",
            page)
        self.assertIn(
            "#home.market-data-view #baroBox[open]>.pgintro-b{display:block}",
            page)

    def test_hidden_index_chart_does_not_stop_baro_fill(self):
        page = app.PAGE
        self.assertNotIn("function wireHomeNestedDetails(", page)
        self.assertNotIn("d.open=!d.open;", page)
        self.assertIn("if(!(r.width>=2))return", page)
        self.assertIn("try{drawHomeIndex();}catch(e){}", page)
        self.assertIn("function loadBaroDetails(", page)
        self.assertIn("baroBox.addEventListener('toggle', loadBaroDetails)", page)
        self.assertIn(
            "requestAnimationFrame(loadBaroDetails)", page)
        self.assertIn("runJob('/api/baro'", page)
        self.assertIn("function revealHomeMarketCharts(", page)
        self.assertIn("if(on) revealHomeMarketCharts();", page)
        self.assertIn("if (baro) nest.appendChild(baro);", page)
        self.assertIn("dash.appendChild(nest);", page)
        self.assertLess(
            page.find("if(btn)btn.onclick="),
            page.find("try{drawHomeIndex();}catch(e){}"))

    def test_round2_first_fold_still_hides_heavy_stats(self):
        page = app.PAGE
        self.assertIn("展開市場狀態", page)
        self.assertIn(
            "#home:not(.market-data-view) .market-returns-card,#home:not(.market-data-view) .market-breadth-card,#home:not(.market-data-view) .market-chart-card,#home:not(.market-data-view) #marketDetails{display:none!important}",
            page,
        )
        self.assertNotIn("#home:not(.market-data-view) .home-industry", page)
        self.assertIn('<details class="card home-industry" id="homeIndustryFold">', page)
        self.assertNotIn('id="homeIndustryFold" open', page)


if __name__ == "__main__":
    unittest.main()
