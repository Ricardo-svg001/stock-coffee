import importlib.util
import json
import os
from pathlib import Path
import sys
from datetime import date, timedelta
from unittest.mock import patch

import pytest
import prophet_exit as p

ROOT = Path(__file__).resolve().parents[1]


def history(prices):
    start = date(2026, 6, 1)
    return [((start + timedelta(days=i)).isoformat(), v) for i, v in enumerate(prices)]


def test_known_single_upside_window_and_sample_standard_error():
    result = p.calculate(history([100] * 59 + [120]), market='us')
    assert result['window_count'] == 40
    assert result['expected_max_upside_pct'] == pytest.approx(.5)
    assert result['take_profit'] == 120.3
    assert result['mean'] == pytest.approx(100 + 1 / 3)
    assert result['standard_error'] == pytest.approx(1 / 3)
    assert result['stop_loss'] == 99.78
    assert result['parameters']['horizon'] == 20


def test_entry_changes_target_not_price_distribution_lower_line():
    a = p.calculate(history([100] * 59 + [120]), market='us')
    b = p.calculate(history([100] * 59 + [120]), market='us', entry=100)
    assert b['take_profit'] == 100.25
    assert a['stop_loss'] == b['stop_loss']
    assert b['reference_basis'] == 'entry'
    assert b['state'] == 'at_target'


def test_z_only_changes_lower_line_in_expected_direction():
    rows = history([100 + i for i in range(120)])
    tight = p.calculate(rows, market='tw', lookback=120, z=1.28)
    wide = p.calculate(rows, market='tw', lookback=120, z=2.33)
    assert tight['stop_loss'] > wide['stop_loss']
    assert tight['take_profit'] == wide['take_profit']
    assert p.calculate(rows, market='tw', lookback=60)['start_date'] == rows[-60][0]


@pytest.mark.parametrize('market,raw,up,down', [
    ('tw', 9.999, 10, 9.99), ('tw', 10.001, 10.05, 10),
    ('tw', 49.99, 50, 49.95), ('tw', 99.99, 100, 99.9),
    ('tw', 499.99, 500, 499.5), ('tw', 999.99, 1000, 999),
    ('tw', 1234.56, 1235, 1230), ('us', 123.456, 123.46, 123.45),
    ('us', 1.1 + 2.2, 3.3, 3.3)])
def test_price_tick_boundaries_and_float_noise(market, raw, up, down):
    assert p.order_price(raw, market, True) == up
    assert p.order_price(raw, market, False) == down


@pytest.mark.parametrize('kwargs', [
    {'lookback': 19}, {'lookback': 253}, {'lookback': 60.5}, {'horizon': 0},
    {'horizon': 51}, {'horizon': 'abc'}, {'z': 'NaN'}, {'z': float('inf')},
    {'z': 0}, {'entry': -1}, {'entry': 'inf'}])
def test_invalid_parameters_are_rejected(kwargs):
    with pytest.raises(ValueError):
        p.calculate(history([100] * 60), market='us', **kwargs)


def test_bad_history_and_short_history_fail_without_inventing_prices():
    for rows in [history([100] * 59), history([100] * 59 + [0]),
                 history([100] * 59 + [float('nan')]), history([100] * 59 + [float('inf')]),
                 history([100] * 60) + [('2026-06-01', 500)]]:
        with pytest.raises(ValueError):
            p.calculate(rows, market='us')


def test_no_upside_overlapping_levels_and_nonpositive_stop_are_explicit():
    assert p.calculate(history([100] * 60), market='us')['state'] == 'no_upside'
    crossed = p.calculate(history([100 + i for i in range(60)]), market='us', entry=1)
    assert crossed['state'] == 'bearish'
    assert crossed['applicability'] == 'not_applicable'
    assert crossed['market_regime'] == 'bearish_by_exit_levels'
    extreme = p.calculate(history([.01] * 19 + [10000]), market='us', lookback=20, horizon=1, z=4)
    assert extreme['stop_loss'] is None and extreme['state'] == 'invalid_stop'


