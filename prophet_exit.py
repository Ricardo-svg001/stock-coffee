"""Shared Taiwan/US short-term exit planner. Pure calculations; cache-only adapters.

Historical-window half-upside is a chosen empirical target, not a theorem-backed
per-trade guarantee. The image-style lower line is a mean-estimation rule.
"""
from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import math
import os
import re
import statistics


def _number(value, label, low, high):
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(label + '格式不正確') from None
    if not math.isfinite(result) or not low <= result <= high:
        raise ValueError('%s須介於 %s～%s' % (label, low, high))
    return result


def parameters(lookback=60, horizon=20, z=1.645, entry=None):
    lookback_value = _number(lookback, '回看天數', 20, 252)
    horizon_value = _number(horizon, '持有天數', 1, 60)
    if not lookback_value.is_integer() or not horizon_value.is_integer():
        raise ValueError('天數必須是整數交易日')
    n, h = int(lookback_value), int(horizon_value)
    if n - h < 10:
        raise ValueError('回看天數至少須比持有天數多10個交易日')
    return {'lookback': n, 'horizon': h, 'z': _number(z, 'z係數', 0.1, 4),
            'entry': None if entry in (None, '') else _number(entry, '參考買入價', 0.0001, 1e9)}


def order_price(value, market, upward):
    """Executable ordinary-equity ticks. Targets round up, lower lines round down."""
    if not math.isfinite(value) or value <= 0:
        return None
    amount = Decimal(str(value)).quantize(Decimal('0.000000001'))  # remove binary-float dust
    tick = Decimal('0.01')
    if market == 'tw':
        for upper, step in [(10, '.01'), (50, '.05'), (100, '.1'), (500, '.5'), (1000, '1'), (math.inf, '5')]:
            if amount < upper:
                tick = Decimal(step)
                break
    result = (amount / tick).to_integral_value(rounding=ROUND_CEILING if upward else ROUND_FLOOR) * tick
    return float(result) if result > 0 else None


def calculate(history, *, market, lookback=60, horizon=20, z=1.645, entry=None):
    if market not in ('tw', 'us'):
        raise ValueError('不支援的市場')
    params = parameters(lookback, horizon, z, entry)
    points = {}
    for row in history or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            raise ValueError('股價資料格式不正確')
        day = str(row[0])[:10]
        try:
            date.fromisoformat(day)
        except ValueError:
            raise ValueError('股價資料日期不正確') from None
        if day in points and points[day] != row[1]:
            raise ValueError('同一交易日有不同收盤價，無法安全試算')
        points[day] = row[1]
    rows = sorted(points.items())[-params['lookback']:]
    if len(rows) < params['lookback']:
        raise ValueError('歷史資料不足：需要%d筆收盤，目前僅有%d筆；請縮短回看天數或等待背景更新' % (params['lookback'], len(rows)))
    rows = [(d, _number(p, '歷史收盤價', .000001, 1e12)) for d, p in rows]
    prices = [p for _, p in rows]
    n, h = params['lookback'], params['horizon']
    maxima = [max(0., max(prices[i + 1:i + h + 1]) / prices[i] - 1) for i in range(n - h)]
    mean, stdev = statistics.mean(prices), statistics.stdev(prices)
    prophet_upside = statistics.mean(maxima)
    reference = params['entry'] if params['entry'] is not None else prices[-1]
    raw_target = reference * (1 + .5 * prophet_upside)
    raw_stop = mean - params['z'] * stdev / math.sqrt(n)
    target, stop = order_price(raw_target, market, True), order_price(raw_stop, market, False)
    state = 'within_band'
    bearish = stop is not None and target < stop
    if bearish:
        state = 'bearish'
    elif prophet_upside == 0:
        state = 'no_upside'
    elif stop is None:
        state = 'invalid_stop'
    elif stop >= target:
        state = 'overlapping'
    elif prices[-1] >= target:
        state = 'at_target'
    elif prices[-1] <= stop:
        state = 'at_stop'
    largest_move = max(abs(prices[i] / prices[i - 1] - 1) for i in range(1, n)) * 100
    return {'market': market, 'currency': 'TWD' if market == 'tw' else 'USD',
            'parameters': params, 'as_of': rows[-1][0], 'start_date': rows[0][0],
            'latest_close': prices[-1], 'reference_price': reference,
            'reference_basis': 'entry' if params['entry'] is not None else 'latest_close',
            'take_profit': target, 'stop_loss': stop, 'raw_take_profit': raw_target, 'raw_stop_loss': raw_stop,
            'take_profit_pct': (target / reference - 1) * 100,
            'stop_loss_pct': (stop / reference - 1) * 100 if stop else None,
            'mean': mean, 'stdev': stdev, 'standard_error': stdev / math.sqrt(n),
            'expected_max_upside_pct': prophet_upside * 100, 'window_count': len(maxima),
            'largest_daily_move_pct': largest_move, 'state': state, 'history': rows,
            'suitable_environment': 'range_bound',
            'regime_rule': 'take_profit_below_stop_loss',
            'market_regime': 'bearish_by_exit_levels' if bearish else 'not_classified',
            'applicability': 'not_applicable' if bearish else 'not_determined',
            'method': 'historical_window_half_upside_and_mean_lower_line_v1'}


