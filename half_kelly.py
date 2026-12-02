"""Half-Kelly risk budget and unlevered stock-position conversion for both cafés."""
from decimal import Decimal, ROUND_FLOOR
import math


def _number(value, label, low, high):
    if isinstance(value, bool):
        raise ValueError(label + '格式不正確')
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(label + '格式不正確') from None
    if not math.isfinite(result) or not low <= result <= high:
        raise ValueError('%s須介於%s～%s' % (label, low, high))
    return result


def _money(value):
    return float(Decimal(str(value)).quantize(Decimal('.01'), rounding=ROUND_FLOOR))


def calculate(*, market, win_rate, average_win, average_loss, capital, price=None, max_position_pct=100):
    if market not in ('tw', 'us'):
        raise ValueError('不支援的市場')
    p = _number(win_rate, '勝率(%)', 0, 100) / 100
    win = _number(average_win, '平均獲利(%)', .0001, 10000) / 100
    loss = _number(average_loss, '平均虧損(%)', .0001, 100) / 100
    capital = _number(capital, '可用資金', .01, 1e12)
    cap = _number(max_position_pct, '投入上限(%)', 0, 100) / 100
    price = None if price in (None, '') else _number(price, '每股價格', .01, 1e9)
    pd, wd, ld, cd, capd = (Decimal(str(v)) for v in (p, win, loss, capital, cap))
    payoff = wd / ld
    full_risk = pd - (1 - pd) / payoff
    if abs(full_risk) < Decimal('1e-24'):
        full_risk = Decimal(0)
    half_risk = max(Decimal(0), full_risk / 2)
    theoretical_stock = half_risk / ld
    position_fraction = min(capd, theoretical_stock)
    budget = _money(cd * position_fraction)
    shares = int(Decimal(str(budget)) // Decimal(str(price))) if price is not None else None
    invested = _money(Decimal(shares) * Decimal(str(price))) if shares is not None else budget
    actual_risk = _money(Decimal(str(invested)) * ld)
    return {'market': market, 'currency': 'TWD' if market == 'tw' else 'USD',
            'inputs': {'win_rate': p * 100, 'average_win': win * 100, 'average_loss': loss * 100,
                       'capital': capital, 'price': price, 'max_position_pct': cap * 100},
            'payoff_ratio': float(payoff), 'expected_return_pct': float((pd * wd - (1 - pd) * ld) * 100),
            'full_kelly_risk_pct': float(full_risk * 100), 'half_kelly_risk_pct': float(half_risk * 100),
            'half_kelly_risk_budget': _money(cd * half_risk),
            'theoretical_stock_pct': float(theoretical_stock * 100),
            'applied_stock_pct': float(position_fraction * 100), 'position_budget': budget,
            'actual_stock_pct': float(Decimal(str(invested)) / cd * 100),
            'actual_risk_pct': float(Decimal(str(invested)) * ld / cd * 100),
            'invested_amount': invested, 'unused_cash': _money(cd - Decimal(str(invested))),
            'estimated_loss_amount': actual_risk, 'estimated_gain_amount': _money(Decimal(str(invested)) * wd),
            'shares': shares, 'board_lots': shares // 1000 if shares is not None and market == 'tw' else None,
            'odd_shares': shares % 1000 if shares is not None and market == 'tw' else None,
            'capped': theoretical_stock > capd + Decimal('1e-24'),
            'state': 'no_edge' if half_risk == 0 else 'below_one_share' if shares == 0 else 'positive_edge',
            'method': 'half_kelly_normalized_risk_then_partial_loss_stock_conversion_v1'}


def bi(zh, en):
    return '<span class="q-zh">%s</span><span class="q-en" style="display:none">%s</span>' % (zh, en)


def register(module, market):
    from flask import jsonify, request
    module.PAGE = install_page(module.PAGE, market)
    module.PAGE_ROUTES['half-kelly'] = {
        'page': 'pkelly', 'index': True,
        'zh': ('半凱利公式｜風險資金與股票部位試算', '輸入勝率、平均獲利虧損及可用資金，試算半凱利風險比例、股票投入金額與股數。'),
        'en': ('Half Kelly | Risk Budget and Stock Position Calculator', 'Calculate half-Kelly risk allocation, unlevered stock exposure and shares from your strategy statistics.')}
    module.PAGE_PATHS['pkelly'] = 'half-kelly'

    def endpoint():
        if not module._valid_app_token(request.headers.get('X-App-Token', '')):
            return jsonify(error='連線憑證已過期，請重新整理頁面', error_code='token_expired'), 403
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error='請提供有效的JSON參數', error_code='invalid_input'), 422
        try:
            result = calculate(market=market, win_rate=body.get('win_rate'), average_win=body.get('average_win'),
                               average_loss=body.get('average_loss'), capital=body.get('capital'),
                               price=body.get('price'), max_position_pct=body.get('max_position_pct', 100))
        except ValueError as exc:
            return jsonify(error=str(exc), error_code='invalid_input'), 422
        return jsonify(result)
    module.app.add_url_rule('/api/half-kelly', 'half_kelly', module.guard(endpoint) if market == 'tw' else endpoint, methods=['POST'])


