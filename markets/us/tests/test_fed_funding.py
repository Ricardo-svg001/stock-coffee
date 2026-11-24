"""Funding diagnostics: date/unit errors change the economic interpretation."""
import os
from unittest.mock import Mock, patch
os.environ.setdefault('ENABLE_PREFETCH', '0')
os.environ.setdefault('ENABLE_DAILY_UPDATE', '0')
os.environ.setdefault('ENABLE_EPS_FORECAST_MAINTENANCE', '0')
import app


def test_rates_pair_effective_dates_and_convert_percentage_points_to_bp():
    result = app._funding_snapshot({
        'SOFR': [('2026-11-18', 3.90), ('2026-11-19', 3.91)],
        'IORB': [('2026-11-19', 3.90), ('2026-11-20', 4.15)],
    })['spread']
    assert result['date'] == '2026-11-19'
    assert result['spread_bp'] == 1
    assert len(result['history']) == 1
    assert result['latest_iorb_date'] == '2026-11-20'
    assert not app._funding_snapshot({'SOFR': [('2026-11-18', 4)],
                                     'IORB': [('2026-11-19', 3.9)]})['spread']


def test_nyfed_revisions_override_same_date_fred_and_label_fallback():
    series = {'SOFR': [('2026-11-18', 3.90), ('2026-11-19', 3.91)],
              'IORB': [('2026-11-18', 3.90), ('2026-11-19', 3.90)]}
    result = app._funding_snapshot(series, [('2026-11-18', 3.95)])['spread']
    assert result['history'][0]['spread_bp'] == 5
    assert result['history'][0]['sofr_source'] == 'NY Fed API'
    assert result['sofr_source'] == 'FRED SOFR'


def test_zero_negative_spreads_valid_and_nonfinite_values_excluded():
    result = app._funding_snapshot({
        'SOFR': [('2026-11-16', 0), ('2026-11-17', 3.8), ('2026-11-18', float('nan'))],
        'IORB': [('2026-11-16', 0), ('2026-11-17', 3.9), ('2026-11-18', 3.9)],
    })['spread']
    assert [r['spread_bp'] for r in result['history']] == [0, -10]
    assert result['positive_observations'] == 0
    assert result['mean_20_bp'] == -5


def test_tga_week_average_matches_dates_and_reconciles_other_effects():
    result = app._funding_snapshot({
        'WTREGEN': [('2026-10-21', 800000), ('2026-11-11', 900000), ('2026-11-18', 950000)],
        'WRESBAL': [('2026-10-21', 3200000), ('2026-11-11', 3100000), ('2026-11-18', 3070000)],
        'WDTGAL': [('2026-11-18', 99999999)],
    })['tga_reserves']
    assert result['basis'] == 'week_average_ending_wednesday'
    assert result['unit'] == 'USD million'
    one, four = result['comparisons']
    assert one['weeks'] == 1
    assert one['tga_effect_million'] == -50000
    assert one['reserves_change_million'] == -30000
    assert one['other_effects_million'] == 20000
    assert four['weeks'] == 4
    assert four['tga_effect_million'] == -150000
    assert four['reserves_change_million'] == -130000


def test_tga_decline_adds_reserves_and_missing_week_not_bridged():
    result = app._funding_snapshot({
        'WTREGEN': [('2026-11-04', 950000), ('2026-11-11', 900000), ('2026-11-18', 800000)],
        'WRESBAL': [('2026-11-04', 3000000), ('2026-11-18', 3100000)],
    })['tga_reserves']
    assert result['comparisons'] == []
    assert not app._funding_snapshot({'WDTGAL': [('2026-11-18', 1)],
                                     'WRESBAL': [('2026-11-18', 2)]})['tga_reserves']
    result = app._funding_snapshot({'WTREGEN': [('2026-11-11', 900000), ('2026-11-18', 800000)],
                                   'WRESBAL': [('2026-11-11', 3000000), ('2026-11-18', 3100000)]})
    assert result['tga_reserves']['comparisons'][0]['tga_effect_million'] == 100000


def test_partial_failure_retains_previous_component_without_redating():
    old = app._funding_snapshot({'SOFR': [('2026-11-19', 4)], 'IORB': [('2026-11-19', 3.9)]})
    new = app._funding_snapshot({'WTREGEN': [('2026-11-18', 900000)],
                                 'WRESBAL': [('2026-11-18', 3000000)]}, previous=old)
    assert new['spread']['retained'] is True
    assert new['spread']['date'] == '2026-11-19'
    assert new['tga_reserves']['retained'] is False
    older = app._funding_snapshot({'SOFR': [('2026-11-18', 4)],
                                   'IORB': [('2026-11-18', 3.9)]}, previous=old)
    assert older['spread']['date'] == '2026-11-19'