def stocks_from_cache(module, market):
    if market == 'tw':
        identity = module._stock_identity_lookup()
        return [{'code': code, 'name': item['name'], 'name_en': item.get('name_en') or item['name']}
                for code, item in identity.items() if re.fullmatch(r'\d{4}', code)]
    return [{'code': str(row['symbol']).upper(), 'name': module.zh_company(row['symbol'], row.get('name') or row['symbol']),
             'name_en': row.get('name') or row['symbol']}
            for row in (module._load_cache('universe.json', None) or [])
            if isinstance(row, dict) and re.fullmatch(r'[A-Za-z][A-Za-z0-9.-]{0,11}', str(row.get('symbol') or ''))]


def history_from_cache(module, market, code, lookback=252):
    if market == 'us':
        return module._load_cache('hist_%s.json' % code, None) or []
    raw = module._long_close_raw_from_disk(code)
    values = {module.pd.Timestamp(d): float(v) for d, v in raw.items()}
    files = sorted(f for f in os.listdir(module.CACHE_DIR) if re.fullmatch(r'day_\d{8}\.json', f))[-520:]
    found = 0
    for filename in reversed(files):
        value = ((module._load_cache(filename, None) or {}).get('closes') or {}).get(code)
        if value is not None:
            values[module.pd.Timestamp(filename[4:12])] = value
            found += 1
            if found >= lookback:
                break
    if not values:
        return []
    series = module.pd.Series(values, dtype=float).sort_index()
    adjusted = module.adjust_close_series(series, code)
    return [(module.pd.Timestamp(d).strftime('%Y-%m-%d'), float(v)) for d, v in adjusted.items()]