def component(market):
    currency = 'TWD' if market == 'tw' else 'USD'
    labels = [
        ('win_rate', '勝率（%）', 'Win rate (%)', '55', '0', '100', True),
        ('average_win', '平均獲利幅度（%）', 'Average winning return (%)', '10', '.0001', '10000', True),
        ('average_loss', '平均虧損幅度（%）', 'Average losing return (%)', '5', '.0001', '100', True),
        ('capital', '可用資金（' + currency + '）', 'Available capital (' + currency + ')', '', '.01', '1000000000000', True),
        ('price', '每股價格（選填・' + currency + '）', 'Share price (optional, ' + currency + ')', '', '.01', '1000000000', False),
        ('max_position_pct', '股票投入上限（%）', 'Stock allocation cap (%)', '100', '0', '100', True),
    ]
    fields = ''.join('<label>' + bi(zh, en) + '<input id="kelly-' + key + '" name="' + key + '" type="number" step="any" min="' + low + '" max="' + high + '" value="' + value + '"' + (' required' if required else '') + '></label>' for key, zh, en, value, low, high, required in labels)
    return '<div class="page" id="pkelly"><section class="card kelly-panel"><div class="kelly-head"><small>POSITION SIZING</small><h1>' + bi('半凱利公式', 'Half Kelly') + '</h1><p>' + bi('現股交易試算：依半凱利換算股票部位，建議下單金額最高為可用資金的 100%，不考慮融資或槓桿。', 'Cash-only stock sizing: convert Half Kelly into stock exposure. The suggested order never exceeds 100% of available capital; no margin or leverage.') + '</p></div><p class="kelly-note">' + bi('勝率與盈虧幅度為示範值。請填入你同一策略、同一持有期間，扣除成本後的交易統計；本頁不會從先知不等式假設勝率。', 'Win rate and returns start with illustrative values. Replace them with consistent, after-cost statistics for your strategy and holding period. No win rate is inferred from the prophet model.') + '</p><form id="kellyForm" class="kelly-form">' + fields + '<button class="btn kelly-submit" id="kellySubmit" type="submit">' + bi('計算半凱利', 'Calculate Half Kelly') + '</button></form><p id="kellyStatus" role="status" aria-live="polite">' + bi('輸入資金後開始試算。', 'Enter your capital to calculate.') + '</p><div id="kellyResult" hidden></div><details class="kelly-method"><summary>' + bi('公式、部位換算與資料說明', 'Formula, position conversion and inputs') + '</summary><p>b＝' + bi('平均獲利幅度／平均虧損幅度；p＝勝率÷100。', 'average win / average loss; p = win rate / 100.') + '</p><p>' + bi('全凱利風險比例', 'Full-Kelly risk fraction') + '＝p − (1 − p)／b<br>' + bi('半凱利風險比例', 'Half-Kelly risk fraction') + '＝max(0, ' + bi('全凱利風險比例', 'full-Kelly risk fraction') + ' ÷ 2)</p><p>' + bi('股票部位比例＝半凱利風險比例÷（平均虧損幅度÷100），再套用股票投入上限。', 'Stock exposure = half-Kelly risk fraction / (average loss % / 100), limited by your stock allocation cap.') + '</p><p>' + bi('風險比例是將每次虧損規一化為1單位後的資金比例，不能直接當成股票投入比例。股票不是每次虧損整筆本金，所以另外顯示部位換算。投入上限最高100%，不計算借款投入。全凱利與半凱利風險比例都是理論值，並非建議下單比例；實際投入比例以整股取整後金額計算（未填股價時為部位預算）。', 'The risk fraction normalizes each loss to one unit; it is not the stock exposure fraction. Since a stock trade normally loses only part of its invested capital, exposure is calculated separately. The cap is at most 100%, without borrowing. Full and Half Kelly risk fractions are theoretical, not order allocation fractions. Actual allocation uses the whole-share amount, or the position budget if no share price is given.') + '</p><p>' + bi('有每股價格時向下取整股；台股另顯示張數與零股，1張＝1000股。金額不足1股則顯示0股；股數換算不含下單手續費與稅費。', 'With a share price, quantities round down to whole shares. Taiwan additionally shows 1,000-share board lots and odd shares. Insufficient funds result in zero shares; share sizing excludes order fees and taxes.') + '</p><p>' + bi('這是固定兩種盈虧結果的近似模型；交易結果不一定等於平均值，半凱利不保證獲利。輸入只用於當次試算，不寫入帳戶或交易紀錄。', 'This approximates a fixed two-outcome model; actual outcomes can differ from averages, and Half Kelly does not guarantee profit. Inputs are used for this calculation only, without account or trade-record writes.') + '</p><p><a href="https://www.edwardothorp.com/wp-content/uploads/2016/11/TheKellyCriterionAndTheStockMarket.pdf" target="_blank" rel="noopener noreferrer">Edward O. Thorp · The Kelly Criterion and the Stock Market</a></p></details></section></div>'


