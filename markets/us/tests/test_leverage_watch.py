"""Financial date/unit checks and source-parser coverage for seven indicators."""
from datetime import date
from io import BytesIO
import os
from unittest.mock import patch
import pytest
from openpyxl import Workbook
os.environ.setdefault('ENABLE_PREFETCH', '0')
os.environ.setdefault('ENABLE_DAILY_UPDATE', '0')
os.environ.setdefault('ENABLE_EPS_FORECAST_MAINTENANCE', '0')
import app
m = app._leverage_module()


def test_margin_change_requires_adjacent_month_and_valid_balance():
    rows = {'history': [{'period': '2026-08', 'debit_million': 100},
                        {'period': '2026-09', 'debit_million': 110}], 'using_last_success': True}
    item = m.margin_indicator(rows)
    assert item['value'] == 10 and item['retained'] is True
    rows['history'][-1]['period'] = '2026-10'
    assert not m.margin_indicator(rows)


def test_buffett_matches_quarter_and_converts_million_to_billion():
    result = m.buffett_indicator({m.EQUITY_SERIES: [('2026-04-01', 60000000)],
                                 'GDP': [('2026-04-01', 30000), ('2026-07-01', 35000)]})
    assert result['value'] == 200 and result['date'] == '2026-Q2'
    assert not m.buffett_indicator({m.EQUITY_SERIES: [('2026-04-01', 60000000)],
                                   'GDP': [('2026-07-01', 30000)]})
    assert not m.buffett_indicator({m.EQUITY_SERIES: [('2026-04-01', float('nan'))],
                                   'GDP': [('2026-04-01', 0)]})


def test_m2_ndx_yoy_same_month_subtraction_and_partial_month_exclusion():
    series = {'M2SL': [('2025-09-01', 100), ('2026-09-01', 110), ('2026-10-01', 120)],
              'NASDAQ100': [('2025-09-30', 100), ('2026-09-30', 140), ('2026-10-02', 160)]}
    result = m.m2_ndx_indicator(series, today=date(2026, 11, 24))
    assert result['value'] == -30 and result['date'] == '2026-09'
    assert result['m2_yoy_pct'] == 10 and result['ndx_yoy_pct'] == 40
    assert not m.m2_ndx_indicator(series, today=date(2026, 9, 25))


def test_month_end_calendar_accounts_for_good_friday_and_missing_year_base():
    series = {'M2SL': [('2023-03-01', 100), ('2024-03-01', 110)],
              'NASDAQ100': [('2023-03-31', 100), ('2024-03-28', 120)]}
    result = m.m2_ndx_indicator(series, today=date(2024, 4, 5))
    assert result['value'] == -10 and result['ndx_date'] == '2024-03-28'
    del series['M2SL'][0]
    assert not m.m2_ndx_indicator(series, today=date(2024, 4, 5))


def _spy_workbook(count=500, fractional=False, with_date=True):
    wb = Workbook(); ws = wb.active
    ws.append(['Fund Name:', 'SPY'])
    if with_date:
        ws.append(['Holdings:', 'As of 20-Nov-2026'])
    ws.append(['Name', 'Ticker', 'Identifier', 'Weight'])
    for i in range(count):
        weight = 4 if i < 10 else 60 / 490
        ws.append(['Company ' + str(i), 'SYM' + str(i), str(i), weight / 100 if fractional else weight])
    stream = BytesIO(); wb.save(stream)
    return stream.getvalue()


def test_spy_top10_requires_full_coverage_percentage_weights_and_date():
    result = m.parse_spy_holdings(_spy_workbook())
    assert result['value'] == 40 and result['security_count'] == 500
    assert result['proxy'] is True and len(result['top_holdings']) == 10
    for content in [_spy_workbook(count=10), _spy_workbook(fractional=True), _spy_workbook(with_date=False)]:
        with pytest.raises(ValueError):
            m.parse_spy_holdings(content)


CBOE = '''<h1>Market Metrics That Matter: Derivatives October 2026 Volume Highlights</h1>
<li>S&amp;P 500 Index Options (SPX) had a record monthly ADV of 5.5 million contracts
traded and SPX zero-days-to-expiry (0DTE) options had a record ADV of 3.58 million contracts.</li>
<li>Mini S&amp;P 500 Index Options (XSP) had a record monthly ADV of 0.3 million contracts.</li>'''


