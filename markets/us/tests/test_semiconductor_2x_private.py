import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP_PATH = ROOT / "markets/us/app.py"
MEMBER_PATH = ROOT / "member_system.py"
APP = APP_PATH.read_text()
MEMBER = MEMBER_PATH.read_text()


def test_modified_python_files_still_parse():
    ast.parse(APP)
    ast.parse(MEMBER)


def test_private_sox_strategy_uses_owner_rule():
    assert 'SEMICONDUCTOR_2X_BAND_PCT = 3.0' in APP
    assert '_fred_series_raw("NASDAQSOX", years=3)' in APP
    assert '_fred_series_raw("USREC", years=2)' in APP
    assert '_fred_series_raw("SAHMREALTIME", years=2)' in APP
    assert 'near_100ma = abs(gap_pct) <= float(band_pct)' in APP
    assert 'recession_block = nber_recession or sahm_triggered' in APP
    assert '"symbol": "USD"' in APP
    assert '"tracked_index": "Dow Jones U.S. Semiconductors Index"' in APP


def test_private_link_is_hidden_until_allowlist_access_succeeds():
    assert 'id="privateSox2xEntry" style="display:none' in APP
    assert "fetch('/api/account/private-research-access'" in APP
    assert "if(access.ok&&body.allowed===true)entry.style.display='block'" in APP
    assert 'href="/private/semiconductor-2x"' in APP


def test_private_strategy_api_is_server_side_allowlist_protected():
    assert '@app.get("/api/account/semiconductor-2x-signal")' in MEMBER
    assert '@_auth_required' in MEMBER
    block = MEMBER.split('@app.get("/api/account/semiconductor-2x-signal")', 1)[1]
    block = block.split('@app.get("/api/account/eps-forecast/<symbol>")', 1)[0]
    assert '_private_research_configured()' in block
    assert '_private_research_allowed(request.firebase_claims)' in block
    assert 'market_module.get_semiconductor_2x_signal()' in block


def test_private_strategy_page_never_embeds_signal_payload():
    assert '@app.route("/private/semiconductor-2x")' in APP
    assert 'meta name="robots" content="noindex,nofollow"' in APP
    assert "fetch('/api/account/semiconductor-2x-signal'" in APP
    assert "Authorization:'Bearer '+token" in APP
    assert 'Cache-Control' in APP

import copy
import csv
import json
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests


def data_namespace():
    """Isolate the data path without starting the market app's other workers."""
    functions = {
        '_semiconductor_2x_snapshot', '_semiconductor_2x_usable',
        '_load_semiconductor_2x_seed', '_refresh_semiconductor_2x_signal',
        '_kick_semiconductor_2x_refresh', 'get_semiconductor_2x_signal',
        '_fred_series_raw', '_semiconductor_2x_etf_history',
        '_semiconductor_2x_monthly', '_semiconductor_2x_monthly_fallback',
    }
    constants = {
        'SEMICONDUCTOR_2X_SIGNAL_CACHE', 'SEMICONDUCTOR_2X_BAND_PCT',
        'SEMICONDUCTOR_2X_SEED_FILE', 'SEMICONDUCTOR_2X_VEHICLE',
        '_SEMICONDUCTOR_2X_REFRESH_LOCK', '_SEMICONDUCTOR_2X_REFRESH_STATE',
    }
    tree = ast.parse(APP)
    nodes = [n for n in tree.body if
             isinstance(n, ast.FunctionDef) and n.name in functions or
             isinstance(n, ast.Assign) and any(
                 isinstance(t, ast.Name) and t.id in constants for t in n.targets)]
    ns = dict(os=os, BASE_DIR=str(APP_PATH.parent), json=json, math=math,
              threading=threading, time=time, ThreadPoolExecutor=ThreadPoolExecutor,
              datetime=datetime, timedelta=timedelta, csv=csv,
              _utcnow=lambda: datetime(2026, 9, 26, tzinfo=timezone.utc),
              FRED_CSV='https://fred.stlouisfed.org/graph/fredgraph.csv',
              HEADERS={}, _market_holidays=lambda market, years: set(),
              requests=SimpleNamespace(get=Mock()),
              app=SimpleNamespace(logger=Mock()),
              _load_cache=Mock(return_value=None), _save_cache=Mock())
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<sox>', 'exec'), ns)
    ns['threading'] = SimpleNamespace(Thread=Mock())
    return ns


def test_first_request_returns_official_seed_without_waiting_for_fred():
    ns = data_namespace()
    ns['requests'].get.side_effect = requests.ReadTimeout('unavailable')
    data = ns['get_semiconductor_2x_signal']()
    assert ns['_semiconductor_2x_usable'](data)
    assert data['data_source'] == 'seed'
    assert data['stale'] is True
    assert data['refreshing'] is True
    ns['requests'].get.assert_not_called()
    ns['threading'].Thread.assert_called_once()
    assert data['sources']['sox'] == 'FRED / NASDAQSOX'