CSS = '''
.kelly-panel{max-width:1100px!important;margin:0 auto!important}.kelly-head small{font:700 11px var(--font-num);letter-spacing:.13em;color:var(--caramel-2)}.kelly-head h1{font:850 27px/1.4 var(--font-head);margin:9px 0;color:var(--espresso)}.kelly-head p,.kelly-note{font-size:12px;line-height:1.7;color:var(--mocha)}.kelly-form{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin:22px 0 12px}.kelly-form label{display:flex;flex-direction:column;gap:7px;font-size:12px;font-weight:750;color:var(--espresso);min-width:0}.kelly-form input{box-sizing:border-box;width:100%;min-width:0;padding:11px 12px;border:1px solid var(--grounds);border-radius:var(--radius-inner,10px);background:var(--foam);color:var(--espresso);font:15px var(--font-num)}.kelly-submit{min-height:44px;background:var(--espresso)!important;color:var(--foam)!important;border:0;border-radius:var(--radius-inner,10px);font-weight:800;cursor:pointer}.kelly-submit:disabled{opacity:.55;cursor:wait}#kellyStatus{font-size:12px;line-height:1.6;color:var(--mocha)}.kelly-error{color:var(--down)!important}.kelly-values{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:18px 0}.kelly-value{border:1px solid var(--grounds);border-radius:var(--radius-element,14px);padding:16px;background:var(--foam);min-width:0}.kelly-value small{display:block;font-size:11px;color:var(--mocha)}.kelly-value strong{display:block;margin:8px 0;font:850 25px var(--font-num);overflow-wrap:anywhere}.kelly-value p{margin:0;font-size:11px;line-height:1.6;color:var(--mocha)}.kelly-message{padding:12px 14px;border-left:3px solid var(--caramel);background:color-mix(in srgb,var(--caramel) 10%,var(--foam));border-radius:8px;font-size:12px;line-height:1.7}.kelly-stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}.kelly-stats>div{padding:11px;background:color-mix(in srgb,var(--grounds) 22%,var(--foam));border-radius:8px}.kelly-stats small{display:block;color:var(--mocha);font-size:10px}.kelly-stats b{display:block;margin-top:6px;font:700 14px var(--font-num)}.kelly-value.kelly-primary{grid-column:1/-1;border-color:var(--caramel-2)}.kelly-primary strong{font-size:clamp(25px,4vw,36px)}.kelly-allocation{height:10px;background:var(--grounds);border-radius:8px;overflow:hidden;margin:12px 0 7px}.kelly-allocation>div{height:100%;background:var(--espresso)}.kelly-values .kelly-primary p{margin-top:5px}.kelly-advanced .kelly-stats{margin-top:12px}.kelly-method{margin-top:20px;border-top:1px dashed var(--grounds);padding-top:14px}.kelly-method summary{cursor:pointer;color:var(--caramel-2);font-size:12px;font-weight:800}.kelly-method p{font-size:12px;line-height:1.8;color:var(--mocha)}.kelly-method a{color:var(--caramel-2)}@media(max-width:640px){.kelly-form{grid-template-columns:1fr 1fr}.kelly-values{grid-template-columns:1fr}.kelly-stats{grid-template-columns:1fr 1fr}.kelly-head h1{font-size:23px}.kelly-submit{grid-column:1/-1}}
'''

