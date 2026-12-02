from pathlib import Path
import subprocess
import json
import pytest
import half_kelly as k


def calculate(**overrides):
    args = dict(market='us', win_rate=55, average_win=10, average_loss=5, capital=10000)
    args.update(overrides)
    return k.calculate(**args)


def test_risk_fraction_and_stock_exposure_are_distinct_and_cash_capped():
    result = calculate()
    assert result['payoff_ratio'] == 2
    assert result['full_kelly_risk_pct'] == 32.5
    assert result['half_kelly_risk_pct'] == 16.25
    assert result['half_kelly_risk_budget'] == 1625
    assert result['theoretical_stock_pct'] == 325
    assert result['applied_stock_pct'] == 100
    assert result['position_budget'] == 10000
    assert result['estimated_loss_amount'] == 500
    assert result['capped'] is True
    assert result['shares'] is None


def test_user_stock_cap_whole_shares_and_remaining_cash():
    result = calculate(max_position_pct=40, price=103)
    assert result['position_budget'] == 4000
    assert result['shares'] == 38
    assert result['invested_amount'] == 3914
    assert result['unused_cash'] == 6086
    assert result['estimated_loss_amount'] == 195.7
    assert result['actual_stock_pct'] == 39.14
    assert result['actual_risk_pct'] == 1.957
    assert result['board_lots'] is None


@pytest.mark.parametrize('market', ['tw', 'us'])
def test_user_example_is_unlevered_in_both_markets(market):
    result = calculate(market=market, win_rate=50, average_win=10, average_loss=6, capital=27000, price=270)
    assert result['full_kelly_risk_pct'] == 20
    assert result['half_kelly_risk_pct'] == 10
    assert result['theoretical_stock_pct'] == pytest.approx(166.6666666667)
    assert result['position_budget'] == result['invested_amount'] == 27000
    assert result['shares'] == 100
    assert result['actual_stock_pct'] == 100
    assert result['actual_risk_pct'] == 6
    assert result['estimated_loss_amount'] == 1620
    assert result['unused_cash'] == 0


@pytest.mark.parametrize('cap', [0, 1, 40, 99.99, 100])
@pytest.mark.parametrize('price', [None, 103, 10001])
def test_actual_order_respects_cap_and_share_rounding(cap, price):
    result = calculate(max_position_pct=cap, price=price)
    assert 0 <= result['invested_amount'] <= result['position_budget'] <= 10000 * cap / 100
    assert 0 <= result['actual_stock_pct'] <= cap
    if price is not None:
        assert result['shares'] * price <= result['position_budget']


def test_binary_total_loss_case_matches_standard_half_kelly_stake():
    result = calculate(average_win=200, average_loss=100, price=30)
    assert result['half_kelly_risk_pct'] == result['theoretical_stock_pct'] == 16.25
    assert result['position_budget'] == 1625
    assert result['shares'] == 54 and result['invested_amount'] == 1620


def test_tw_board_lots_and_odd_shares_are_1000_share_units():
    result = calculate(market='tw', average_win=200, average_loss=100, capital=1000000, price=100)
    assert result['shares'] == 1625
    assert result['board_lots'] == 1 and result['odd_shares'] == 625
    assert result['currency'] == 'TWD'


@pytest.mark.parametrize('rate', [0, 40, 50])
def test_nonpositive_edge_means_zero_allocation_without_shorting(rate):
    result = calculate(win_rate=rate, average_win=10, average_loss=10, price=100)
    assert result['state'] == 'no_edge'
    assert result['half_kelly_risk_pct'] == 0
    assert result['position_budget'] == result['invested_amount'] == result['shares'] == 0
    assert result['unused_cash'] == 10000


def test_decimal_calculation_does_not_lose_a_cent_to_float_noise():
    result = calculate(win_rate=60, capital=100000)
    assert result['half_kelly_risk_pct'] == 20
    assert result['half_kelly_risk_budget'] == 20000


