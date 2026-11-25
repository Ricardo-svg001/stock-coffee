import os,sys,json,tempfile
from pathlib import Path
from unittest.mock import Mock,patch
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parents[3]))
os.environ.setdefault('ENABLE_PREFETCH','0');os.environ.setdefault('ENABLE_DAILY_UPDATE','0');os.environ.setdefault('ENABLE_HOME_INDEX','0');os.environ.setdefault('ENABLE_REPORTED_EPS','0');os.environ.setdefault('ENABLE_EPS_FORECAST_MAINTENANCE','0')
import app
from markets.us import home_index


class HomeIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=app.CACHE_DIR;app.CACHE_DIR=self.tmp.name
    def tearDown(self):app.CACHE_DIR=self.old;self.tmp.cleanup()
    def payload(self):
        return {'chart':{'result':[{'timestamp':[1795392000,1795478400,1795564800], 'indicators':{'quote':[{'open':[99,100,999],'close':[100,102,1000],'volume':[1000,1200,2000]}]}}]}}
    def test_actual_opens_volume_and_no_incomplete_future_session(self):
        result=home_index.parse(self.payload(),'2026-11-24')
        self.assertTrue(all(r[0]<='2026-11-24' for r in result['rows']))
        self.assertEqual(result['rows'][-1][1:],[102,1200,100])
        self.assertEqual(result['volume_unit'],'shares')
    def test_provider_error_preserves_cached_chart(self):
        before={'as_of':'2026-11-24','rows':[['2026-11-24',100,1200,99]]};home_index.save(app,before)
        with patch.object(app,'_expected_last_session',return_value='2026-11-25'),patch.object(app.requests,'get',side_effect=RuntimeError('outage')):
            with self.assertRaises(RuntimeError):home_index.refresh(app)
        self.assertEqual(home_index.read(app),before)
    def test_close_only_fallback_does_not_invent_open_or_volume(self):
        app._save_cache('nasdaq_index.json',{'2026-11-23':100,'2026-11-24':102})
        self.assertEqual(home_index.read(app)['rows'],[['2026-11-23',100,None,None],['2026-11-24',102,None,None]])
    def test_dashboard_is_cache_only_and_has_no_removed_selection_widget(self):
        home_index.save(app,dict(as_of='2026-11-24',rows=[['2026-11-23',100,1000,99],['2026-11-24',102,1200,100]],source='test provider'))
        with patch.object(app.requests,'get',side_effect=AssertionError('cache only')):html=app._home_market_dashboard_html()
        for expected in ['homeIndexChart','klineChart','2026-11-24','納斯達克指數','查看完整市場寬度圖表']:self.assertIn(expected,html)
        for removed in ['market-now-hero','market-returns-card','近期選股環境','20日中位報酬']:self.assertNotIn(removed,html)
    def test_layout_matches_reference_with_visible_index_industry_rs(self):
        self.assertIn('grid-template-areas:"chart industry" "chart rs"',app.PAGE)
        self.assertNotIn('#home:not(.market-data-view) .market-chart-card',app.PAGE)
        self.assertIn('.home-dashboard .market-chart-card{order:1}',app.PAGE)
        self.assertIn('.home-dashboard .home-industry{order:2}',app.PAGE)
        self.assertIn('.home-dashboard .home-action-panel{order:3}',app.PAGE)
        for option in ['median:true,avgVolume:true',"21,LANG==='en'?'1M'", "63,LANG==='en'?'3M'", "126,LANG==='en'?'6M'", "250,LANG==='en'?'1Y'"]:self.assertIn(option,app.PAGE)
    def test_recent_selection_calculation_removed_but_count_series_kept(self):
        import datetime
        universe=[dict(symbol=f'S{i}') for i in range(100)]
        start=datetime.date(2025,1,1)
        rows=[[(start+datetime.timedelta(days=n)).isoformat(),100+n] for n in range(250)]
        out=app.build_market_count_history(universe=universe,histories={u['symbol']:rows for u in universe})
        self.assertNotIn('recent_returns',out)
        self.assertEqual(set(out['series']),{'strict10','above100','above150'})
        for name in ['_return_mean','_return_stddev','_return_quartiles','_return_skew_kurt','_kurtosis_moment_html']:
            self.assertFalse(hasattr(app,name))
        self.assertNotIn('recentReturnHtml',app.PAGE)
