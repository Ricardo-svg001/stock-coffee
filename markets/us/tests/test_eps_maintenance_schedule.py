"""Exercise the scheduler decision, including already-covered stale forecasts."""
import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock
import sys

sys.path.append(str(Path(__file__).resolve().parents[3]))
import reported_eps

APP = Path(__file__).resolve().parents[1].joinpath('app.py').read_text()


def scheduler(caches, now, symbols=('AAPL','MSFT')):
    tree=ast.parse(APP)
    tree.body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_eps_forecast_maintenance_once']
    refresh=Mock(return_value={'attempted':1,'updated':1})
    ns=dict(_load_cache=lambda key,age:caches.get(key), _save_cache=lambda k,v:caches.__setitem__(k,v),
            _eps_forecast_symbols=lambda universe:[r['symbol'] for r in universe],
            EPS_FORECAST_MONTHLY_KEY='monthly', _utcnow=lambda:now, timedelta=timedelta, timezone=timezone,
            eps_forecast_coverage=lambda universe:dict(covered=[r['symbol'] for r in universe],missing=[],total=len(universe)),
            _refresh_eps_symbols=refresh,_eps_forecast_key=lambda code:code,
            EPS_FORECAST_HOURLY_BATCH=300,_reported_eps=reported_eps)
    exec(compile(tree,'scheduler','exec'),ns)
    result=ns['_eps_forecast_maintenance_once']([dict(symbol=s) for s in symbols],now)
    return result,refresh


def test_complete_coverage_still_refreshes_old_forecasts():
    now=datetime(2026,11,24)
    caches=dict(monthly={'month':'2026-11'},AAPL={'fetched_at':'2026-11-20T00:00:00Z'},MSFT={'fetched_at':'2026-11-24T00:00:00Z'})
    result,refresh=scheduler(caches,now)
    refresh.assert_called_once_with(['AAPL'])
    assert result['monthly'] is False


def test_monthly_review_catches_up_after_first_day_downtime():
    result,refresh=scheduler({'monthly':{'month':'2026-10'}},datetime(2026,11,24))
    refresh.assert_called_once_with(['AAPL','MSFT'])
    assert result['monthly'] is True


def test_failed_or_missing_targets_wait_one_hour_then_retry():
    caches={'monthly':{'month':'2026-11'}}
    now=datetime(2026,11,24)
    scheduler(caches,now)
    result,refresh=scheduler(caches,now+timedelta(minutes=30))
    refresh.assert_not_called()
    result,refresh=scheduler(caches,now+timedelta(hours=1))
    refresh.assert_called_once_with(['AAPL','MSFT'])


def test_fresh_complete_coverage_makes_no_requests():
    caches={'monthly':{'month':'2026-11'},'AAPL':{'fetched_at':'2026-11-24T00:00:00Z'},'MSFT':{'fetched_at':'2026-11-24T00:00:00Z'}}
    _,refresh=scheduler(caches,datetime(2026,11,24,1))
    refresh.assert_not_called()