def test_cboe_monthly_share_excludes_quarterly_and_wrong_denominators():
    result = m.parse_cboe_monthly(CBOE, '2026-10', 'https://www.cboe.com/')
    assert result['value'] == 65.09 and result['approximate'] is True
    for fragment, period in [(CBOE, '2026-09'), (CBOE.replace('monthly', 'quarterly'), '2026-10'),
                             (CBOE.replace('5.5 million', '2.0 million'), '2026-10'),
                             (CBOE.replace('S&amp;P 500 Index Options (SPX)', 'All index options'), '2026-10')]:
        with pytest.raises(ValueError):
            m.parse_cboe_monthly(fragment, period, 'https://www.cboe.com/')


def _insiders(buy='$2.00B', sell='$10.00B', incomplete=False):
    return '''<p>Last updated 2026-11-24 06:15 UTC</p><table><thead><tr><th>Month</th>
<th>Insider purchase value</th><th>Insider purchase filings</th><th>Companies</th><th>Cluster buys</th>
<th>Insider open-market sale value</th></tr></thead><tbody><tr><td><a href="/data/insider-buying/2026-11">November 2026</a>
''' + ('incomplete' if incomplete else 'to date') + '</td><td>' + buy + '</td><td>100</td><td>50</td><td>10</td><td>' + sell + '</td></tr></tbody></table>'


def test_insider_uses_dollar_values_not_counts_and_threshold_includes_five():
    result = m.parse_insider_amounts(_insiders())
    assert result['value'] == 5 and result['threshold']['exceeded'] is True
    assert result['buy_usd'] == 2e9 and result['sell_usd'] == 10e9
    assert result['month_to_date'] is True and result['approximate'] is True
    for text in [_insiders(incomplete=True), _insiders(buy='$0.00B'), _insiders().replace('Last updated', 'Unknown')]:
        with pytest.raises(ValueError):
            m.parse_insider_amounts(text)
    assert m.parse_insider_amounts(_insiders(sell='$9.00B'))['threshold']['exceeded'] is False


def _pe(value=30):
    return '''<section><h2>Fund Characteristics as of Nov 21 2026</h2><table><tr><th>Price/Earnings</th><td>99</td></tr></table></section>
<section><h2>Index Characteristics <span>as of Nov 20 2026</span></h2><table>
<tr><th>Price/Earnings Ratio FY1</th><td>18.96</td></tr><tr><th>Price/Cash Flow</th><td>19.55</td></tr>
<tr><th>Price/Earnings</th><td>''' + str(value) + '</td></tr></table></section>'


def test_ndx_pe_uses_dated_index_row_not_fund_fy1_and_strict_threshold():
    result = m.parse_ndx_pe(_pe())
    assert result['value'] == 30 and result['date'] == '2026-11-20'
    assert result['index_id'] == 'NDX' and result['threshold']['exceeded'] is False
    assert m.parse_ndx_pe(_pe(30.01))['threshold']['exceeded'] is True
    for text in [_pe(-1), _pe('NaN'), _pe().replace('Index Characteristics', 'Other')]:
        with pytest.raises(ValueError):
            m.parse_ndx_pe(text)


def test_failure_retains_each_component_with_original_period():
    previous = {'indicators': {'spx_odte': {'date': '2026-10', 'value': 65.09},
                               'buffett': {'date': '2026-Q2', 'value': 200}}}
    result = m.build_snapshot({}, previous=previous, concentration={'date': '2026-11-20', 'value': 40})
    assert result['indicators']['spx_odte']['retained'] is True
    assert result['indicators']['spx_odte']['date'] == '2026-10'
    assert result['recognized_count'] == 7 and result['skipped_count'] == 0
    older = m.build_snapshot({}, odte={'date': '2026-09', 'value': 60}, previous=previous)
    assert older['indicators']['spx_odte']['date'] == '2026-10'


def test_cached_render_and_api_show_seven_cards_proxies_and_thresholds():
    payload = m.build_snapshot({}, insider=m.parse_insider_amounts(_insiders()), ndx_pe=m.parse_ndx_pe(_pe()))
    with patch.object(app.requests, 'get', side_effect=AssertionError('page/API must not fetch')):
        html = m.render_panel(payload)
        with patch.object(app, '_load_cache', return_value={'leverage_watch': payload, 'fetched_at': 'cached'}):
            with app.app.test_request_context('/api/leverage-watch'):
                assert app.api_leverage_watch().json['recognized_count'] == 7
        with patch.object(app, '_load_cache', return_value={}):
            with app.app.test_request_context('/api/leverage-watch'):
                assert app.api_leverage_watch()[1] == 202
    assert html.count('data-leverage-key=') == 7
    assert 'SPY 代理' in html and 'Z.1 季資料口徑' in html
    assert '數據超標' in html and '數據未超標' in html
    assert '本月至今' in html and '門檻未確認' in html
    assert 'noopener noreferrer' in html and '資料待更新' in html
    assert '.leverage-grid{grid-template-columns:1fr}' in app.PAGE


