from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import pytest
import reported_eps as r

NOW = datetime(2026, 11, 24, tzinfo=timezone.utc)


def fake(market='us', codes=None):
    codes = codes or ['AAPL','MSFT']
    caches = {'universe.json': [dict(symbol=c) for c in codes], 'top_stocks_v4.json':[(c,c,1,'sector',c) for c in codes]}
    mod = SimpleNamespace(_load_cache=lambda name, age: caches.get(name),
                          _save_cache=lambda name, data: caches.__setitem__(name, data),
                          get_top_stocks=lambda n: [(c,c,1,'sector',c) for c in codes],
                          _stock_parts=lambda row: row)
    return mod, caches


def payload(q=3, eps=2, date=NOW):
    return dict(quarters=[dict(year=2026,quarter=q,eps=eps,period_end=f'2026-{q*3:02d}-30')],fetched_at=date.isoformat(),source='test')


def test_finmind_actual_single_quarters_not_cumulative_and_zero_negative_kept():
    points=r.parse_finmind(dict(status=200,data=[dict(type='EPS',date='2026-06-30',value=27.25),dict(type='EPS',date='2026-09-30',value=29.43),dict(type='EPS',date='2025-09-30',value=0),dict(type='EPS',date='2025-12-31',value=-1),dict(type='Revenue',date='2026-09-30',value=999),dict(type='EPS',date='2026-12-31',value=999)]), NOW)
    assert [row['eps'] for row in points]==[0,-1,27.25,29.43]
    with pytest.raises(ValueError):r.parse_finmind(dict(status=402,data=[]))


@pytest.mark.parametrize('date,expected', [('2026-11-24',(2026,3)),('2026-11-14',(2026,2)),('2027-01-02',(2026,3)),('2027-04-01',(2026,4)),('2027-08-16',(2027,2))])
def test_reporting_target_rolls_forward(date,expected):
    assert r.expected_quarter(datetime.fromisoformat(date).replace(tzinfo=timezone.utc))==expected


def test_partial_success_and_failure_preserve_previous_quarters_and_expose_missing():
    mod,caches=fake()
    r.save(mod,'AAPL',payload(q=2))
    with patch.object(r,'fetch',side_effect=[payload(),RuntimeError('provider offline')]):
        result=r.maintenance_once(mod,'us',NOW+timedelta(days=2))
    assert result['updated']==1 and result['missing']==['MSFT']
    assert result['errors']['MSFT']=='provider offline'
    assert [p['quarter'] for p in r.read(mod,'AAPL')['quarters']]==[2,3]
    assert r.read(mod,'MSFT')=={}


def test_fresh_cache_skipped_failures_retry_after_hour_without_starvation():
    mod,caches=fake(codes=['AAPL','FAIL'])
    r.save(mod,'AAPL',payload())
    with patch.object(r,'fetch',side_effect=RuntimeError('limit')) as fetch:
        first=r.maintenance_once(mod,'us',NOW)
        second=r.maintenance_once(mod,'us',NOW+timedelta(minutes=30))
        third=r.maintenance_once(mod,'us',NOW+timedelta(hours=1))
    assert (first['attempted'],second['attempted'],third['attempted'])==(1,0,1)
    assert fetch.call_count==2


def test_tw_batch_rotates_past_unavailable_stocks():
    codes=[str(c) for c in range(35)]
    mod,caches=fake('tw',codes)
    with patch.object(r,'fetch',side_effect=RuntimeError('limit')) as fetch:
        r.maintenance_once(mod,'tw',NOW)
        fetch.reset_mock()
        r.maintenance_once(mod,'tw',NOW+timedelta(hours=1))
        assert [c.args[2] for c in fetch.call_args_list][:5]==codes[30:]


def test_us_provider_failure_does_not_turn_stale_data_fresh():
    mod,_=fake()
    mod.get_fundamentals=Mock(return_value={'eps_points':[['2026-06-30',2]],'eps_quarters':[{'year':2026,'quarter':2,'eps':2}]})
    with pytest.raises(ValueError,match='retained previous'):
        r.fetch(mod,'us','AAPL')


def test_both_stock_pages_use_quarter_cache_and_scheduler_registered():
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]
    for market in ('tw','us'):
        text=(root/'markets'/market/'app.py').read_text()
        assert '_reported_eps.register(' in text
        assert '今年與去年季度 EPS' in text
        assert 'reported_eps_schedule' in text
        assert '每小時檢查缺漏與過期資料' in text


