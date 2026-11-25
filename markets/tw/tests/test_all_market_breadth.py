import os
from pathlib import Path
import sys
import tempfile
from datetime import datetime
import unittest
from unittest.mock import Mock,patch
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parents[3]))
os.environ.setdefault('ENABLE_PREFETCH','0')
os.environ.setdefault('ENABLE_TW_MARKET_BREADTH','0')
import app
from markets.tw import market_breadth as mb


class AllMarketBreadthTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=app.CACHE_DIR;app.CACHE_DIR=self.tmp.name
    def tearDown(self):
        app.CACHE_DIR=self.old;self.tmp.cleanup()
    def fixture(self):
        stocks={'2330':{'market':'tse'},'6488':{'market':'otc'},'9991':{'market':'tse'}}
        dates=pd.bdate_range('2025-11-01',periods=240)
        days=[dict(date=d.strftime('%Y-%m-%d'),tse={'2330':100.+i,**({'9991':50.} if i>=120 else {}),'0050':1000.},otc={'6488':400.-i},closed=False) for i,d in enumerate(dates)]
        return stocks,days
    def test_full_universe_and_per_period_denominators(self):
        stocks,days=self.fixture();result=mb.calculate(stocks,days,lambda s,c:s);rows={r['period']:r for r in result['rows']}
        self.assertEqual(result['scope'],'all_twse_tpex_ordinary_stocks')
        self.assertEqual((rows[60]['base'],rows[60]['above']),(3,2))
        self.assertEqual((rows[240]['base'],rows[240]['above'],rows[240]['pct']),(2,1,50))
        self.assertNotIn('recent_returns',result);self.assertNotIn('newhigh',result)
    def test_suspensions_missing_sessions_not_forward_filled(self):
        stocks,days=self.fixture()
        for n in range(10):
            code=f'8{n:03d}';stocks[code]={'market':'tse'}
            for d in days:d['tse'][code]=80.
        days[-1]['tse'].pop('2330')
        self.assertEqual(mb.calculate(stocks,days,lambda s,c:s)['rows'][0]['base'],12)
        days[-3]['otc'].pop('6488')
        self.assertEqual(mb.calculate(stocks,days,lambda s,c:s)['rows'][0]['base'],11)
    def test_incomplete_latest_exchange_is_rejected(self):
        stocks,days=self.fixture();days[-1]['otc']={}
        with self.assertRaisesRegex(ValueError,'otc'):mb.calculate(stocks,days,lambda s,c:s)
    def test_official_adjustment_applied_without_mutating_raw(self):
        stocks,days=self.fixture()
        def adjust(s,c):
            if c=='2330':s=s.copy();s.iloc[:-1]*=5
            return s
        self.assertEqual(mb.calculate(stocks,days,adjust)['rows'][2]['above'],0)
        self.assertEqual(days[0]['tse']['2330'],100)
    def test_quote_parser_named_columns_and_error_not_holiday(self):
        payload={'tables':[{'fields':['名稱','收盤','代號'],'data':[['A','123.5','2330'],['ETF','10','0050'],['B','--','6488']]}]}
        self.assertEqual(mb.quote_table(payload,'otc'),{'2330':123.5,'0050':10})
        with self.assertRaises(ValueError):mb.quote_table({'error':'rate limited'},'tse')
        self.assertEqual(mb.quote_table({'stat':'很抱歉，沒有符合條件的資料!'},'tse'),{})
    def test_profiles_exclude_receipts_preferreds_and_funds(self):
        listed=[{'公司代號':'2330','已發行普通股數或TDR原股發行股數':'100','產業別':'24'},{'公司代號':'9105','已發行普通股數或TDR原股發行股數':'100','產業別':'91'},{'公司代號':'2330A','已發行普通股數或TDR原股發行股數':'100'}]
        otc=[{'SecuritiesCompanyCode':'6488','IssueShares':'100'},{'SecuritiesCompanyCode':'00411A','IssueShares':'100'}]
        with patch.object(app.requests,'get',side_effect=[Mock(json=lambda:listed),Mock(json=lambda:otc)]):stocks=mb.profiles(app)
        self.assertEqual(set(stocks),{'2330','6488'});self.assertEqual(stocks['6488']['market'],'otc')
    def test_legacy_returns_migrate_but_legacy_breadth_never_used(self):
        app._save_cache('breadth_ma_v3.json',dict(rows=[dict(period=60,pct=99)],recent_returns={'rows':[{'days':20}]},newhigh={'above':9}))
        self.assertEqual(app.get_ma_breadth(),{});self.assertNotIn('rows',app.get_market_stats())
        self.assertEqual(app.get_market_stats()['newhigh']['above'],9)
        with patch.object(app.requests,'get',side_effect=AssertionError('cache only')):resp=app.app.test_client().get('/api/ma-breadth')
        self.assertEqual(resp.status_code,200);self.assertEqual(resp.json['data'],{})
    def test_independent_dashboard_counts_dates_and_return_statistics(self):
        app._save_cache(app.TOP300_STATS_CACHE,dict(date='2026-11-23',recent_returns={'as_of':'2026-11-23','rows':[dict(days=20,base=300,winners=200,win_pct=66.7,median_return=2.3,mean_return=3.4,q1_return=-1,q3_return=5,std_return=4,iqr_return=6,skew_return=.5,kurt_return=2)]}))
        app._save_cache(mb.CACHE,dict(universe=1900,as_of='2026-11-24',rows=[dict(period=60,label='季線',base=1800,above=900,pct=50)]))
        html=app._home_market_dashboard_html()
        for label in ['900 / 1800','1900','2026-11-24','2026-11-23','平均報酬','中位報酬','報酬四分位區間','報酬標準差','偏態','峰度']:self.assertIn(label,html)
    def test_stage_removed_and_quotes_remain_aligned_and_daily(self):
        for name in ['market_regime_cached','_market_stage_from_index','MARKET_LIFECYCLE','REGIME_TAGS','_regime_summary_html','_phase_banner_html']:self.assertFalse(hasattr(app,name),name)
        with patch.object(app,'_tpe_now',return_value=datetime(2026,11,24)):
            zh,en=app.home_quotes('zh'),app.home_quotes('en')
            self.assertEqual([q['no'] for q in zh],[q['no'] for q in en]);self.assertEqual(zh,app.home_quotes('zh'))
        self.assertEqual(len(zh),2)
    def test_failure_retains_good_snapshot_and_throttles_retry(self):
        before=dict(scope='all_twse_tpex_ordinary_stocks',as_of='2026-11-23',rows=[]);mb.store(app,mb.CACHE,before)
        with patch.object(app,'_expected_last_session',return_value='2026-11-24'),patch.object(app,'_compute_ma_breadth',side_effect=RuntimeError('outage')) as compute:
            app.ALL_MARKET_BREADTH_STATE.clear();app._all_market_breadth_once();app._all_market_breadth_once()
        self.assertEqual(compute.call_count,1);self.assertEqual(mb.read(app),before);self.assertEqual(app.ALL_MARKET_BREADTH_STATE['status'],'failed')
    def test_top300_statistics_exactly_match_previous_release_fixture(self):
        import json
        stocks=[(f'{i+1000}',f'name{i}',1,'sector','name','tse') for i in range(300)]
        dates=pd.bdate_range(end='2026-11-24',periods=241)
        hist={row[0]:pd.Series([100+(i-140)*j/1000 for j in range(241)],index=dates) for i,row in enumerate(stocks)}
        expected=json.loads(Path(__file__).with_name('top300_stats_expected.json').read_text())
        with patch.object(app,'get_top_stocks',return_value=stocks),patch.object(app,'get_price_history',return_value=hist),patch.object(app,'_stitch_latest_otc_closes',side_effect=lambda h,codes=None:h),patch.object(app,'_compute_industry_analysis') as industry:
            result=app._compute_top300_market_stats()
        self.assertEqual(result['recent_returns'],expected['recent_returns'])
        self.assertEqual(result['newhigh'],expected['newhigh'])
        self.assertNotIn('rows',result)
        self.assertEqual(app._load_cache(app.TOP300_STATS_CACHE,None),result)
        industry.assert_called_once_with(stocks=stocks,hist=hist)
    def test_wrong_session_and_provider_failure_are_not_cached_as_holidays(self):
        response=Mock(json=lambda:{'date':'20261123','stat':'沒有資料'})
        with patch.object(app.requests,'get',return_value=response),patch.object(mb.time,'sleep'):
            with self.assertRaisesRegex(ValueError,'different session'):mb.day(app,'2026-11-24')
        self.assertIsNone(mb.load(app,'market_breadth_day_v1_20261124.json'))
    def test_failed_top300_price_fetch_keeps_previous_statistics(self):
        before={'recent_returns':{'rows':[{'days':20,'median_return':2}]}}
        app._save_cache(app.TOP300_STATS_CACHE,before)
        with patch.object(app,'get_top_stocks',return_value=[('2330','TSMC')]),patch.object(app,'get_price_history',return_value={}),patch.object(app,'_stitch_latest_otc_closes',return_value={}):
            with self.assertRaises(RuntimeError):app._compute_top300_market_stats()
        self.assertEqual(app.get_market_stats(),before)