@pytest.fixture(scope='module', params=['tw', 'us'])
def market_module(request, tmp_path_factory):
    market = request.param
    for key in ('ENABLE_PREFETCH', 'ENABLE_DAILY_UPDATE', 'ENABLE_EPS_FORECAST_MAINTENANCE'):
        os.environ[key] = '0'
    cache = tmp_path_factory.mktemp('prophet_' + market)
    os.environ['CACHE_DIR'] = str(cache)
    os.environ['DATA_ROOT'] = str(tmp_path_factory.mktemp('prophet_data_' + market))
    name = 'prophet_test_' + market
    spec = importlib.util.spec_from_file_location(name, ROOT / 'markets' / market / 'app.py')
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    mod.CACHE_DIR = str(cache)
    if market == 'us':
        mod._BG_PID = os.getpid()
        mod._save_cache('universe.json', [{'symbol': 'AAPL', 'name': 'Apple Inc.'}])
        mod._save_cache('hist_AAPL.json', history([100 + i for i in range(120)]))
    else:
        mod._save_cache('top_stocks_v4.json', [['2330', '台積電', 1, '半導體', 'TSMC', 'tse']])
        rows = history([100 + i for i in range(120)])
        for day, value in rows:
            mod._save_cache('day_' + day.replace('-', '') + '.json', {'closes': {'2330': value}})
    return market, mod


def test_both_pages_and_cached_apis_work_without_network(market_module):
    market, mod = market_module
    client = mod.app.test_client()
    code = '2330' if market == 'tw' else 'AAPL'
    headers = {'X-App-Token': mod.make_app_token()}
    with patch.object(mod.requests, 'get', side_effect=AssertionError('must not fetch upstream')) as upstream:
        response = client.get('/short-term')
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'id="pprophet"' in html and '短線觀點：先知不等式' in html
        assert html.count('data-page="pprophet"') >= 1
        assert 'id="p8"' not in html
        assert mod.PAGE_PATHS['pprophet'] == 'short-term'
        listing = client.get('/api/prophet/stocks', headers=headers)
        assert listing.status_code == 200 and listing.json['stocks'][0]['code'] == code
        levels = client.get('/api/prophet/levels', query_string={'code': code, 'lookback': 60, 'horizon': 20, 'z': 1.645}, headers=headers)
        assert levels.status_code == 200, levels.get_data(as_text=True)
        assert levels.json['code'] == code and len(levels.json['history']) == 60
        assert levels.json['currency'] == ('TWD' if market == 'tw' else 'USD')
        assert levels.json['window_count'] == 40
        upstream.assert_not_called()


def test_endpoints_reject_tokens_bad_parameters_and_unknown_codes(market_module):
    market, mod = market_module
    client = mod.app.test_client()
    assert client.get('/api/prophet/stocks').status_code in (401, 403)
    headers = {'X-App-Token': mod.make_app_token()}
    for params in [{'code': '../../secret'}, {'code': '2330' if market == 'tw' else 'AAPL', 'z': 'nan'},
                   {'code': '2330' if market == 'tw' else 'AAPL', 'lookback': '61.5'}]:
        assert client.get('/api/prophet/levels', query_string=params, headers=headers).status_code == 422
    assert client.get('/api/prophet/levels', query_string={'code': '9999' if market == 'tw' else 'UNKNOWN'}, headers=headers).status_code == 404


def test_tw_history_reuses_adjustment_and_never_backfills(market_module):
    market, mod = market_module
    if market != 'tw':
        return
    with patch.object(mod, 'adjust_close_series', side_effect=lambda s, code: s * .5) as adjust, \
         patch.object(mod, '_price_history_backfill', side_effect=AssertionError('must not backfill')):
        rows = p.history_from_cache(mod, market, '2330')
    assert rows[-1][1] == 219 / 2
    adjust.assert_called_once()