def test_nyfed_json_uses_effective_date_and_rejects_bad_data():
    response = Mock()
    response.json.return_value = {'refRates': [
        {'type': 'SOFR', 'effectiveDate': '2026-11-19', 'percentRate': 3.91},
        {'type': 'EFFR', 'effectiveDate': '2026-11-20', 'percentRate': 3.9},
        {'type': 'SOFR', 'effectiveDate': 'invalid', 'percentRate': 3.9},
        {'type': 'SOFR', 'effectiveDate': '2026-11-20', 'percentRate': 'NaN'},
    ]}
    with patch.object(app.requests, 'get', return_value=response):
        assert app._nyfed_sofr_raw() == [('2026-11-19', 3.91)]


def test_cached_api_and_panel_never_fetch_and_disclose_missing_data():
    data = app._funding_snapshot({'SOFR': [('2026-11-19', 3.91)], 'IORB': [('2026-11-19', 3.9)]})
    with patch.object(app, '_load_cache', return_value={'funding': data, 'fetched_at': 'cached'}), \
         patch.object(app.requests, 'get', side_effect=AssertionError('must not fetch')):
        html = app._funding_panel_html(data)
        with app.app.test_request_context('/api/fed-funding'):
            assert app.api_fed_funding().json['spread']['spread_bp'] == 1
    assert '+1.00 bp' in html
    assert '尚無完整同期間比較資料' in html
    assert '3／5 bp' in html
    assert 'noopener noreferrer' in html
    with patch.object(app, '_load_cache', return_value={}):
        with app.app.test_request_context('/api/fed-funding'):
            assert app.api_fed_funding()[1] == 202


def test_old_cache_triggers_schema_refresh():
    cached = {'fetched_at': app._utcnow().strftime('%Y-%m-%d %H:%M UTC')}
    assert app._fed_policy_refresh_due(cached)
    cached['funding'] = {'schema': 1}
    assert app._fed_policy_refresh_due(cached)
    cached['leverage_watch'] = {'schema': 1}
    assert app._fed_policy_refresh_due(cached)
    cached['leverage_watch'] = {'schema': 2}
    assert not app._fed_policy_refresh_due(cached)


def test_background_refresh_saves_new_funding_data_with_daily_tga_kept_separate():
    from contextlib import ExitStack
    series = {key: [('2026-11-18', 1)] for key in (
        'DFEDTARL', 'DFEDTARU', 'WALCL', 'WSHOSHO', 'WDTGAL', 'RRPONTSYD',
        'GFDEGDQ188S', 'A191RL1Q225SBEA', 'GDP')}
    series.update({'IORB': [('2026-11-18', 3.9)], 'SOFR': [('2026-11-18', 3.90)],
                   'WTREGEN': [('2026-11-11', 900000), ('2026-11-18', 950000)],
                   'WRESBAL': [('2026-11-11', 3100000), ('2026-11-18', 3070000)]})
    with ExitStack() as stack:
        stack.enter_context(patch.object(app._leverage_module(), 'fetch_concentration', return_value={}))
        stack.enter_context(patch.object(app._leverage_module(), 'fetch_odte', return_value={}))
        stack.enter_context(patch.object(app._leverage_module(), 'fetch_insider', return_value={}))
        stack.enter_context(patch.object(app._leverage_module(), 'fetch_ndx_pe', return_value={}))
        stack.enter_context(patch.object(app, '_load_cache', return_value={}))
        save = stack.enter_context(patch.object(app, '_save_cache'))
        stack.enter_context(patch.object(app, '_record_update'))
        stack.enter_context(patch.object(app, '_fred_policy_series_raw', return_value=series))
        stack.enter_context(patch.object(app, '_nyfed_sofr_raw', return_value=[('2026-11-18', 3.92)]))
        stack.enter_context(patch.object(app, '_nyfed_effr_raw', return_value=[]))
        stack.enter_context(patch.object(app, '_fiscal_tga_raw', return_value=[('2026-11-19', 99999999)]))
        for name, value in [('_fiscal_auctions_raw', []), ('_fiscal_debt_burden_raw', {}),
                            ('_fomc_calendar_raw', {}), ('_refresh_finra_margin_cache', {})]:
            stack.enter_context(patch.object(app, name, return_value=value))
        stack.enter_context(patch.object(app.requests, 'get', side_effect=AssertionError('unmocked request')))
        result = app._fed_treasury_policy_data(force=True)
    assert result['funding']['spread']['spread_bp'] == 2
    assert result['funding']['tga_reserves']['tga_million'] == 950000
    assert result['funding']['tga_reserves']['comparisons'][0]['tga_effect_million'] == -50000
    assert result['treasury']['tga']['value'] == 99999999
    assert any(c.args[0] == app.FED_POLICY_CACHE_FILE for c in save.call_args_list)