def test_fresh_cache_does_not_start_refresh():
    ns = data_namespace()
    data = ns['_load_semiconductor_2x_seed']()
    ns['_load_cache'].return_value = data
    assert ns['get_semiconductor_2x_signal']() is data
    ns['threading'].Thread.assert_not_called()


def test_newer_successful_cache_wins_over_bundled_seed():
    ns = data_namespace()
    data = copy.deepcopy(ns['_load_semiconductor_2x_seed']())
    data['as_of'] = '2026-09-28'
    data['data_source'] = 'live'
    ns['_load_cache'].side_effect = [None, data]
    view = ns['get_semiconductor_2x_signal']()
    assert view['as_of'] == '2026-09-28'
    assert view['data_source'] == 'live'
    assert view['stale'] is True
    assert 'stale' not in data


def test_refresh_timeout_preserves_cache_and_throttles_retries():
    ns = data_namespace()
    ns['_fred_series_raw'] = Mock(side_effect=requests.ReadTimeout())
    ns['_SEMICONDUCTOR_2X_REFRESH_LOCK'].acquire()
    ns['_refresh_semiconductor_2x_signal']()
    ns['_save_cache'].assert_not_called()
    assert not ns['_SEMICONDUCTOR_2X_REFRESH_LOCK'].locked()
    assert ns['_SEMICONDUCTOR_2X_REFRESH_STATE']['retry_after'] > time.monotonic()
    ns['_kick_semiconductor_2x_refresh']()
    ns['threading'].Thread.assert_not_called()
    assert not ns['_SEMICONDUCTOR_2X_REFRESH_LOCK'].locked()


def test_concurrent_requests_only_schedule_one_refresh():
    ns = data_namespace()
    for _ in range(5):
        ns['get_semiconductor_2x_signal']()
    ns['threading'].Thread.assert_called_once()


def test_refresh_saves_only_complete_official_snapshot():
    ns = data_namespace()
    ns['_fred_series_raw'] = Mock(side_effect=lambda series, years: {
        'NASDAQSOX': [('2026-09-25', 100.0)] * 100,
        'USREC': [('2026-08-01', 0.0)],
        'SAHMREALTIME': [('2026-08-01', 0.3)],
    }[series])
    ns['_SEMICONDUCTOR_2X_REFRESH_LOCK'].acquire()
    ns['_refresh_semiconductor_2x_signal']()
    key, data = ns['_save_cache'].call_args.args
    assert key == 'semiconductor_2x_signal_v2.json'
    assert data['data_source'] == 'live'
    assert data['strategy']['status'] == 'buy_window'
    assert not ns['_SEMICONDUCTOR_2X_REFRESH_LOCK'].locked()


@pytest.mark.parametrize('usrec,sahm', [([], [('2026-08-01', 0.3)]),
                                      ([('2026-08-01', 0)], [])])
def test_missing_recession_data_cannot_produce_buy_signal(usrec, sahm):
    ns = data_namespace()
    with pytest.raises(ValueError, match='景氣衰退濾網資料不完整'):
        ns['_semiconductor_2x_snapshot']([('2026-09-25', 100)] * 100, usrec, sahm)


def test_cacheable_fred_url_preserves_date_filter_and_missing_value_handling():
    ns = data_namespace()
    ns['requests'].get.return_value = SimpleNamespace(
        raise_for_status=lambda: None,
        text='observation_date,NASDAQSOX\n2020-01-01,20\n2026-09-23,.\n2026-09-24,NA\n2026-09-25,123.45\n',
    )
    assert ns['_fred_series_raw']('NASDAQSOX', years=2) == [('2026-09-25', 123.45)]
    call = ns['requests'].get.call_args.kwargs
    assert call['params'] == {'id': 'NASDAQSOX'}
    assert 'headers' not in call
    assert call['timeout'] == (5, 15)


def test_missing_seed_and_cache_gives_retry_message_without_network_wait(tmp_path):
    ns = data_namespace()
    ns['SEMICONDUCTOR_2X_SEED_FILE'] = str(tmp_path / 'missing.json')
    with pytest.raises(RuntimeError, match='背景更新'):
        ns['get_semiconductor_2x_signal']()
    ns['requests'].get.assert_not_called()


def test_incomplete_seed_is_rejected(tmp_path):
    ns = data_namespace()
    path = tmp_path / 'incomplete.json'
    path.write_text('{"as_of":"2026-09-25","sox":{}}')
    ns['SEMICONDUCTOR_2X_SEED_FILE'] = str(path)
    assert ns['_load_semiconductor_2x_seed']() is None


