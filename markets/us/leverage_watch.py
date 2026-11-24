"""Identifiable indicators in the user's seven-indicator image.

Macro/fund sources are official; insider aggregates use a named third-party publisher.
Unpublished trigger rules are not inferred.
This module does not perform I/O when rendering; network functions run in the scheduler.
"""
import calendar
from datetime import date, datetime, timedelta
from html import escape, unescape
from io import BytesIO
import math
import json
from pathlib import Path
import re

import holidays
import requests

SPY_HOLDINGS_URL = 'https://www.ssga.com/us/en/intermediary/library-content/products/fund-data/etfs/us/holdings-daily-us-en-spy.xlsx'
INSIDER_URL = 'https://www.quantisnow.com/data/insider-buying'
NDX_PE_URL = 'https://www.ssga.com/us/en/individual/etfs/state-street-spdr-portfolio-nasdaq-100-etf-qndx'
EQUITY_SERIES = 'BOGZ1LM883164115Q'
FRED_SERIES = ('M2SL', 'NASDAQ100', EQUITY_SERIES)
HEADERS = {'User-Agent': 'Mozilla/5.0', 'Accept': '*/*'}


def _finite(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def _series(rows):
    result = {}
    for day, value in rows or []:
        try:
            date.fromisoformat(day)
        except (TypeError, ValueError):
            continue
        value = _finite(value)
        if value is not None:
            result[day] = value
    return result


def _previous_month(period):
    return (date.fromisoformat(period + '-01') - timedelta(days=1)).strftime('%Y-%m')


def parse_spy_holdings(content):
    """Weights are percentage points, not fractions. Reject incomplete spreadsheets."""
    from openpyxl import load_workbook
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        day, header, holdings = None, None, {}
        for row in workbook.active.values:
            cells = [str(v or '').strip() for v in row]
            if cells and cells[0] == 'Holdings:':
                day = datetime.strptime(cells[1].removeprefix('As of '), '%d-%b-%Y').date().isoformat()
            if 'Ticker' in cells and 'Weight' in cells and 'Name' in cells:
                header = {key: cells.index(key) for key in ('Name', 'Ticker', 'Weight')}
                continue
            if not header:
                continue
            ticker = cells[header['Ticker']]
            name = cells[header['Name']]
            weight = _finite(row[header['Weight']])
            if (ticker and name and weight is not None and 0 < weight < 30
                    and ticker not in ('USD', 'CASH', 'US DOLLAR')):
                if ticker in holdings:
                    raise ValueError('duplicate SPY security')
                holdings[ticker] = {'ticker': ticker, 'name': name, 'weight_pct': weight}
        total = sum(r['weight_pct'] for r in holdings.values())
        if not day or len(holdings) < 400 or not 90 < total < 110:
            raise ValueError('incomplete SPY holdings or unsupported weight units')
        top = sorted(holdings.values(), key=lambda r: r['weight_pct'], reverse=True)[:10]
        return {'date': day, 'value': round(sum(r['weight_pct'] for r in top), 4),
                'unit': '%', 'source': 'State Street SPY daily holdings', 'source_url': SPY_HOLDINGS_URL,
                'proxy': True, 'top_holdings': top, 'security_count': len(holdings)}
    finally:
        workbook.close()


def fetch_concentration():
    response = requests.get(SPY_HOLDINGS_URL, headers=HEADERS, timeout=(5, 20))
    response.raise_for_status()
    return parse_spy_holdings(response.content)


def parse_cboe_monthly(text, period, source_url):
    """Use paired SPX/0DTE monthly ADVs in one bullet, never all-index/XSP totals.

    Published ADV figures are rounded, so the derived share is explicitly approximate.
    Fail closed on editorial format changes instead of extracting an unrelated number.
    """
    def plain(fragment):
        return re.sub(r'\s+', ' ', unescape(re.sub(r'<[^>]+>', ' ', fragment))).replace('®', '').strip()
    month = date.fromisoformat(period + '-01')
    headings = re.findall(r'<h1\b[^>]*>(.*?)</h1>', text, re.I | re.S)
    if not any(month.strftime('%B %Y').lower() in plain(h).lower() for h in headings):
        raise ValueError('Cboe report month not confirmed')
    for item in re.findall(r'<li\b[^>]*>(.*?)</li>', text, re.I | re.S):
        line = plain(item)
        # Require both monthly measures in the same bullet to exclude quarterly records.
        if 'monthly' not in line.lower() or 'quarterly' in line.lower():
            continue
        total = re.search(r'S&P 500 Index Options\s*\(SPX\).*?monthly ADV of ([\d.]+) million contracts', line, re.I)
        odte = re.search(r'SPX zero-days-to-expiry\s*\(0DTE\).*?ADV of ([\d.]+) million contracts', line, re.I)
        if total and odte:
            denominator, numerator = float(total[1]), float(odte[1])
            if not 0 < numerator <= denominator:
                raise ValueError('invalid Cboe ADV ratio')
            return {'date': period, 'value': round(numerator / denominator * 100, 2), 'unit': '%',
                    'approximate': True, 'odte_adv_million': numerator, 'spx_adv_million': denominator,
                    'source': 'Cboe monthly volume highlights', 'source_url': source_url}
    raise ValueError('no comparable monthly SPX and 0DTE ADV pair')


def fetch_odte(today=None):
    period = (today or date.today()).strftime('%Y-%m')
    for _ in range(3):
        period = _previous_month(period)
        month = date.fromisoformat(period + '-01')
        url = ('https://www.cboe.com/insights/posts/market-metrics-that-matter-derivatives-'
               + month.strftime('%B-%Y').lower() + '-volume-highlights/')
        try:
            response = requests.get(url, headers=HEADERS, timeout=(4, 12))
            response.raise_for_status()
            return parse_cboe_monthly(response.text, period, url)
        except (requests.RequestException, ValueError):
            continue
    raise ValueError('no recent usable Cboe monthly report')


def _plain(fragment):
    fragment = re.sub(r'<script\b.*?</script>', ' ', fragment, flags=re.I | re.S)
    return re.sub(r'\s+', ' ', unescape(re.sub(r'<[^>]+>', ' ', fragment))).strip()


def parse_insider_amounts(text):
    """Latest usable monthly dollar totals, excluding publisher-flagged ingest gaps."""
    visible = _plain(text)
    updated = re.search(r'Last updated (\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) UTC', visible)
    if not updated:
        raise ValueError('insider source update date missing')
    date.fromisoformat(updated[1])
    candidates = []
    for table in re.findall(r'<table\b[^>]*>.*?</table>', text, re.I | re.S):
        head = _plain(table.split('</thead>', 1)[0])
        if not all(label in head for label in ('Insider purchase value', 'Insider open-market sale value')):
            continue
        for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', table, re.I | re.S):
            cells = re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.I | re.S)
            if len(cells) != 6 or 'incomplete' in _plain(cells[0]).lower():
                continue
            month_link = re.search(r'/data/insider-buying/(\d{4}-\d{2})', cells[0])
            if not month_link:
                continue
            period = month_link[1]
            date.fromisoformat(period + '-01')
            amounts = []
            for cell in (cells[1], cells[5]):
                amount = re.fullmatch(r'\$([\d,.]+)([KMBT]?)', _plain(cell))
                if not amount:
                    break
                value = float(amount[1].replace(',', '')) * {'': 1, 'K': 1e3, 'M': 1e6, 'B': 1e9, 'T': 1e12}[amount[2]]
                amounts.append(value)
            if len(amounts) != 2 or amounts[0] <= 0 or amounts[1] < 0 or period > updated[1][:7]:
                continue
            bought, sold = amounts
            ratio = sold / bought
            candidates.append({'date': period, 'value': round(ratio, 4), 'unit': 'x',
                'buy_usd': bought, 'sell_usd': sold, 'approximate': True,
                'month_to_date': 'to date' in _plain(cells[0]).lower(),
                'source_updated_at': updated[1] + ' ' + updated[2] + ' UTC',
                'source': 'Quantisnow · SEC Form 4 aggregates (third party)', 'source_url': INSIDER_URL,
                'threshold': {'value': 5, 'operator': '>=', 'exceeded': ratio >= 5}})
    if not candidates:
        raise ValueError('no usable insider buy and sell dollar totals')
    return max(candidates, key=lambda item: item['date'])


