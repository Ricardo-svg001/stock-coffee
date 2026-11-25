"""All TWSE/TPEx ordinary-stock MA breadth, independent of top-300 returns."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import gzip
import json
import math
import os
import tempfile
import threading
import time

CACHE = 'market_breadth_all_v1.json'
UNIVERSE_CACHE = 'market_breadth_universe_v1.json'
STATE_CACHE = 'market_breadth_schedule_v1.json'
PERIODS = ((60, '季線'), (120, '半年線'), (240, '年線'))
ROOT = Path(__file__).resolve().parent


def load(module, key):
    try:
        return module._load_cache(key, None)
    except (ValueError, OSError):
        return None


def store(module, key, value):
    """Readers always see a complete snapshot, including during background writes."""
    path = Path(module.CACHE_DIR)
    path.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path, encoding='utf-8', delete=False) as f:
        try:
            json.dump(value, f, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            f.close()
            os.replace(f.name, path / key)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)


def read(module):
    return load(module, CACHE) or {}


def profiles(module, force=False):
    cached = module._load_cache(UNIVERSE_CACHE, 24)
    if cached and not force:
        return cached['stocks']
    stocks = {}
    for market, url, parser in (
            ('tse', 'https://openapi.twse.com.tw/v1/opendata/t187ap03_L', module._listed_company_profiles),
            ('otc', 'https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O', module._otc_company_profiles)):
        response = module.requests.get(url, headers=module.HEADERS, timeout=30)
        response.raise_for_status()
        rows = response.json()
        # Company profiles exclude funds/warrants/preferred-share listings.
        # Industry 91 is a depositary receipt, not an ordinary stock.
        rows = [r for r in rows if str(r.get('產業別') or r.get('SecuritiesIndustryCode') or '').strip() != '91']
        parsed = parser(rows)
        if not parsed:
            raise ValueError(market + ' ordinary-stock profiles unavailable')
        for code, meta in parsed.items():
            stocks[code] = dict(meta, market=market)
    store(module, UNIVERSE_CACHE, dict(stocks=stocks, fetched_at=module._tpe_now().isoformat()))
    return stocks


def quote_table(payload, market):
    """Read closes by named columns; missing JSON/schema is not a holiday."""
    if not isinstance(payload, dict):
        raise ValueError('invalid '+market+' quote payload')
    result = {}
    tables = payload.get('tables') or []
    if not tables and payload.get('fields'):
        tables = [payload]
    for table in tables:
        fields = [str(f).strip() for f in table.get('fields', [])]
        ic = next((i for i, f in enumerate(fields) if f in ('證券代號', '代號')), None)
        ip = next((i for i, f in enumerate(fields) if f in ('收盤價', '收盤')), None)
        if ic is None or ip is None:
            continue
        for row in table.get('data') or []:
            try:
                code = str(row[ic]).strip()
                value = float(str(row[ip]).replace(',', ''))
                if math.isfinite(value) and value > 0:
                    result[code] = value
            except (ValueError, TypeError, IndexError):
                continue
        # A named close table, even empty, is an answered session.
        return result
    message = str(payload.get('stat') or payload.get('message') or '')
    if any(word in message for word in ('沒有符合', '查無資料', '查無相關', '沒有資料')):
        return {}
    if market == 'otc' and payload.get('date') and payload.get('tables') == []:
        return {}
    raise ValueError('missing '+market+' close table')


def day(module, date):
    key = 'market_breadth_day_v1_'+date.replace('-', '')+'.json'
    cached = load(module, key)
    if cached is not None:
        return cached
    dt = datetime.strptime(date, '%Y-%m-%d')
    urls = {
        'tse': 'https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date='+dt.strftime('%Y%m%d')+'&type=ALLBUT0999&response=json',
        'otc': 'https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date='+dt.strftime('%Y/%m/%d')+'&type=EW&response=json',
    }
    result = {'date': date}
    for market, url in urls.items():
        source_key = 'market_breadth_'+market+'_v1_'+date.replace('-', '')+'.json'
        source = load(module, source_key)
        if source is not None:
            result[market] = source['closes']
            continue
        error = None
        for attempt in range(3):
            try:
                response = module.requests.get(url, headers=module.HEADERS, timeout=40)
                response.raise_for_status()
                payload = response.json()
                actual = str(payload.get('date') or '').replace('/', '').replace('-', '')
                if actual and len(actual) == 8 and actual != dt.strftime('%Y%m%d'):
                    raise ValueError(market+' returned a different session: '+actual)
                result[market] = quote_table(payload, market)
                store(module,source_key,dict(date=date,closes=result[market]))
                error = None
                break
            except Exception as exc:
                error = exc
                if attempt < 2:
                    time.sleep(1 + attempt)
        if error:
            raise error
    if bool(result['tse']) != bool(result['otc']):
        raise ValueError('one exchange has no closing data for '+date)
    result['closed'] = not bool(result['tse'])
    store(module, key, result)
    return result


def calculate(stocks, days, adjust):
    """Both exchanges share a date; each MA uses only complete session windows."""
    import pandas as pd
    days = sorted((d for d in days if not d.get('closed')), key=lambda d: d['date'])[-240:]
    if not days:
        raise ValueError('no joint TWSE/TPEx trading sessions')
    as_of = days[-1]['date']
    market_counts = {m: sum(v['market']==m for v in stocks.values()) for m in ('tse','otc')}
    for market in ('tse','otc'):
        valid = sum(code in days[-1].get(market,{}) for code,meta in stocks.items() if meta['market']==market)
        if not market_counts[market] or valid < market_counts[market] * .8:
            raise ValueError(market+' current session coverage is incomplete')
    index = pd.DatetimeIndex([d['date'] for d in days])
    out = {p: {'period':p, 'label':label, 'above':0, 'base':0} for p,label in PERIODS}
    for code, meta in stocks.items():
        raw = pd.Series([d.get(meta['market'],{}).get(code, float('nan')) for d in days],index=index,dtype=float)
        if not math.isfinite(raw.iloc[-1]) or raw.iloc[-1] <= 0:
            continue
        series = adjust(raw.dropna(), code).reindex(index)
        for period,_ in PERIODS:
            tail = series.tail(period)
            if len(tail) != period or tail.isna().any() or not all(math.isfinite(float(x)) and x>0 for x in tail):
                continue
            row = out[period]
            row['base'] += 1
            if float(tail.iloc[-1]) >= float(tail.mean()):
                row['above'] += 1
    rows = []
    for period,_ in PERIODS:
        row = out[period]
        row.update(pct=round(row['above']/row['base']*100,1) if row['base'] else None,
                   excluded=len(stocks)-row['base'])
        rows.append(row)
    if not rows[0]['base']:
        raise ValueError('no complete 60-session histories')
    return dict(version=1, scope='all_twse_tpex_ordinary_stocks', universe=len(stocks),
                market_counts=market_counts, rows=rows, as_of=as_of, date=as_of,
                history_sessions=len(days), price_basis='adjusted_close',
                denominator='complete market-session windows with current close',
                source='TWSE/TPEx company profiles and daily closing quotations')


def install_history_seed(module, target=None):
    path = ROOT/'market_breadth_history_seed.json.gz'
    if not path.exists():
        return
    with gzip.open(path,'rt',encoding='utf-8') as f:
        seed = json.load(f)
    cutoff = (datetime.strptime(target,'%Y-%m-%d')-timedelta(days=500)).date().isoformat() if target else ''
    for value in seed['days']:
        if value['date'] < cutoff:
            continue
        key = 'market_breadth_day_v1_'+value['date'].replace('-','')+'.json'
        if load(module,key) is None:
            store(module,key,value)


def compute(module):
    stocks = profiles(module)
    target = module._expected_last_session(15)
    install_history_seed(module,target)
    dt = datetime.strptime(target, '%Y-%m-%d')
    days = []
    for _ in range(500):
        if dt.weekday() < 5:
            value = day(module, dt.strftime('%Y-%m-%d'))
            if not value['closed']:
                days.append(value)
                if len(days) == 240:
                    break
        dt -= timedelta(days=1)
    if len(days) < 240:
        raise ValueError('could not build 240 joint trading sessions')
    result = calculate(stocks, days, module.adjust_close_series)
    result['updated_at'] = module._tpe_now().isoformat()
    old = read(module)
    if old.get('as_of','') > result['as_of']:
        raise ValueError('refusing to replace newer market breadth')
    store(module, CACHE, result)
    cutoff = (datetime.strptime(target,'%Y-%m-%d')-timedelta(days=500)).strftime('%Y%m%d')
    for path in Path(module.CACHE_DIR).glob('market_breadth_*_v1_????????.json'):
        if path.stem[-8:] < cutoff:
            path.unlink(missing_ok=True)
    return result


def register(module):
    """Separate PID-safe background worker; homepage/API remain cache-only."""
    from flask import jsonify
    seed_path = ROOT/'market_breadth_seed.json'
    try:
        seed = json.loads(seed_path.read_text())
        if read(module).get('as_of','') < seed['as_of']:
            store(module,CACHE,seed)
    except (OSError, ValueError, KeyError):
        pass
    state = {'enabled':False, 'thread_started':False, **(load(module,STATE_CACHE) or {})}
    state.update(enabled=False,thread_started=False)
    module.ALL_MARKET_BREADTH_STATE = state
    lock, pid = threading.Lock(), [None]
    def once():
        now = module._tpe_now()
        target = module._expected_last_session(15)
        state.update(heartbeat=now.isoformat(), expected=target)
        current = read(module)
        if current.get('as_of','') >= target:
            state.update(status='ready',as_of=current['as_of'],universe=current.get('universe'),error=None)
            return
        last = state.get('attempt_ts',0)
        if time.time()-last < 1800:
            return
        state.update(attempt_ts=time.time(), last_attempt=now.isoformat(), status='updating')
        try:
            result = module._compute_ma_breadth()
            state.update(status='ready',as_of=result['as_of'],universe=result['universe'],last_success=module._tpe_now().isoformat(),error=None)
        except Exception as exc:
            state.update(status='failed',error=str(exc)[:220])
        store(module,STATE_CACHE,{k:v for k,v in state.items() if k not in ('enabled','thread_started')})
    module._all_market_breadth_once = once
    def loop():
        state['enabled'] = True
        while True:
            try:
                once()
            except Exception as exc:
                state.update(status='failed',error=str(exc)[:220])
            time.sleep(300)
    def boot():
        if os.environ.get('ENABLE_TW_MARKET_BREADTH',os.environ.get('ENABLE_PREFETCH','1')) != '1':
            return
        with lock:
            if pid[0] == os.getpid():
                return
            pid[0] = os.getpid()
            threading.Thread(target=loop,name='tw-all-equity-breadth',daemon=True).start()
            state['thread_started'] = True
    module.app.before_request(boot)
    def api():
        response = jsonify(ok=True, data=read(module), schedule=dict(state))
        response.headers['Cache-Control']='no-store'
        return response
    module.app.add_url_rule('/api/ma-breadth','all_equity_ma_breadth',api)