def test_background_refresh_integrates_sources_without_image_numbers():
    from contextlib import ExitStack
    fred = {key: [('2026-11-18', 1)] for key in (
        'DFEDTARL', 'DFEDTARU', 'IORB', 'WALCL', 'WSHOSHO', 'WDTGAL', 'RRPONTSYD',
        'WRESBAL', 'WTREGEN', 'SOFR', 'GFDEGDQ188S', 'A191RL1Q225SBEA', 'M2SL', 'NASDAQ100')}
    fred.update({'GDP': [('2026-04-01', 30000)], m.EQUITY_SERIES: [('2026-04-01', 60000000)]})
    with ExitStack() as stack:
        stack.enter_context(patch.object(app, '_load_cache', return_value={}))
        stack.enter_context(patch.object(app, '_save_cache'))
        stack.enter_context(patch.object(app, '_record_update'))
        stack.enter_context(patch.object(app, '_fred_policy_series_raw', return_value=fred))
        for name, value in [('fetch_concentration', {'date': '2026-11-20', 'value': 40}),
                            ('fetch_odte', {'date': '2026-10', 'value': 65.09}),
                            ('fetch_insider', m.parse_insider_amounts(_insiders())), ('fetch_ndx_pe', m.parse_ndx_pe(_pe()))]:
            stack.enter_context(patch.object(m, name, return_value=value))
        for name, value in [('_nyfed_sofr_raw', []), ('_nyfed_effr_raw', []), ('_fiscal_tga_raw', []),
                            ('_fiscal_auctions_raw', []), ('_fiscal_debt_burden_raw', {}),
                            ('_fomc_calendar_raw', {}), ('_refresh_finra_margin_cache', {})]:
            stack.enter_context(patch.object(app, name, return_value=value))
        stack.enter_context(patch.object(app.requests, 'get', side_effect=AssertionError('unmocked upstream')))
        result = app._fed_treasury_policy_data(force=True)
    indicators = result['leverage_watch']['indicators']
    assert indicators['sp500_top10']['value'] == 40
    assert indicators['buffett']['value'] == 200
    assert indicators['spx_odte']['date'] == '2026-10'
    assert indicators['insider_sell_buy']['value'] == 5
    assert indicators['ndx_pe']['value'] == 30
    assert indicators['margin_mom']['date'] == '2026-08'
    assert indicators['margin_mom']['retained'] is True


def test_http_failure_uses_verified_snapshot_and_discloses_provenance():
    with patch.object(m.requests, 'get', side_effect=m.requests.HTTPError('publisher unavailable')):
        item = m.fetch_insider()
    assert item['snapshot_fallback'] is True and item['retained'] is True
    assert item['source_updated_at'] == '2026-11-24 06:15 UTC'
    assert item['date'] == '2026-11' and item['value'] == 10.5317
    assert item['threshold']['exceeded'] is True
    html = m.render_panel(m.build_snapshot({}, insider=item))
    assert '來源連線失敗，沿用已核對快照' in html
    assert '2026-11-24 06:15 UTC' in html


def test_live_insider_success_is_preferred_over_bundled_snapshot():
    from unittest.mock import Mock
    response = Mock()
    response.text = _insiders(sell='$8.00B')
    with patch.object(m.requests, 'get', return_value=response):
        item = m.fetch_insider()
    assert item['value'] == 4
    assert not item.get('snapshot_fallback')
    assert item['threshold']['exceeded'] is False


def test_snapshot_cannot_replace_newer_cached_observation_in_same_month():
    older = {'date': '2026-11', 'value': 10.5317, 'source_updated_at': '2026-11-24 06:15 UTC',
             'snapshot_fallback': True, 'retained': True}
    newer = {'date': '2026-11', 'value': 8, 'source_updated_at': '2026-11-25 06:15 UTC'}
    result = m.build_snapshot({}, insider=older, previous={'indicators': {'insider_sell_buy': newer}})
    assert result['indicators']['insider_sell_buy']['value'] == 8
    assert result['indicators']['insider_sell_buy']['source_updated_at'] == '2026-11-25 06:15 UTC'
    assert result['indicators']['insider_sell_buy']['retained'] is True