def test_insufficient_budget_for_one_share_is_explicit():
    result = calculate(average_win=200, average_loss=100, capital=10, price=100)
    assert result['state'] == 'below_one_share'
    assert result['shares'] == 0 and result['invested_amount'] == 0
    assert result['unused_cash'] == 10


@pytest.mark.parametrize('override', [{'win_rate': -1}, {'win_rate': 101}, {'win_rate': 'nan'},
    {'average_win': 0}, {'average_loss': 0}, {'average_loss': -1}, {'average_loss': 101},
    {'capital': 0}, {'capital': True}, {'capital': 'inf'}, {'price': -1}, {'max_position_pct': 101}, {'market': 'other'}])
def test_invalid_inputs_are_rejected(override):
    with pytest.raises(ValueError):
        calculate(**override)


def test_zero_stock_cap_and_optional_price():
    result = calculate(max_position_pct=0, price='')
    assert result['position_budget'] == 0 and result['shares'] is None
    assert result['unused_cash'] == 10000


def test_client_cancels_old_results_and_successfully_renders_position(tmp_path):
    js = tmp_path / 'kelly.js'; js.write_text(k.JS)
    data = tmp_path / 'data.json'; data.write_text(json.dumps(calculate(price=100)))
    harness = tmp_path / 'test.cjs'
    harness.write_text(r'''
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
(async()=>{
 const nodes={};for(const id of ['kellyForm','kellyResult','kellyStatus','kellySubmit','kelly-win_rate','kelly-average_win','kelly-average_loss','kelly-capital','kelly-price','kelly-max_position_pct'])nodes[id]={value:'',innerHTML:'',textContent:'',hidden:false,disabled:false,events:{},addEventListener(type,fn){this.events[type]=fn},reportValidity(){return true}};
 for(const [key,value] of Object.entries({win_rate:'55',average_win:'10',average_loss:'5',capital:'10000',price:'100',max_position_pct:'100'}))nodes['kelly-'+key].value=value;
 let resolve,signal,body;
 const context={document:{getElementById:id=>nodes[id]},APP_TOKEN:'token',LANG:'zh',AbortController,fetch(url,options){assert.equal(url,'/api/half-kelly');assert.equal(options.method,'POST');body=JSON.parse(options.body);signal=options.signal;return new Promise(r=>resolve=r)}};
 vm.runInNewContext(fs.readFileSync(process.argv[2],'utf8'),context);
 const first=nodes.kellyForm.events.submit({preventDefault(){}});
 nodes.kellyForm.events.input();assert.equal(signal.aborted,true);
 resolve({ok:true,json:async()=>({})});await first;assert.equal(nodes.kellyResult.hidden,true);
 const second=nodes.kellyForm.events.submit({preventDefault(){}});
 resolve({ok:true,json:async()=>JSON.parse(fs.readFileSync(process.argv[3],'utf8'))});await second;
 assert.equal(body.capital,'10000');assert.equal(nodes.kellyResult.hidden,false);
 assert.match(nodes.kellyResult.innerHTML,/16.25%/);assert.match(nodes.kellyResult.innerHTML,/10,000.00/);
 assert.match(nodes.kellyResult.innerHTML,/325.00%/);assert.equal(nodes.kellySubmit.disabled,false);
 const html=nodes.kellyResult.innerHTML;
 assert.match(html,/建議下單金額/);assert.match(html,/建議資金投入比例/);
 assert.match(html,/平均虧損不是最大可能虧損/);
 assert.match(html,/不考慮融資或槓桿/);
 assert.ok(html.indexOf('建議下單金額') < html.indexOf('進階計算資訊'));
 assert.ok(html.indexOf('進階計算資訊') < html.indexOf('全凱利理論風險比例'));
 assert.match(html,/<details class="kelly-method kelly-advanced">/);
})().catch(e=>{console.error(e);process.exitCode=1});
''')
    subprocess.run(['node', str(harness), str(js), str(data)], check=True, capture_output=True, text=True)