def test_page_endpoints_and_links_are_market_prefixed(market_module):
    from prefix import _rewrite_body
    market, mod = market_module
    response = mod.app.test_client().get('/short-term')
    html = _rewrite_body(response.data, '/' + market, 'https://stock-coffee.com', '').decode()
    assert 'href="/%s/short-term"' % market in html
    assert "fetch('/%s/api/prophet/stocks'" % market in html
    assert "fetch('/%s/api/prophet/levels?'" % market in html
    assert 'href="/%s/%s/' % (market, market) not in html


def test_client_cancels_stale_calculation_after_parameter_change(tmp_path):
    import subprocess
    script = tmp_path / 'client.js'
    script.write_text(p.JS.replace('__DEFAULT_CODE__', 'AAPL'))
    payload = tmp_path / 'levels.json'
    payload.write_text(json.dumps(dict(p.calculate(history([100] * 59 + [120]), market='us'), code='AAPL', name='Apple', name_en='Apple')))
    bearish_payload = tmp_path / 'bearish.json'
    bearish_payload.write_text(json.dumps(dict(p.calculate(history([100+i for i in range(60)]), market='us', entry=1), code='AAPL', name='Apple', name_en='Apple')))
    harness = tmp_path / 'check.cjs'
    harness.write_text(r'''
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
(async()=>{
 const nodes={};for(const id of ['prophetForm','prophetCode','prophetLookback','prophetHorizon','prophetZ','prophetEntry','prophetResult','prophetStatus','prophetSubmit','prophetStocks']){
  nodes[id]={value:'',hidden:false,innerHTML:'',textContent:'',className:'',disabled:false,events:{},addEventListener(type,fn){this.events[type]=fn},reportValidity(){return true},querySelectorAll(){return []}};
 }
 Object.assign(nodes.prophetLookback,{value:'60'});nodes.prophetHorizon.value='20';nodes.prophetZ.value='1.645';
 let resolveLevels,requestSignal;
 const fetch=(url,options)=>url.includes('/stocks')?Promise.resolve({ok:true,json:async()=>({stocks:[{code:'AAPL',name:'Apple',name_en:'Apple'}]})}):new Promise(resolve=>{resolveLevels=resolve;requestSignal=options.signal});
 const context={document:{getElementById:id=>nodes[id]},fetch,APP_TOKEN:'token',LANG:'zh',URLSearchParams,AbortController,Date,console,location:{search:''}};
 vm.runInNewContext(fs.readFileSync(process.argv[2],'utf8'),context);
 await new Promise(setImmediate);
 assert.equal(nodes.prophetSubmit.disabled,true);
 nodes.prophetZ.value='2.33';nodes.prophetForm.events.input();
 assert.equal(requestSignal.aborted,true);
 resolveLevels({ok:true,json:async()=>({})});await new Promise(setImmediate);
 assert.equal(nodes.prophetResult.hidden,true);
 assert.equal(nodes.prophetResult.innerHTML,'');
 assert.equal(nodes.prophetSubmit.disabled,false);
 assert.match(nodes.prophetStatus.textContent,/參數已變更/);
 const next=nodes.prophetForm.events.submit({preventDefault(){}});
 resolveLevels({ok:true,json:async()=>JSON.parse(fs.readFileSync(process.argv[3],'utf8'))});await next;
 assert.equal(nodes.prophetResult.hidden,false);
 assert.match(nodes.prophetResult.innerHTML,/120.30/);
 assert.match(nodes.prophetResult.innerHTML,/99.78/);
 assert.match(nodes.prophetResult.innerHTML,/<svg/);
 assert.match(nodes.prophetStatus.textContent,/計算完成/);
 const third=nodes.prophetForm.events.submit({preventDefault(){}});
 resolveLevels({ok:true,json:async()=>JSON.parse(fs.readFileSync(process.argv[4],'utf8'))});await third;
 assert.match(nodes.prophetResult.innerHTML,/空頭市場，暫時不適用先知不等式/);
 assert.match(nodes.prophetResult.innerHTML,/prophet-bearish/);
})().catch(error=>{console.error(error);process.exitCode=1});
''')
    subprocess.run(['node', str(harness), str(script), str(payload), str(bearish_payload)], check=True, capture_output=True, text=True)