def fetch_insider():
    try:
        response = requests.get(INSIDER_URL, headers=HEADERS, timeout=(5, 20))
        response.raise_for_status()
        return parse_insider_amounts(response.text)
    except (requests.RequestException, ValueError) as exc:
        # Some production networks cannot reach the public publisher. Preserve
        # verified provenance and let build_snapshot prefer any newer cached value.
        seed = json.loads(Path(__file__).with_name('leverage_watch_seed.json').read_text())
        item = (seed.get('indicators') or {}).get('insider_sell_buy') or {}
        bought, sold = _finite(item.get('buy_usd')), _finite(item.get('sell_usd'))
        if not item.get('date') or not item.get('source_updated_at') or bought is None or sold is None or bought <= 0 or sold < 0:
            raise ValueError('no usable verified insider snapshot') from exc
        ratio = sold / bought
        return {**item, 'value': round(ratio, 4),
                'threshold': {'value': 5, 'operator': '>=', 'exceeded': ratio >= 5},
                'retained': True, 'snapshot_fallback': True,
                'snapshot_fetched_at': seed.get('snapshot_fetched_at'),
                'live_fetch_error': type(exc).__name__}


def parse_ndx_pe(text):
    """Only the Nasdaq-100 Index Characteristics P/E; never fund FY1 or P/CF."""
    for section in re.findall(r'<section\b[^>]*>.*?</section>', text, re.I | re.S):
        heading = re.search(r'<h2\b[^>]*>(.*?)</h2>', section, re.I | re.S)
        if not heading or 'Index Characteristics' not in _plain(heading[1]):
            continue
        as_of = re.search(r'as of ([A-Za-z]+ \d{1,2} \d{4})', _plain(heading[1]))
        if not as_of:
            continue
        day = datetime.strptime(as_of[1], '%b %d %Y').date().isoformat()
        for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', section, re.I | re.S):
            label = re.search(r'<th\b[^>]*>(.*?)</th>', row, re.I | re.S)
            value = re.search(r'<td\b[^>]*>(.*?)</td>', row, re.I | re.S)
            if not label or not value or _plain(label[1]).replace('\ufeff', '').strip() != 'Price/Earnings':
                continue
            pe = _finite(_plain(value[1]))
            if pe is None or pe <= 0:
                continue
            return {'date': day, 'value': pe, 'unit': 'x', 'index_id': 'NDX',
                    'pe_basis': 'provider_price_earnings_not_fy1',
                    'source': 'State Street · Nasdaq-100 Index Characteristics', 'source_url': NDX_PE_URL,
                    'threshold': {'value': 30, 'operator': '>', 'exceeded': pe > 30}}
    raise ValueError('dated Nasdaq-100 index Price/Earnings row missing')