def register(module, market):
    """Attach to each existing app before its PAGE_ROUTES registration loop."""
    from flask import jsonify, request
    module.PAGE = install_page(module.PAGE, market)
    module.PAGE_ROUTES['short-term'] = {
        'page': 'pprophet', 'index': True,
        'zh': ('短線觀點：先知不等式｜停利停損價位試算', '選擇股票、回看與持有交易日、z係數，依歷史區間最大漲幅與均價下界估算停利停損。'),
        'en': ('Short-term View: Prophet Inequality | Exit Price Planner', 'Select a stock, lookback, holding horizon and z coefficient to estimate historical-model exit levels.')}
    module.PAGE_PATHS['pprophet'] = 'short-term'
    import half_kelly
    half_kelly.register(module, market)

    def authorize():
        if not module._valid_app_token(request.headers.get('X-App-Token', '')):
            return jsonify(error='連線憑證已過期，請重新整理頁面', error_code='token_expired'), 403
        return None

    def stock_list():
        denied = authorize()
        if denied:
            return denied
        return jsonify(stocks=stocks_from_cache(module, market))

    def levels():
        denied = authorize()
        if denied:
            return denied
        try:
            params = parameters(request.args.get('lookback', '60'), request.args.get('horizon', '20'),
                                request.args.get('z', '1.645'), request.args.get('entry'))
            code = str(request.args.get('code') or '').strip().upper()
            pattern = r'\d{4}' if market == 'tw' else r'[A-Z][A-Z0-9.-]{0,11}'
            if not re.fullmatch(pattern, code):
                raise ValueError('請輸入有效的股票代碼')
            known = {row['code']: row for row in stocks_from_cache(module, market)}
            if code not in known:
                return jsonify(error='此股票尚未列入本站可用股票清單', error_code='unknown_stock'), 404
            history = history_from_cache(module, market, code, params['lookback'])
            result = calculate(history, market=market, **params)
        except ValueError as exc:
            return jsonify(error=str(exc), error_code='invalid_input_or_history'), 422
        except Exception:
            return jsonify(error='股價快取或還原口徑目前無法確認，請稍後再試', error_code='data_unavailable'), 503
        result.update(code=code, name=known[code]['name'], name_en=known[code]['name_en'],
                      price_basis='台股：向後還原收盤' if market == 'tw' else '美股：本站拆股還原收盤快取')
        return jsonify(result)

    # TW's existing guard additionally checks origin/rate; US follows its token convention.
    module.app.add_url_rule('/api/prophet/stocks', 'prophet_stocks', module.guard(stock_list) if market == 'tw' else stock_list)
    module.app.add_url_rule('/api/prophet/levels', 'prophet_levels', module.guard(levels) if market == 'tw' else levels)


def bi(zh, en):
    return '<span class="q-zh">%s</span><span class="q-en" style="display:none">%s</span>' % (zh, en)


def component(market):
    return '''<div class="page" id="pprophet"><section class="card prophet-panel"><div class="prophet-head"><small>SHORT-TERM VIEW</small><h1>''' + bi('短線觀點：先知不等式', 'Short-term View: Prophet Inequality') + '''</h1><p>''' + bi('適用環境：盤整市場。以歷史分布試算停利、停損價位。', 'Suitable environment: range-bound markets. Estimate exit levels from historical observations.') + '''</p></div>
<form id="prophetForm" class="prophet-form"><label>''' + bi('股票代碼／搜尋名稱', 'Stock code / search name') + '''<input id="prophetCode" name="code" list="prophetStocks" required autocomplete="off" maxlength="40"><datalist id="prophetStocks"></datalist></label>
<label>''' + bi('回看天數（交易日）', 'Lookback (sessions)') + '''<input id="prophetLookback" name="lookback" type="number" min="20" max="252" step="1" list="prophetLookbacks" value="60" required><datalist id="prophetLookbacks"><option value="60"><option value="90"><option value="120"><option value="252"></datalist></label>
<label>''' + bi('預計持有（交易日）', 'Holding horizon (sessions)') + '''<input id="prophetHorizon" name="horizon" type="number" min="1" max="50" step="1" value="20" required></label>
<label>''' + bi('z 係數', 'z coefficient') + '''<input id="prophetZ" name="z" type="number" min="0.1" max="4" step="any" value="1.645" required><span class="prophet-presets"><button type="button" data-prophet-z="1.28">1.28</button><button type="button" data-prophet-z="1.645">1.645</button><button type="button" data-prophet-z="2.33">2.33</button></span></label>
<label>''' + bi('參考買入價（選填）', 'Reference entry price (optional)') + '''<input id="prophetEntry" name="entry" type="number" min="0.0001" max="1000000000" step="any"><small>''' + bi('未填時，使用最新收盤價。', 'Blank uses the latest closing price.') + '''</small></label><button id="prophetSubmit" class="btn prophet-submit" type="submit">''' + bi('計算價位', 'Calculate levels') + '''</button></form>
<p id="prophetStatus" role="status" aria-live="polite">''' + bi('正在讀取股票清單…', 'Loading the stock list…') + '''</p><div id="prophetResult" hidden></div>
<details class="prophet-method"><summary>''' + bi('計算方式與資料口徑', 'Method &amp; data basis') + '''</summary><p>''' + bi('回看 n 個交易日，在其中建立所有完整的 h 日持有窗口。每個窗口以起始收盤價為基準，計算之後 h 日最高收盤的正漲幅；取平均，再取一半作為停利目標漲幅。窗口會重疊，樣本數不是獨立交易次數。', 'Within n observed sessions, form every complete h-session holding window. Measure each window’s maximum positive closing-price return, average the results and use half as the target return. Overlapping windows are not independent trades.') + '''</p><p><b>''' + bi('停利價', 'Target') + '''</b>＝''' + bi('參考買入價 ×（1 ＋ 0.5 × 平均最大正漲幅）', 'Reference price × (1 + 0.5 × mean maximum positive return)') + '''</p><p><b>''' + bi('停損線', 'Lower exit line') + '''</b>＝''' + bi('回看均價 − z × 樣本標準差 ÷ √n', 'Lookback mean − z × sample standard deviation / √n') + '''</p><p>''' + bi('本頁依「停利價低於停損價」標記空頭狀態，並標示暫時不適用；其他情況不代表已確認為盤整。這是依圖片概念實作的歷史模型，停損線採均值標準誤規則，並非未來股價的95%預測下界。', 'This page flags a bearish state when the target is below the lower exit line. Other outcomes do not confirm a range-bound market. The lower line uses a mean-standard-error rule, not a 95% future-price prediction bound.') + '''</p><p>''' + bi('使用本站已快取的還原收盤，非即時報價。台股按一般股票跳動單位、美股按0.01美元顯示價位；停利向上、停損向下取價。未含交易成本、跳空與滑價。', 'Uses existing adjusted-close caches, not live quotes. Levels use ordinary Taiwan equity ticks or US $0.01 increments, rounding targets up and lower lines down. Costs, gaps and slippage are excluded.') + '''</p></details></section></div>'''