def test_bearish_rule_is_strict_and_does_not_invent_a_range_bound_classification():
    rows = history([100 + i for i in range(60)])
    bearish = p.calculate(rows, market='us', entry=1)
    assert bearish['take_profit'] < bearish['stop_loss']
    assert bearish['state'] == 'bearish' and bearish['applicability'] == 'not_applicable'
    falling = p.calculate(history([200 - i for i in range(60)]), market='us')
    assert falling['state'] == 'bearish'  # even when maximum positive upside is zero
    flat = p.calculate(history([100] * 60), market='us')
    assert flat['take_profit'] == flat['stop_loss']
    assert flat['state'] != 'bearish' and flat['market_regime'] == 'not_classified'
    assert flat['suitable_environment'] == 'range_bound'


def test_half_kelly_page_and_api_in_both_markets_are_private_input_calculations(market_module):
    from prefix import _rewrite_body
    market, mod = market_module
    client = mod.app.test_client()
    with patch.object(mod.requests, 'get', side_effect=AssertionError('must not fetch')) as upstream:
        response = client.get('/half-kelly')
        assert response.status_code == 200
        html = _rewrite_body(response.data, '/' + market, 'https://stock-coffee.com', '').decode()
        assert 'id="pkelly"' in html and 'id="pprophet"' not in html
        assert '半凱利公式' in html and '風險資金比例' in html
        assert 'href="/%s/half-kelly"' % market in html
        assert "fetch('/%s/api/half-kelly'" % market in html
        assert client.post('/api/half-kelly', json={}).status_code in (401, 403)
        headers = {'X-App-Token': mod.make_app_token()}
        body = dict(win_rate=55, average_win=10, average_loss=5, capital=10000, price=100)
        result = client.post('/api/half-kelly', json=body, headers=headers)
        assert result.status_code == 200
        assert result.json['half_kelly_risk_pct'] == 16.25
        assert result.json['shares'] == 100
        assert result.json['currency'] == ('TWD' if market == 'tw' else 'USD')
        for invalid in [{}, [], dict(body, average_loss=0), dict(body, capital='nan')]:
            assert client.post('/api/half-kelly', json=invalid, headers=headers).status_code == 422
        upstream.assert_not_called()


def test_prophet_page_states_range_bound_environment_and_bearish_condition(market_module):
    market, mod = market_module
    html = mod.app.test_client().get('/short-term').get_data(as_text=True)
    assert '適用環境：盤整市場' in html
    assert '空頭市場，暫時不適用先知不等式' in html
    assert '本頁依「停利價低於停損價」標記空頭狀態' in html


def test_reported_eps_status_and_stock_pages_use_cached_q3(market_module):
    import reported_eps
    market,mod=market_module
    code='2330' if market=='tw' else 'AAPL'
    reported_eps.save(mod,code,dict(source='verified test',fetched_at='2026-11-24T00:00:00Z',quarters=[dict(year=2026,quarter=3,eps=29.43 if market=='tw' else 2.1,currency='TWD' if market=='tw' else 'USD',period_end='2026-09-30')]))
    with patch.object(mod.requests,'get',side_effect=AssertionError('cache only')):
        client=mod.app.test_client()
        result=client.get('/api/reported-eps-status')
        assert result.status_code==200 and result.json['data']['covered']==1
        page=client.get('/eps-data-status')
        assert page.status_code==200 and code in page.text and '2026 Q3' in page.text
        if market=='us':
            stock=client.get('/stock?code=AAPL')
            assert stock.status_code==200
            assert '<small>2026 Q3</small><strong>2.1</strong><small>USD 2026-09-30</small>' in stock.text