def test_monthly_uses_actual_etf_returns_and_excludes_unfinished_month():
    ns = data_namespace()
    dates = ['2025-12-31', '2026-01-30', '2026-02-27', '2026-03-25']
    sox = list(zip(dates, [100, 110, 99, 108.9]))
    usd = list(zip(dates, [100, 125, 100, 110]))
    data = ns['_semiconductor_2x_monthly'](sox, usd, months=2)
    assert data['months'] == 2
    assert len(data['rows']) == 3
    january, february, march = data['rows']
    assert january['idx'] == 10 and january['etf'] == 25 and january['ratio'] == 2.5
    assert february['idx'] == -10 and february['etf'] == -20 and february['ratio'] == 2
    assert march['partial'] is True
    assert data['cum_idx'] == -1 and data['cum_etf'] == 0
    assert data['years'][0]['n'] == 2
    assert data['years'][0]['idx'] == -1


@pytest.mark.parametrize('close', [100.0, 100.1, 100.2, 99.8])
def test_monthly_multiple_is_hidden_when_index_return_is_near_zero(close):
    ns = data_namespace()
    dates = ['2025-12-31', '2026-01-30']
    data = ns['_semiconductor_2x_monthly'](list(zip(dates, [100, close])),
                                          list(zip(dates, [100, 120])), months=1)
    assert data['rows'][0]['ratio'] is None
    assert data['cum_ratio'] is None


def test_missing_calendar_month_is_not_reported_as_a_monthly_return():
    ns = data_namespace()
    dates = ['2025-12-31', '2026-01-30', '2026-03-31']
    with pytest.raises(ValueError, match='complete monthly returns'):
        ns['_semiconductor_2x_monthly'](list(zip(dates, [100, 110, 121])),
                                       list(zip(dates, [100, 120, 144])), months=2)


def test_monthly_prices_use_same_trading_date_for_both_series():
    ns = data_namespace()
    sox = [('2025-12-31', 100), ('2026-01-30', 110), ('2026-02-27', 120),
           ('2026-03-30', 130), ('2026-03-31', 999)]
    usd = [('2025-12-31', 100), ('2026-01-30', 120), ('2026-02-27', 140),
           ('2026-03-30', 160)]
    data = ns['_semiconductor_2x_monthly'](sox, usd, months=2)
    assert data['data_date'] == '2026-03-30'
    assert data['rows'][-1]['to_date'] == '2026-03-30'
    assert data['rows'][-1]['partial'] is True
    assert data['rows'][-1]['idx'] == 8.33


def test_missing_month_end_does_not_become_complete_baseline():
    ns = data_namespace()
    dates = ['2025-12-31', '2026-01-29', '2026-02-27']
    with pytest.raises(ValueError, match='complete monthly returns'):
        ns['_semiconductor_2x_monthly'](list(zip(dates, [100, 110, 120])),
                                       list(zip(dates, [100, 120, 140])), months=1)


def test_bundled_monthly_snapshot_covers_24_complete_months_and_real_usd():
    ns = data_namespace()
    monthly = ns['_load_semiconductor_2x_seed']()['monthly']
    full = [r for r in monthly['rows'] if not r['partial']]
    assert len(full) == monthly['months'] == 24
    assert full[0]['m'] == '2024-09' and full[-1]['m'] == '2026-08'
    assert monthly['rows'][-1]['partial'] is True
    assert monthly['etf_symbol'] == 'USD' and monthly['idx_symbol'] == 'SOX'
    assert monthly['sources']['etf'] == 'Nasdaq / USD'
    assert any(r['ratio'] != 2 for r in full if r['ratio'] is not None)


def test_monthly_failure_keeps_successful_snapshot_and_strategy_available():
    ns = data_namespace()
    ns['_semiconductor_2x_etf_history'] = Mock(side_effect=requests.ReadTimeout())
    ns['_fred_series_raw'] = Mock(side_effect=lambda series, years: {
        'NASDAQSOX': [('2026-09-25', 100.0)] * 100,
        'USREC': [('2026-08-01', 0.0)], 'SAHMREALTIME': [('2026-08-01', 0.3)],
    }[series])
    ns['_SEMICONDUCTOR_2X_REFRESH_LOCK'].acquire()
    ns['_refresh_semiconductor_2x_signal']()
    data = ns['_save_cache'].call_args.args[1]
    assert data['strategy']['status'] == 'buy_window'
    assert data['monthly']['months'] == 24
    assert data['monthly']['stale'] is True


def test_usd_history_uses_etf_quotes_without_multiplying_sox_prices():
    ns = data_namespace()
    raw = [{'date': '09/25/2026', 'close': '$95.52'}] * 500
    ns['requests'].get.return_value = SimpleNamespace(
        raise_for_status=lambda: None,
        json=lambda: {'data': {'tradesTable': {'rows': raw}}})
    result = ns['_semiconductor_2x_etf_history']()
    assert result['rows'][0] == ('2026-09-25', 95.52)
    assert result['source'] == 'Nasdaq / USD'
    assert ns['requests'].get.call_args.kwargs['params']['assetclass'] == 'etf'