CSS = '''
.prophet-panel{max-width:1100px!important;margin:0 auto!important}.prophet-head small{font:700 11px var(--font-num);letter-spacing:.13em;color:var(--caramel-2)}.prophet-head h1{font:850 27px/1.4 var(--font-head);margin:9px 0;color:var(--espresso)}.prophet-head p{font-size:13px;color:var(--mocha)}.prophet-form{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin:24px 0 12px}.prophet-form label{display:flex;flex-direction:column;gap:7px;font-size:12px;font-weight:750;color:var(--espresso);min-width:0}.prophet-form input{box-sizing:border-box;width:100%;min-width:0;padding:11px 12px;border:1px solid var(--grounds);border-radius:var(--radius-inner,10px);background:var(--foam);color:var(--espresso);font:15px var(--font-num)}.prophet-form small{font-size:10px;color:var(--mocha);font-weight:400}.prophet-presets{display:flex;gap:5px}.prophet-presets button{border:1px solid var(--grounds);background:var(--foam);color:var(--caramel-2);border-radius:20px;padding:4px 9px;cursor:pointer;font:11px var(--font-num)}.prophet-submit{align-self:center;min-height:44px;background:var(--espresso)!important;color:var(--foam)!important;border:0;border-radius:var(--radius-inner,10px);font-weight:800;cursor:pointer}.prophet-submit:disabled{opacity:.55;cursor:wait}#prophetStatus{font-size:12px;line-height:1.6;color:var(--mocha)}.prophet-error{color:var(--down)!important}.prophet-result-head{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;margin:22px 0 12px}.prophet-result-head h2{font-size:19px!important;margin:0!important;border:0!important}.prophet-result-head small{font:11px/1.6 var(--font-num);color:var(--mocha)}.prophet-levels{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}.prophet-level{border:1px solid var(--grounds);border-radius:var(--radius-element,14px);padding:16px;background:var(--foam);min-width:0}.prophet-level small{display:block;font-size:11px;color:var(--mocha)}.prophet-level strong{display:block;margin:8px 0;font:850 25px var(--font-num);overflow-wrap:anywhere}.prophet-level.target strong{color:var(--up)}.prophet-level.stop strong{color:var(--down)}.prophet-level p{margin:0;font-size:11px;color:var(--mocha)}.prophet-state{padding:11px 13px;border-left:3px solid var(--caramel);background:color-mix(in srgb,var(--caramel) 10%,var(--foam));border-radius:8px;font-size:12px;line-height:1.6}.prophet-bearish{font-weight:850;border-left-width:4px;color:#b64034}.prophet-chart{margin:12px 0;border:1px solid var(--grounds);border-radius:var(--radius-element,14px);padding:8px}.prophet-chart svg{display:block;width:100%;height:auto}.prophet-legend{display:flex;gap:15px;flex-wrap:wrap;margin:10px 0;font-size:11px;color:var(--mocha)}.prophet-stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}.prophet-stats>div{padding:10px;background:color-mix(in srgb,var(--grounds) 22%,var(--foam));border-radius:8px}.prophet-stats small{display:block;font-size:10px;color:var(--mocha)}.prophet-stats b{display:block;margin-top:5px;font:700 14px var(--font-num)}.prophet-method{margin-top:20px;border-top:1px dashed var(--grounds);padding-top:14px}.prophet-method summary{font-size:12px;color:var(--caramel-2);cursor:pointer;font-weight:800}.prophet-method p{font-size:12px;line-height:1.8;color:var(--mocha)}@media(max-width:640px){.prophet-form{grid-template-columns:1fr 1fr;gap:12px}.prophet-form label:first-child{grid-column:1/-1}.prophet-levels{grid-template-columns:1fr}.prophet-level strong{font-size:27px}.prophet-stats{grid-template-columns:1fr 1fr}.prophet-head h1{font-size:23px}.prophet-submit{align-self:end;margin-bottom:2px}}
'''