def test_sec_excludes_ytd_and_future_and_uses_latest_amended_quarter():
    items=[dict(start='2026-07-01',end='2026-09-30',val=4.92,filed='2026-10-28',form='10-Q'),
           dict(start='2026-01-01',end='2026-09-30',val=15,filed='2026-10-28',form='10-Q'),
           dict(start='2026-07-01',end='2026-09-30',val=4.93,filed='2026-11-01',form='10-Q/A'),
           dict(start='2026-10-01',end='2026-12-31',val=99,filed='2027-01-25',form='10-Q')]
    points=r.parse_sec({'facts':{'us-gaap':{'EarningsPerShareDiluted':{'units':{'USD/shares':items}}}}},NOW)
    assert len(points)==1 and points[0]['eps']==4.93
    assert points[0]['period_end']=='2026-09-30'
    assert points[0]['basis']=='US-GAAP diluted USD/share'


def test_yahoo_keeps_actual_currency_and_rejects_non_quarterly_data():
    kind='quarterlyDilutedEPS'
    points=r.parse_yahoo({'timeseries':{'result':[{kind:[
        dict(asOfDate='2026-09-30',periodType='3M',currencyCode='TWD',reportedValue={'raw':147.15}),
        dict(asOfDate='2026-06-30',periodType='6M',currencyCode='USD',reportedValue={'raw':100})]}]}},kind,NOW)
    assert len(points)==1 and points[0]['currency']=='TWD' and points[0]['eps']==147.15


def test_missing_quarter_retries_even_when_fetch_date_is_fresh():
    mod,caches=fake(codes=['AAPL'])
    r.save(mod,'AAPL',payload(q=2))
    with patch.object(r,'fetch',return_value=payload()) as fetch:
        result=r.maintenance_once(mod,'us',NOW)
    fetch.assert_called_once()
    assert result['missing']==[]


def test_status_page_escapes_source_and_links_to_actual_stock_not_forecast():
    mod,caches=fake(codes=['AAPL'])
    data=payload()
    data['source']='<script>bad()</script>'
    r.save(mod,'AAPL',data)
    html=r.status_html(r.coverage(mod,'us',NOW),'us')
    assert '<script>bad()' not in html and '&lt;script&gt;' in html
    assert '/stock?code=AAPL' in html and '2026 Q3' in html


def test_taiwan_forecast_rechecks_existing_stale_data_and_preserves_fresh_data():
    import ast
    from pathlib import Path
    from zoneinfo import ZoneInfo
    source=Path(__file__).resolve().parents[1].joinpath('markets/tw/app.py').read_text()
    tree=ast.parse(source)
    tree.body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_tw_eps_forecast_maintenance_once']
    stocks=[('2330','TSMC',1,'semi','TSMC'),('2317','Hon Hai',1,'semi','Hon Hai')]
    caches={'monthly':{'month':'2026-11'}}
    data={'2330':{'estimates':[1],'fetched_at':'2026-11-20T12:00:00+08:00'},'2317':{'estimates':[2],'fetched_at':'2026-11-24T12:00:00+08:00'}}
    refresh=Mock(return_value={'estimates':[3]})
    coverage=dict(total=2,covered=2,missing=0,rows=[{'code':c,'has_data':True} for c in data])
    ns=dict(get_top_stocks=lambda n:stocks,_tpe_now=lambda:datetime(2026,11,24,13),ZoneInfo=ZoneInfo,
            _load_cache=lambda k,age:caches.get(k), _save_cache=lambda k,v:caches.__setitem__(k,v),
            TW_EPS_FORECAST_MONTHLY_KEY='monthly', _fetch_tw_eps_forecast_feed=lambda *a:{},_stock_parts=lambda s:s,
            TW_EPS_FORECAST_SOURCE_DIAG={},get_tw_eps_forecast=lambda c:data[c],tw_eps_forecast_coverage=lambda stocks:coverage,
            _reported_eps=r,_tw_eps_forecast_negative_key=lambda c:'neg-'+c,TW_EPS_FORECAST_NEG_HOURS=24,
            TW_EPS_FORECAST_BATCH=30,refresh_tw_eps_forecast=refresh,time=Mock())
    exec(compile(tree,'tw_scheduler','exec'),ns)
    result=ns['_tw_eps_forecast_maintenance_once']()
    refresh.assert_called_once_with('2330','TSMC',force=True)
    assert result['attempted']==1
    assert caches['tw_eps_forecast_attempts_v2.json']['2330'].endswith('+08:00')
    refresh.reset_mock()
    ns['_tw_eps_forecast_maintenance_once']()
    refresh.assert_not_called()