JS = r'''
(function(){
 const form=document.getElementById('kellyForm');if(!form)return;
 const $=id=>document.getElementById(id),result=$('kellyResult'),status=$('kellyStatus'),button=$('kellySubmit');
 const en=()=>typeof LANG!=='undefined'&&LANG==='en',L=(a,b)=>en()?b:a;
 const bi=(a,b)=>'<span class="q-zh"'+(en()?' style="display:none"':'')+'>'+a+'</span><span class="q-en"'+(en()?'':' style="display:none"')+'>'+b+'</span>';
 const fmt=v=>Number(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}),pct=v=>fmt(v)+'%';
 let serial=0,controller=null;
 form.addEventListener('input',()=>{serial++;if(controller)controller.abort();button.disabled=false;result.hidden=true;status.className='';status.textContent=L('參數已變更，請重新計算。','Parameters changed. Recalculate to update the result.');});
 function render(d){
  const amount=fmt(d.invested_amount)+' '+d.currency;
  const actualPct=d.actual_stock_pct, riskPct=d.actual_risk_pct;
  const shareNote=d.shares==null?bi('未填每股價格，顯示部位預算；填入股價後可計算整股下單金額。','No share price entered: showing the position budget. Enter a price for a whole-share order amount.'):bi('可買入','Whole shares:')+' '+d.shares.toLocaleString('en-US')+' '+bi('股','shares')+(d.market==='tw'?' · '+bi(d.board_lots+'張＋'+d.odd_shares+'股',d.board_lots+' board lots + '+d.odd_shares+' odd shares'):'');
  let h='<div class="kelly-values"><div class="kelly-value kelly-primary"><small>'+bi('建議下單金額','Suggested order amount')+'</small><strong>'+amount+'</strong><p>'+shareNote+'</p><p>'+bi('未扣下單手續費與稅費；請預留交易費用。','Before order fees and taxes; reserve funds for trading costs.')+'</p><div class="kelly-allocation" aria-hidden="true"><div style="width:'+Math.max(0,Math.min(100,actualPct))+'%"></div></div><p>'+bi('建議資金投入比例','Suggested capital allocation')+' <b>'+pct(actualPct)+'</b></p></div></div>';
  if(d.state==='no_edge')h+='<p class="kelly-message">'+bi('輸入統計沒有正期望優勢，半凱利風險比例與投入金額均為0。','These inputs have no positive edge. The Half-Kelly risk fraction and allocation are zero.')+'</p>';
  else if(d.applied_stock_pct===0)h+='<p class="kelly-message">'+bi('股票投入上限為0，本次不建議下單。','The stock allocation cap is zero; no order is suggested.')+'</p>';
  else if(d.state==='below_one_share')h+='<p class="kelly-message">'+bi('本次部位預算不足買進1股，建議下單金額為0。','This position budget cannot buy one share; the suggested order amount is zero.')+'</p>';
  if(d.capped)h+='<p class="kelly-message">'+bi('理論股票部位超過設定上限，已自動限制為','Theoretical stock exposure exceeds your cap and is limited to')+' '+pct(d.applied_stock_pct)+'。'+bi('本計算器最高投入100%，不考慮融資或槓桿。','This calculator permits at most 100% allocation, without margin or leverage.')+'</p>';
  const stats=items=>'<div class="kelly-stats">'+items.map(([zh,english,value])=>'<div><small>'+bi(zh,english)+'</small><b>'+value+'</b></div>').join('')+'</div>';
  h+=stats([['剩餘現金（未扣費用）','Remaining cash (before fees)',fmt(d.unused_cash)+' '+d.currency],['平均虧損情境估計損失','Estimated loss at average losing return',fmt(d.estimated_loss_amount)+' '+d.currency],['實際部位估計風險比例','Estimated risk of actual allocation',pct(riskPct)]]);
  h+='<p class="kelly-note">'+bi('平均虧損不是最大可能虧損；跳空或其他市場情況可能造成更大損失。','Average loss is not the maximum possible loss; gaps and other market conditions can lead to larger losses.')+'</p>';
  h+='<details class="kelly-method kelly-advanced"><summary>'+bi('進階計算資訊（理論值，非下單建議）','Advanced calculation details (theoretical, not order advice)')+'</summary>';
  h+=stats([['全凱利理論風險比例','Full-Kelly theoretical risk fraction',pct(d.full_kelly_risk_pct)],['半凱利理論風險比例','Half-Kelly theoretical risk fraction',pct(d.half_kelly_risk_pct)],['半凱利理論風險資金','Half-Kelly theoretical risk budget',fmt(d.half_kelly_risk_budget)+' '+d.currency],['理論股票部位（未設上限）','Theoretical stock exposure (uncapped)',pct(d.theoretical_stock_pct)],['部位預算（整股取整前）','Position budget (before share rounding)',fmt(d.position_budget)+' '+d.currency],['盈虧比 b','Payoff ratio b',fmt(d.payoff_ratio)+'x'],['股票部位期望報酬率','Expected return on stock exposure',pct(d.expected_return_pct)]]);
  h+='</details>';result.innerHTML=h;result.hidden=false;if(typeof applyLang==='function')applyLang();
 }
 form.addEventListener('submit',async event=>{
  event.preventDefault();if(!form.reportValidity())return;
  const ticket=++serial;if(controller)controller.abort();controller=new AbortController();button.disabled=true;result.hidden=true;status.className='';status.textContent=L('正在計算…','Calculating…');
  const values={};for(const key of ['win_rate','average_win','average_loss','capital','max_position_pct'])values[key]=$('kelly-'+key).value;
  const price=$('kelly-price').value;if(price)values.price=price;
  try{const response=await fetch('/api/half-kelly',{method:'POST',headers:{'Content-Type':'application/json','X-App-Token':APP_TOKEN},body:JSON.stringify(values),signal:controller.signal,cache:'no-store'});const d=await response.json();if(ticket!==serial)return;if(!response.ok)throw Error(d.error||L('計算失敗','Calculation failed'));render(d);status.textContent=L('計算完成；建議下單金額不超過可用資金或設定上限。','Calculated. The suggested order does not exceed available capital or the configured cap.');}
  catch(error){if(ticket===serial&&error.name!=='AbortError'){status.className='kelly-error';status.textContent=error.message;}}
  finally{if(ticket===serial)button.disabled=false;}
 });
})();
'''


def install_page(html, market):
    nav = '<a class="navitem" data-page="pkelly" href="/half-kelly"><i>⚖️</i><b>' + bi('半凱利公式', 'Half Kelly') + '</b><small>' + bi('勝率・盈虧比・部位試算', 'Win rate · payoff · sizing') + '</small></a>'
    marker = '<div class="page" id="p8">'
    if marker not in html or 'data-page="pprophet"' not in html:
        raise ValueError('half-Kelly insertion markers missing')
    import re
    html = re.sub(r'(<a class="navitem" data-page="pprophet"[^\n]*?</a>)', lambda m: m[1] + '\n  ' + nav, html, count=1)
    html = html.replace(marker, component(market) + '\n' + marker, 1)
    html = html.replace('</style>', CSS + '</style>', 1)
    return html.replace('</body>', '<script>' + JS + '</script></body>', 1)
