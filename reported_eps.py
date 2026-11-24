"""Scheduled reported EPS ingestion; pages only read verified quarterly caches."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import math
import os
import threading
import time

PREFIX = 'reported_eps_v1_'


def utcnow():
    return datetime.now(timezone.utc)


def age_hours(value, now=None):
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        current = now or utcnow()
        current = current.replace(tzinfo=current.tzinfo or timezone.utc)
        return (current - dt.replace(tzinfo=dt.tzinfo or timezone.utc)).total_seconds() / 3600
    except (ValueError, TypeError):
        return float('inf')


def expected_quarter(now=None):
    """Latest calendar quarter past the general reporting window, rolling yearly."""
    now = now or utcnow()
    for year in (now.year, now.year - 1):
        for q, month, day in ((4, 3, 31), (3, 11, 15), (2, 8, 15), (1, 5, 16)):
            deadline = datetime(year + (q == 4), month, day, tzinfo=timezone.utc)
            if now >= deadline:
                return year, q


def finite(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError):
        return None


def parse_finmind(payload, now=None):
    if payload.get('status') not in (None, 200):
        raise ValueError('FinMind returned an error')
    rows = {}
    today = (now or utcnow()).date().isoformat()
    for row in payload.get('data') or []:
        date = str(row.get('date') or '')
        eps = finite(row.get('value'))
        if row.get('type') != 'EPS' or eps is None or date > today:
            continue
        try:
            dt = datetime.strptime(date, '%Y-%m-%d')
        except ValueError:
            continue
        q = (dt.month - 1) // 3 + 1
        rows[(dt.year, q)] = dict(year=dt.year, quarter=q, eps=eps, period_end=date)
    return [rows[key] for key in sorted(rows)]


SEC_HEADERS = {'User-Agent': 'StockCoffee/1.0 (https://stock-coffee.com)', 'Accept-Encoding': 'gzip, deflate'}
SEC_LOCK = threading.Lock()


def parse_sec(payload, now=None):
    """US-GAAP diluted EPS, explicit three-month durations only; never YTD/estimates."""
    now = now or utcnow()
    facts = payload.get('facts', {}).get('us-gaap', {}).get('EarningsPerShareDiluted', {})
    points = {}
    for item in facts.get('units', {}).get('USD/shares', []):
        try:
            start = datetime.fromisoformat(item['start'])
            end = datetime.fromisoformat(item['end'])
        except (KeyError, ValueError):
            continue
        value = finite(item.get('val'))
        if (not 60 <= (end-start).days <= 120 or end.year < now.year-1
                or end.date() > now.date() or item.get('filed', '') > now.date().isoformat()
                or item.get('form') not in ('10-Q', '10-Q/A', '10-K', '10-K/A', '20-F', '20-F/A') or value is None):
            continue
        key = (end.year, (end.month-1)//3+1)
        if key in points and points[key].get('filed_at', '') > item.get('filed', ''):
            continue
        points[key] = dict(year=key[0], quarter=key[1], eps=value, period_end=item['end'],
                           filed_at=item.get('filed'), basis='US-GAAP diluted USD/share',
                           source='SEC companyfacts', accession=item.get('accn'))
    return [points[k] for k in sorted(points)]


def sec_quarters(module, code):
    key = 'sec_eps_tickers_v1.json'
    with SEC_LOCK:
        tickers = module._load_cache(key, 24)
        if tickers is None:
            try:
                response = module.requests.get('https://www.sec.gov/files/company_tickers.json', headers=SEC_HEADERS, timeout=20)
                response.raise_for_status()
                tickers = {v['ticker'].upper(): v['cik_str'] for v in response.json().values()}
                module._save_cache(key, tickers)
            except Exception:
                path = Path(__file__).resolve().parent / 'markets/us/sec_eps_tickers_seed.json'
                tickers = module._load_cache(key, None) or json.loads(path.read_text())
    cik = tickers.get(code) or tickers.get(code.replace('.', '-'))
    if not cik:
        return []
    response = module.requests.get(f'https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json', headers=SEC_HEADERS, timeout=25)
    response.raise_for_status()
    return parse_sec(response.json())



def parse_yahoo(payload, kind, now=None):
    now = now or utcnow()
    points = {}
    series = payload.get('timeseries', {})
    if series.get('error'):
        raise ValueError('Yahoo EPS provider returned an error')
    for group in series.get('result') or []:
        for item in group.get(kind) or []:
            date = str(item.get('asOfDate') or '')
            value = finite((item.get('reportedValue') or {}).get('raw'))
            try:
                end = datetime.strptime(date, '%Y-%m-%d')
            except ValueError:
                continue
            if item.get('periodType') != '3M' or value is None or end.date() > now.date():
                continue
            currency = item.get('currencyCode')
            if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha() or not currency.isupper():
                continue
            key = (end.year, (end.month-1)//3+1)
            points[key] = dict(year=key[0], quarter=key[1], eps=value, period_end=date,
                               currency=currency, source='Yahoo Finance reported EPS',
                               basis='basic EPS' if kind=='quarterlyBasicEPS' else 'diluted EPS')
    return [points[k] for k in sorted(points)]


def yahoo_quarters(module, market, code):
    now = utcnow()
    symbol = code if market == 'us' else code + ('.TWO' if module._stock_market(code)=='otc' else '.TW')
    kind = 'quarterlyBasicEPS' if market=='tw' else 'quarterlyDilutedEPS'
    response = module.requests.get('https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/'+symbol,
                                  params=dict(type=kind, period1=int(datetime(now.year-1,1,1,tzinfo=timezone.utc).timestamp()), period2=int(now.timestamp())),
                                  headers={'User-Agent':'Mozilla/5.0'}, timeout=20)
    response.raise_for_status()
    return parse_yahoo(response.json(), kind, now)


def universe(module, market):
    if market == 'tw':
        stocks = module._load_cache('top_stocks_v4.json', None) or []
        return [module._stock_parts(s)[0] for s in stocks][:300] or getattr(module, '_REPORTED_EPS_UNIVERSE', [])
    return [str(s['symbol']).upper() for s in (module._load_cache('universe.json', None) or [])[:300] if s.get('symbol')] or getattr(module, '_REPORTED_EPS_UNIVERSE', [])


def read(module, code):
    return module._load_cache(PREFIX + code + '.json', None) or {}


def fetch(module, market, code):
    if market == 'tw':
        now = utcnow()
        params = dict(dataset='TaiwanStockFinancialStatements', data_id=code,
                      start_date=f'{now.year - 1}-01-01', end_date=now.date().isoformat())
        if module.FINMIND_TOKEN:
            params['token'] = module.FINMIND_TOKEN
        try:
            response = module.requests.get('https://api.finmindtrade.com/api/v4/data', params=params, timeout=25)
            response.raise_for_status()
            rows = parse_finmind(response.json(), now)
        except Exception:
            rows = []
        source = 'FinMind / MOPS basic quarterly EPS'
    else:
        fund = module.get_fundamentals(code, max_age_hours=0)
        fresh = age_hours(fund.get('fetched_at')) <= 0.1
        dates = {(int(d[:4]), (int(d[5:7]) - 1) // 3 + 1): d for d, v in fund.get('eps_points', [])} if fresh else {}
        rows = [dict(r, period_end=dates.get((r['year'], r['quarter'])), source='Nasdaq revenue table EPS')
                for r in fund.get('eps_quarters', []) if fresh and finite(r.get('eps')) is not None]
        source = 'Nasdaq revenue table EPS'
        target = expected_quarter()
        if not any((r['year'], r['quarter']) == target for r in rows):
            try:
                sec = sec_quarters(module, code)
                if sec:
                    points = {(r['year'], r['quarter']): r for r in rows}
                    points.update({(r['year'], r['quarter']): r for r in sec})
                    rows = [points[k] for k in sorted(points)]
                    source = 'Nasdaq / SEC US-GAAP diluted EPS'
            except Exception:
                pass
    target = expected_quarter()
    if not any((r['year'], r['quarter']) == target for r in rows):
        try:
            extra = yahoo_quarters(module, market, code)
            points = {(r['year'], r['quarter']): r for r in extra}
            points.update({(r['year'], r['quarter']): r for r in rows})
            rows = [points[k] for k in sorted(points)]
            if extra:
                source += ' / Yahoo Finance (currency per quarter)'
        except Exception:
            pass
    for row in rows:
        row.setdefault('currency', 'TWD' if market == 'tw' else 'USD')
    if not rows:
        raise ValueError('No reported quarterly EPS returned; retained previous data')
    return dict(quarters=rows, source=source, fetched_at=utcnow().isoformat())


def save(module, code, payload):
    """Never erase already reported quarters on a partial provider response."""
    old = read(module, code)
    quarters = {(r['year'], r['quarter']): r for r in old.get('quarters', [])}
    quarters.update({(r['year'], r['quarter']): r for r in payload['quarters']})
    module._save_cache(PREFIX + code + '.json', dict(payload, quarters=[quarters[k] for k in sorted(quarters)]))


def coverage(module, market, now=None):
    now = now or utcnow()
    y, q = expected_quarter(now)
    rows = []
    for code in universe(module, market):
        data = read(module, code)
        points = data.get('quarters', [])
        has_target = any(r.get('year') == y and r.get('quarter') == q and finite(r.get('eps')) is not None for r in points)
        latest = max((str(r.get('period_end') or f"{r['year']}-{r['quarter'] * 3:02d}") for r in points), default=None)
        target = next((r for r in points if r.get('year') == y and r.get('quarter') == q), {})
        rows.append(dict(code=code, has_target=has_target, target_eps=target.get('eps'), currency=target.get('currency'), latest_period_end=latest,
                         fetched_at=data.get('fetched_at'), source=data.get('source')))
    missing = [r['code'] for r in rows if not r['has_target']]
    return dict(target=f'{y} Q{q}', quarter_basis='calendar quarter by financial period end',
                total=len(rows), covered=len(rows)-len(missing), missing=missing, rows=rows)


def maintenance_once(module, market, now=None):
    now = now or utcnow()
    codes = universe(module, market)
    attempts = module._load_cache('reported_eps_attempts_v1.json', None) or {}
    # Oldest attempts first: unavailable symbols cannot starve later names.
    target = expected_quarter(now)
    def is_due(code):
        data = read(module, code)
        complete = any((p['year'], p['quarter']) == target for p in data.get('quarters', []))
        return (not complete or age_hours(data.get('fetched_at'), now) >= 24) and age_hours(attempts.get(code), now) >= 1
    due = [c for c in codes if is_due(c)]
    due.sort(key=lambda c: attempts.get(c, ''))
    selected = due[:(30 if market == 'tw' else 300)]
    errors, updated = {}, 0
    def work(code):
        try:
            return code, fetch(module, market, code), None
        except Exception as exc:
            return code, None, str(exc)[:160]
    with ThreadPoolExecutor(max_workers=2 if market == 'tw' else 4) as pool:
        for code, payload, error in pool.map(work, selected):
            attempts[code] = now.isoformat()
            if error:
                errors[code] = error
            else:
                save(module, code, payload)
                updated += 1
    module._save_cache('reported_eps_attempts_v1.json', attempts)
    summary = coverage(module, market, now)
    result = dict(last_run=now.isoformat(), interval_hours=1, refresh_hours=24,
                  attempted=len(selected), updated=updated, errors=errors,
                  target=summary['target'], total=summary['total'], covered=summary['covered'], missing=summary['missing'])
    module._save_cache('reported_eps_schedule_v1.json', result)
    return result


def seed(module, market):
    path = Path(__file__).resolve().parent / 'markets' / market / 'reported_eps_seed.json'
    try:
        snapshot = json.loads(path.read_text())
        rows = snapshot['rows']
        module._REPORTED_EPS_UNIVERSE = snapshot.get('universe', list(rows))
    except (OSError, ValueError, KeyError):
        return
    for code, payload in rows.items():
        old = read(module, code)
        if age_hours(payload.get('fetched_at')) < age_hours(old.get('fetched_at')):
            save(module, code, payload)



def status_html(data, market):
    from html import escape
    e = lambda value: escape(str(value if value is not None else '—'))
    title = '台股' if market == 'tw' else '美股'
    rows = ''.join('<tr><td><a href="/stock?code='+e(row['code'])+'">'+e(row['code'])+'</a></td><td>'+
                   ('已取得' if row['has_target'] else '待來源補齊')+'</td><td>'+e(row['target_eps'])+' '+e(row['currency'])+
                   '</td><td>'+e(row['latest_period_end'])+'</td><td>'+e(row['source'])+'</td><td>'+e(row['fetched_at'])+'</td></tr>' for row in data['rows'])
    return ('<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>'+title+'季度 EPS 完整度</title><style>body{background:#f3ebdd;color:#33241a;font:15px/1.7 system-ui;margin:0;padding:24px}main{max-width:1180px;margin:auto}a{color:#8a4f2d}section{background:#fffaf2;border-radius:16px;padding:20px;margin:16px 0}.scroll{overflow:auto}table{border-collapse:collapse;min-width:900px;width:100%}td,th{text-align:left;padding:10px;border-bottom:1px solid #dfd0bd}td:nth-child(5){max-width:260px}h1{font-size:25px}</style><main>'
            '<a href="/search">← 股票查詢</a><h1>'+title+'季度 EPS 完整度</h1><section><b>'+e(data['target'])+'：已取得 '+str(data['covered'])+' / '+str(data['total'])+' 檔；待補 '+str(len(data['missing']))+' 檔</b>'
            '<p>每小時檢查缺季；已齊全資料每 24 小時更新。抓取失敗保留舊資料並重試。按財報截止日期歸入自然年度季度，各公司財年季別可能不同。</p>'
            '<p>待來源補齊代表上游尚無可驗證的這一季單季 EPS；半年制公司也可能不提供單季。幣別沿用來源報表，不把半年累計 EPS 當單季，也不將外幣數字視為美元。</p>'
            '<p>待補：'+e('、'.join(data['missing']) or '無')+'</p></section><section class="scroll"><table><thead><tr><th>股票</th><th>狀態</th><th>'+e(data['target'])+' EPS</th><th>最新季度截止</th><th>來源</th><th>抓取時間</th></tr></thead><tbody>'+rows+'</tbody></table></section></main></html>')


def register(module, market):
    from flask import jsonify
    seed(module, market)
    if market == 'us':
        try:
            forecasts = json.loads((Path(__file__).resolve().parent / 'markets/us/eps_forecast_seed.json').read_text())['rows']
        except (OSError, ValueError, KeyError):
            forecasts = {}
        for code, payload in forecasts.items():
            key = module._eps_forecast_key(code)
            old = module._load_cache(key, None) or {}
            if age_hours(payload.get('fetched_at')) < age_hours(old.get('fetched_at')):
                module._save_cache(key, payload)
    state = dict(enabled=False, thread_started=False)
    module.REPORTED_EPS_STATE = state
    lock = threading.Lock()
    started = [None]
    def loop():
        state['enabled'] = True
        while True:
            try:
                state.update(maintenance_once(module, market))
            except Exception as exc:
                state.update(last_run=utcnow().isoformat(), error=str(exc)[:160])
            time.sleep(3600)
    def boot():
        if os.environ.get('ENABLE_REPORTED_EPS', os.environ.get('ENABLE_PREFETCH', '1')) != '1':
            return
        with lock:
            if started[0] == os.getpid():
                return
            started[0] = os.getpid()
            threading.Thread(target=loop, name=market+'-reported-eps', daemon=True).start()
            state['thread_started'] = True
    module.app.before_request(boot)
    def status():
        response = jsonify(ok=True, data=coverage(module, market), schedule=dict(state))
        response.headers['Cache-Control'] = 'no-store'
        return response
    module.app.add_url_rule('/api/reported-eps-status', 'reported_eps_status', status)
    def page():
        response = module.app.make_response(status_html(coverage(module, market), market))
        response.headers['Cache-Control'] = 'no-store'
        return response
    module.app.add_url_rule('/eps-data-status', 'reported_eps_page', page)