def fetch_ndx_pe():
    response = requests.get(NDX_PE_URL, headers=HEADERS, timeout=(5, 20))
    response.raise_for_status()
    return parse_ndx_pe(response.text)


def margin_indicator(margin):
    rows = {}
    for row in (margin or {}).get('history') or []:
        period, value = row.get('period'), _finite(row.get('debit_million'))
        try:
            date.fromisoformat(period + '-01')
        except (TypeError, ValueError):
            continue
        if value is not None and value > 0:
            rows[period] = value
    if not rows:
        return {}
    period = max(rows)
    previous = _previous_month(period)
    if previous not in rows:
        return {}  # Missing month is not a one-month change.
    return {'date': period, 'value': round((rows[period] / rows[previous] - 1) * 100, 2),
            'unit': '%', 'balance_million': rows[period], 'prior_balance_million': rows[previous],
            'base_period': previous, 'source': 'FINRA Rule 4521(d)',
            'source_url': 'https://www.finra.org/rules-guidance/key-topics/margin-accounts/margin-statistics',
            'retained': bool((margin or {}).get('using_last_success') or (margin or {}).get('stale'))}


def buffett_indicator(series):
    equities, gdp = _series(series.get(EQUITY_SERIES)), _series(series.get('GDP'))
    common = sorted(d for d in equities.keys() & gdp.keys() if equities[d] > 0 and gdp[d] > 0)
    if not common:
        return {}
    day = common[-1]
    dt = date.fromisoformat(day)
    return {'date': '%s-Q%s' % (dt.year, (dt.month - 1) // 3 + 1), 'observation_date': day,
            'value': round(equities[day] / (gdp[day] * 1000) * 100, 2), 'unit': '%',
            'equity_million': equities[day], 'gdp_billion_saar': gdp[day],
            'source': 'FRED / Federal Reserve Z.1 + BEA GDP',
            'source_url': 'https://fred.stlouisfed.org/series/' + EQUITY_SERIES}


def m2_ndx_indicator(series, today=None):
    today = today or date.today()
    m2 = {day[:7]: value for day, value in _series(series.get('M2SL')).items() if value > 0}
    closes = _series(series.get('NASDAQ100'))
    # Only exact last NYSE trading-day closes for completed months qualify.
    ndx = {}
    for day in sorted(closes):
        if closes[day] > 0:
            ndx[day[:7]] = (day, closes[day])
    valid = {}
    for period, (day, value) in ndx.items():
        year, month = map(int, period.split('-'))
        end = date(year, month, calendar.monthrange(year, month)[1])
        if end >= today:
            continue
        closures = holidays.financial_holidays('NYSE', years=[year])
        while end.weekday() >= 5 or end in closures:
            end -= timedelta(days=1)
        if day == end.isoformat():
            valid[period] = (day, value)
    for period in sorted(m2.keys() & valid.keys(), reverse=True):
        base = '%s%s' % (int(period[:4]) - 1, period[4:])
        if base not in m2 or base not in valid:
            continue
        m2_yoy, ndx_yoy = (m2[period] / m2[base] - 1) * 100, (valid[period][1] / valid[base][1] - 1) * 100
        return {'date': period, 'base_period': base, 'value': round(m2_yoy - ndx_yoy, 2), 'unit': 'pp',
                'm2_yoy_pct': round(m2_yoy, 2), 'ndx_yoy_pct': round(ndx_yoy, 2),
                'ndx_date': valid[period][0], 'ndx_base_date': valid[base][0],
                'source': 'FRED M2SL + NASDAQ100', 'source_url': 'https://fred.stlouisfed.org/series/M2SL'}
    return {}


def build_snapshot(series, margin=None, concentration=None, odte=None, previous=None, today=None, insider=None, ndx_pe=None):
    indicators = {'margin_mom': margin_indicator(margin), 'spx_odte': odte or {},
                  'sp500_top10': concentration or {}, 'buffett': buffett_indicator(series),
                  'm2_ndx_gap': m2_ndx_indicator(series, today),
                  'insider_sell_buy': insider or {}, 'ndx_pe': ndx_pe or {}}
    for key, item in indicators.items():
        old = ((previous or {}).get('indicators') or {}).get(key) or {}
        if old and (not item or (old.get('date', ''), old.get('source_updated_at', '')) > (item.get('date', ''), item.get('source_updated_at', ''))):
            indicators[key] = {**old, 'retained': True}
        elif item:
            item.setdefault('retained', False)
    return {'schema': 2, 'recognized_count': 7, 'skipped_count': 0, 'indicators': indicators}


def render_panel(data):
    def bi(zh, en):
        return '<span class="q-zh">%s</span><span class="q-en" style="display:none">%s</span>' % (zh, en)

    specs = [
        ('margin_mom', '保證金借款月增率', 'Margin debt MoM',
         'FINRA 客戶融資借方餘額；只比較相鄰月份。增加代表融資餘額擴張，並非一律看空。',
         'FINRA customer margin debit balances, adjacent months only. Growth means expanding margin balances, not an automatic bearish signal.',
         '（本月融資餘額／上月餘額 − 1）×100%', '(Current / previous month balance − 1) × 100%'),
        ('spx_odte', 'SPX 0DTE 占比（約略月值）', 'SPX 0DTE share (monthly estimate)',
         '按 Cboe 同月公布的 SPX 0DTE 與 SPX 總日均量估算。原始量已四捨五入，非當日值，也不含「高波動日」子樣本。',
         'Estimated from Cboe’s rounded monthly SPX 0DTE and total SPX ADVs. Not a daily or high-volatility-day statistic.',
         '同月 0DTE ADV／SPX 總 ADV ×100%', 'Same-month 0DTE ADV / total SPX ADV × 100%'),
        ('sp500_top10', '標普前十大集中度（SPY 代理）', 'S&P 500 top-ten concentration (SPY proxy)',
         '加總 SPY 官方持股前十大證券權重；不同股類分開計，不是前十大公司，也不等於官方指數權重。',
         'Sum of the ten largest securities in official SPY holdings. Share classes count separately; not ten issuers or exact index weights.',
         'SPY 前十大證券持倉權重加總', 'Sum of SPY’s ten largest security weights'),
        ('buffett', '巴菲特指標（Z.1 季資料口徑）', 'Buffett indicator (quarterly Z.1 basis)',
         '以美國國內公開股票季底市值，除以同季名目 GDP 年率。屬長期估值參考，不是即時總市值或槓桿倍數。',
         'Quarter-end domestic public equity value / same-quarter nominal GDP at an annual rate. A long-term valuation reference, not a live market cap or leverage ratio.',
         'BOGZ1LM883164115Q（百萬美元）／[GDP（十億美元）×1000] ×100%',
         'BOGZ1LM883164115Q (USD million) / [GDP (USD billion) × 1000] × 100%'),
        ('m2_ndx_gap', 'M2 與 NDX 年增率差', 'M2 minus NDX YoY growth',
         '同月份 M2 年增率減 NDX 年增率；NDX 採月底最後交易日收盤，缺少完整端點不補值。負值表示股價年增幅高於 M2。',
         'Same-month M2 YoY minus NDX YoY, using last-trading-day NDX closes. Missing endpoints are excluded. A negative gap means stocks grew faster than M2.',
         'M2 年增率 − NASDAQ100 年增率（百分點）', 'M2 YoY − NASDAQ100 YoY (percentage points)'),
        ('insider_sell_buy', '內部人賣出／買入金額', 'Insider sell / buy dollar ratio',
         'Quantisnow 彙整的 SEC Form 4 公開市場買賣金額；來源金額四捨五入，比值為約值，非交易筆數比或 SEC 官方市場總計。排除來源標示缺漏的月份；未結束月份顯示「本月至今」。',
         'Quantisnow aggregates of rounded SEC Form 4 open-market dollar purchases and sales; an approximate value ratio, not trade counts or an official SEC market total. Known ingest-gap months are excluded; ongoing months are labelled month to date.',
         '賣出金額／買入金額；≥5 倍為超標（使用者設定）',
         'Sale value / purchase value; ≥5x exceeds the user-defined threshold'),
        ('ndx_pe', 'Nasdaq-100 指數本益比', 'Nasdaq-100 index P/E',
         '取 State Street Nasdaq-100 指數特徵表的 Price/Earnings 列，不使用基金 FY1 預估本益比，也不混用納斯達克綜合指數。計算方法依來源。',
         'Uses the Price/Earnings row in State Street’s Nasdaq-100 Index Characteristics, excluding fund FY1 forward P/E and the Nasdaq Composite. Calculation methodology follows the publisher.',
         '來源指數 Price/Earnings；>30 倍為超標（使用者設定）',
         'Published index Price/Earnings; >30x exceeds the user-defined threshold'),
    ]
    out = ['<details id="us-leverage-watch" class="fed-policy-fold leverage-fold" open><summary>',
           bi('美股槓桿七指標<small>逐項數據・日期・判準</small>', 'Seven US leverage indicators<small>Data · periods · rules</small>'),
           '</summary><div class="leverage-content"><p class="policy-note">',
           bi('這組觀察涵蓋融資、選擇權活躍度、集中度、估值與貨幣背離。內部人金額比與本益比依你設定的門檻標示；其餘五項門檻未確認，不計算整體「幾項觸發」。資料日期各自標示。',
              'These observations cover margin balances, option activity, concentration, valuation and monetary divergence. The insider ratio and P/E use your configured thresholds. The other five rules are unconfirmed, so no composite trigger count is calculated. Each card has its own observation period.'),
           '</p><div class="leverage-grid">']
    for key, zh, en, note_zh, note_en, formula_zh, formula_en in specs:
        item = ((data or {}).get('indicators') or {}).get(key) or {}
        value = item.get('value')
        display = '—' if value is None else ('≈' if item.get('approximate') else '') + ('%+.2f' % value if key in ('margin_mom', 'm2_ndx_gap') else '%.2f' % value) + (' pp' if item.get('unit') == 'pp' else 'x' if item.get('unit') == 'x' else '%')
        out += ['<article class="leverage-card" data-leverage-key="' + key + '"><h3>', bi(zh, en),
                '</h3><strong>' + display + '</strong><small>',
                bi('資料期間：', 'Observation period: '), escape(item.get('date') or '—'), '</small>']
        if not item:
            out += ['<p class="leverage-status">' + bi('來源資料待更新，未推估數值。', 'Awaiting usable source data; no estimate substituted.') + '</p>']
        elif item.get('snapshot_fallback'):
            out += ['<p class="leverage-status">' + bi('來源連線失敗，沿用已核對快照。', 'Publisher connection failed; verified snapshot retained.') + '</p>']
        elif item.get('retained'):
            out += ['<p class="leverage-status">' + bi('沿用最近成功資料，日期如上。', 'Last successful data retained; original period shown above.') + '</p>']
        if item.get('threshold'):
            rule = item['threshold']
            flag = rule['exceeded']
            out += ['<p class="leverage-signal ' + ('over' if flag else 'within') + '">',
                    bi('數據超標' if flag else '數據未超標', 'Above threshold' if flag else 'Within threshold'),
                    ' · ' + ('≥' if rule['operator'] == '>=' else '>') + str(rule['value']) + 'x</p>']
        if key == 'insider_sell_buy' and item:
            if item.get('month_to_date'):
                out += ['<p class="leverage-status">' + bi('本月至今（尚未結束）', 'Month to date (ongoing)') + '</p>']
            out += ['<p>' + bi('買入 %.2f 億美元／賣出 %.2f 億美元' % (item['buy_usd'] / 1e8, item['sell_usd'] / 1e8),
                              'Bought %.2f B USD / sold %.2f B USD' % (item['buy_usd'] / 1e9, item['sell_usd'] / 1e9)) + '</p>',
                    '<p>' + bi('來源更新：', 'Publisher updated: ') + escape(item.get('source_updated_at') or '—') + '</p>']
        if key == 'margin_mom' and item:
            out += ['<p>' + bi('融資餘額 %.2f 兆美元' % (item['balance_million'] / 1e6),
                              'Margin balance %.2f T USD' % (item['balance_million'] / 1e6)) + '</p>']
        if key == 'm2_ndx_gap' and item:
            out += ['<p>M2 %+.2f%% · NDX %+.2f%%</p>' % (item['m2_yoy_pct'], item['ndx_yoy_pct'])]
        if key == 'spx_odte' and item:
            out += ['<p>0DTE ADV %.2fM / SPX ADV %.2fM</p>' % (item['odte_adv_million'], item['spx_adv_million'])]
        out += ['<p>' + bi(note_zh, note_en) + '</p><details><summary>',
                bi('公式與來源', 'Formula &amp; source'), '</summary><p>', bi(formula_zh, formula_en), '</p>']
        if item.get('source_url'):
            out += ['<p><a href="' + escape(item['source_url'], quote=True) + '" target="_blank" rel="noopener noreferrer">',
                    escape(item.get('source') or 'Source') + '</a></p>']
        if key == 'buffett' and item:
            out += ['<p><a href="https://fred.stlouisfed.org/series/GDP" target="_blank" rel="noopener noreferrer">BEA GDP (FRED)</a></p>']
        if key == 'm2_ndx_gap' and item:
            out += ['<p><a href="https://fred.stlouisfed.org/series/NASDAQ100" target="_blank" rel="noopener noreferrer">NASDAQ100 (FRED)</a></p>']
        if key == 'sp500_top10' and item:
            out += ['<ol class="leverage-holdings">']
            out += ['<li>%s <b>%.2f%%</b></li>' % (escape(row['ticker']), row['weight_pct']) for row in item.get('top_holdings', [])]
            out += ['</ol>']
        out += ['</details></article>']
    out += ['</div><p class="policy-note">',
            bi('第六、七項名稱與門檻依你的補充設定。其餘門檻未確認；各項更新頻率不同，缺值或舊資料不代表「七項同步觸發」，也不構成買賣建議。',
               'Indicators six and seven follow your supplied labels and thresholds. The other rules are unconfirmed; different release schedules, missing values and old data cannot establish seven simultaneous triggers or an investment recommendation.'),
            '</p></div></details>']
    return ''.join(out)


CSS = '''
.leverage-content{padding:0 16px 16px}.leverage-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:12px}.leverage-card{min-width:0;border:1px solid var(--grounds);border-radius:var(--radius-element);padding:15px;background:var(--foam)}.leverage-card h3{margin:0 0 10px;font-size:14px;line-height:1.5}.leverage-card>strong{display:block;font:800 28px var(--font-num);color:var(--espresso)}.leverage-card>small{display:block;margin-top:5px;color:var(--mocha);font:600 11px var(--font-num)}.leverage-card p{font-size:11px;line-height:1.65;color:var(--mocha);overflow-wrap:anywhere}.leverage-card details{border-top:1px dashed var(--grounds);padding-top:8px}.leverage-card summary{cursor:pointer;font-size:11px;color:var(--caramel-2)}.leverage-card a{color:var(--caramel-2)}.leverage-status{font-weight:700}.leverage-signal{font-weight:800}.leverage-card .leverage-signal.over{color:#b64034}.leverage-card .leverage-signal.within{color:#2f7a53}.leverage-holdings{padding-left:22px;font:11px/1.8 var(--font-num);color:var(--mocha)}.leverage-holdings b{float:right}@media(max-width:560px){.leverage-content{padding:0 10px 12px}.leverage-grid{grid-template-columns:1fr}.leverage-card{padding:13px}}
'''