JS = r'''
(function(){
 const form=document.getElementById('prophetForm');if(!form)return;
 const $=id=>document.getElementById(id),code=$('prophetCode'),lookback=$('prophetLookback'),horizon=$('prophetHorizon'),z=$('prophetZ'),entry=$('prophetEntry'),result=$('prophetResult'),status=$('prophetStatus'),button=$('prophetSubmit');
 const en=()=>typeof LANG!=='undefined'&&LANG==='en',L=(a,b)=>en()?b:a;
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const bi=(a,b)=>'<span class="q-zh"'+(en()?' style="display:none"':'')+'>'+a+'</span><span class="q-en"'+(en()?'':' style="display:none"')+'>'+b+'</span>';
 const money=v=>v==null?'—':Number(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}),pct=v=>v==null?'—':(v>=0?'+':'')+v.toFixed(2)+'%';
 let stocks=[],serial=0,controller=null;
 function invalidate(){serial++;if(controller)controller.abort();button.disabled=false;result.hidden=true;status.className='';status.textContent=L('參數已變更，請重新計算。','Parameters changed. Recalculate to update levels.');horizon.max=Math.min(60,Number(lookback.value)-10);}
 form.addEventListener('input',invalidate);
 form.querySelectorAll('[data-prophet-z]').forEach(b=>b.addEventListener('click',()=>{z.value=b.dataset.prophetZ;invalidate()}));
 function chart(d){
  const rows=d.history,W=760,H=275,A=62,B=24,T=20,D=28,levels=[d.take_profit,d.stop_loss,d.reference_price].filter(v=>v!=null),values=rows.map(r=>r[1]).concat(levels);
  let lo=Math.min(...values),hi=Math.max(...values),pad=Math.max((hi-lo)*.12,hi*.005);lo=Math.max(0,lo-pad);hi+=pad;
  const x=i=>A+i/Math.max(1,rows.length-1)*(W-A-B),y=v=>T+(hi-v)/(hi-lo)*(H-T-D);
  let grid='';for(let i=0;i<4;i++){const v=lo+(hi-lo)*i/3,yy=y(v);grid+=`<line x1="${A}" x2="${W-B}" y1="${yy}" y2="${yy}" stroke="var(--grounds)"/><text x="${A-8}" y="${yy+4}" text-anchor="end" font-size="10" fill="var(--mocha)">${money(v)}</text>`}
  const lines=[[d.take_profit,'var(--up)'],[d.stop_loss,'var(--down)'],[d.reference_price,'var(--mocha)']].filter(r=>r[0]!=null).map(r=>`<line x1="${A}" x2="${W-B}" y1="${y(r[0])}" y2="${y(r[0])}" stroke="${r[1]}" stroke-dasharray="6 4"/>`).join('');
  const points=rows.map((r,i)=>x(i)+','+y(r[1])).join(' '),dots=rows.map((r,i)=>`<circle cx="${x(i)}" cy="${y(r[1])}" r="5" fill="transparent"><title>${esc(r[0])}: ${money(r[1])}</title></circle>`).join('');
  return `<div class="prophet-chart"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${L('歷史收盤與停利停損線','Historical closes and exit levels')}">${grid}${lines}<polyline points="${points}" fill="none" stroke="var(--caramel-2)" stroke-width="2.5"/>${dots}<text x="${A}" y="${H-5}" font-size="10" fill="var(--mocha)">${rows[0][0]}</text><text x="${W-B}" y="${H-5}" text-anchor="end" font-size="10" fill="var(--mocha)">${rows.at(-1)[0]}</text></svg></div>`;
 }
 function render(d){
  const states={bearish:['空頭市場，暫時不適用先知不等式。','Bearish market: the prophet-inequality model is temporarily unsuitable.'],within_band:['最新收盤介於兩條界線之間。','Latest close is between the two levels.'],at_target:['最新收盤已達停利目標。','Latest close has reached the target.'],at_stop:['最新收盤已達停損線。','Latest close has reached the lower exit line.'],overlapping:['停利與停損線交錯，沒有有效持有區間；請檢視參考買入價與參數。','The levels overlap: there is no valid holding band. Review the reference price and parameters.'],invalid_stop:['停損公式未產生正價格，本次無有效停損線。','The lower-line formula did not produce a positive price.'],no_upside:['歷史窗口沒有正向漲幅，無法形成有效停利空間。','No positive upside was observed in the historical windows.']};
  const state=states[d.state]||states.within_band,meta=bi(esc(d.name),esc(d.name_en));
  let h=`<div class="prophet-result-head"><h2>${esc(d.code)} · ${meta}</h2><small>${bi('資料截至','Data through')} ${esc(d.as_of)} · ${esc(d.currency)}</small></div><div class="prophet-levels">`;
  for(const [cls,zh,english,v,sub] of [['reference','參考買入價','Reference price',d.reference_price,d.reference_basis==='entry'?bi('自行輸入', 'Entered price'):bi('最新收盤','Latest close')],['target','停利目標','Take-profit target',d.take_profit,pct(d.take_profit_pct)],['stop','停損線','Lower exit line',d.stop_loss,pct(d.stop_loss_pct)]])h+=`<div class="prophet-level ${cls}"><small>${bi(zh,english)}</small><strong>${money(v)}</strong><p>${sub}</p></div>`;
  h+=`</div><p class="prophet-state${d.state==='bearish'?' prophet-bearish':''}">${bi(...state)} ${bi('最新收盤','Latest close')} ${money(d.latest_close)}。</p>`;
  const age=Math.floor((Date.now()-new Date(d.as_of+'T00:00:00Z').getTime())/86400000);
  if(age>7)h+=`<p class="prophet-state">${bi('資料距今超過7個日曆天，請確認日期。','Data are more than seven calendar days old. Check the observation date.')}</p>`;
  if(d.largest_daily_move_pct>40)h+=`<p class="prophet-state">${bi('區間內有超過40%的單日變動，請檢視事件與還原資料口徑。','The sample contains a daily move above 40%. Review events and price adjustments.')}</p>`;
  h+=chart(d)+`<div class="prophet-legend"><span>${bi('實線：歷史收盤','Solid: historical closes')}</span><span style="color:var(--up)">${bi('虛線：停利','Dashed: target')}</span><span style="color:var(--down)">${bi('虛線：停損','Dashed: lower line')}</span></div><div class="prophet-stats">`;
  for(const [a,b,v] of [['回看均價','Mean close',money(d.mean)],['樣本標準差','Sample SD',money(d.stdev)],['先知期望最大漲幅（估計）','Estimated mean maximum upside',pct(d.expected_max_upside_pct)],['歷史窗口數','Historical windows',d.window_count]])h+=`<div><small>${bi(a,b)}</small><b>${v}</b></div>`;
  h+=`</div><p class="prophet-state">${bi('回看','Lookback')} ${d.parameters.lookback} · ${bi('持有','Horizon')} ${d.parameters.horizon} · z=${d.parameters.z} · ${bi('只使用截至上述日期的收盤資料。','Only closing observations through the stated date are used.')}</p>`;
  result.innerHTML=h;result.hidden=false;if(typeof applyLang==='function')applyLang();
 }
 async function submit(e){
  if(e)e.preventDefault();if(!form.reportValidity())return;
  const typed=code.value.trim().toUpperCase(),selected=stocks.find(s=>s.code.toUpperCase()===typed||s.name===code.value.trim()||s.name_en.toUpperCase()===typed);
  if(!selected){status.textContent=L('請從可用清單選擇股票代碼。','Choose a stock from the available list.');status.className='prophet-error';result.hidden=true;return;}
  code.value=selected.code;const ticket=++serial;if(controller)controller.abort();controller=new AbortController();button.disabled=true;result.hidden=true;status.className='';status.textContent=L('正在計算…','Calculating…');
  const params=new URLSearchParams({code:selected.code,lookback:lookback.value,horizon:horizon.value,z:z.value});if(entry.value)params.set('entry',entry.value);
  try{const response=await fetch('/api/prophet/levels?'+params,{headers:{'X-App-Token':APP_TOKEN},signal:controller.signal,cache:'no-store'});const d=await response.json();if(ticket!==serial)return;if(!response.ok)throw Error(d.error||L('計算失敗','Calculation failed'));render(d);status.textContent=L('計算完成；修改任何參數後請重新計算。','Calculated. Recalculate after changing any parameter.');}
  catch(error){if(ticket===serial&&error.name!=='AbortError'){status.className='prophet-error';status.textContent=error.message;}}
  finally{if(ticket===serial)button.disabled=false;}
 }
 form.addEventListener('submit',submit);
 (async()=>{try{const response=await fetch('/api/prophet/stocks',{headers:{'X-App-Token':APP_TOKEN},cache:'no-store'});if(!response.ok)throw Error(L('股票清單載入失敗，請重新整理。','Could not load stocks. Refresh the page.'));stocks=(await response.json()).stocks||[];if(!stocks.length)throw Error(L('股票背景資料尚未建立，請稍後再試。','Stock caches are not ready. Try again later.'));$('prophetStocks').innerHTML=stocks.map(s=>`<option value="${esc(s.code)}">${esc(s.name)} · ${esc(s.name_en)}</option>`).join('');const preferred=code.value.trim().toUpperCase()||new URLSearchParams(location.search).get('code')||'__DEFAULT_CODE__';code.value=(stocks.find(s=>s.code===preferred)||stocks[0]).code;await submit();}catch(error){status.className='prophet-error';status.textContent=error.message;}})();
})();
'''


def install_page(html, market):
    nav = '<a class="navitem" data-page="pprophet" href="/short-term"><i>⏱️</i><b>' + bi('短線觀點', 'Short-term View') + '</b><small>' + bi('先知不等式・停利停損', 'Prophet inequality · exit levels') + '</small></a>'
    html, count = re.subn(r'(<a class="navitem" data-page="p9"[^\n]*?</a>)', lambda m: m[1] + '\n  ' + nav, html, count=1)
    if count != 1 or '<div class="page" id="p8">' not in html:
        raise ValueError('planner page insertion markers missing')
    html = html.replace('<div class="page" id="p8">', component(market) + '\n<div class="page" id="p8">', 1)
    html = html.replace('</style>', CSS + '</style>', 1)
    return html.replace('</body>', '<script>' + JS.replace('__DEFAULT_CODE__', '2330' if market == 'tw' else 'AAPL') + '</script></body>', 1)
