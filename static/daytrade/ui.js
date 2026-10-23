/* 當沖模擬器｜介面：對話框、觀察清單、下單匣、持倉、帳戶、新聞、K 線、報告、設定畫面、教學、主迴圈 */
'use strict';
/* ---------- dialogs ---------- */
let dlgCtx=null;
function openDlg(title,body,acts,ctx){$('dlgTitle').textContent=title;$('dlgBody').innerHTML=body;$('dlgActs').innerHTML=acts;dlgCtx=ctx;$('dlg').hidden=false;S.dlgWasRunning=S.running;S.running=false;const f=$('dlgBody').querySelector('input');f&&f.focus({preventScroll:true})}
function closeDlg(){$('dlg').hidden=true;dlgCtx=null;if(S.dlgWasRunning){S.running=true;S.dlgWasRunning=false}render()}
function openMod(o){
  const I=S.instMap[o.inst],mk=S.mk;
  if(o.odd)return toast('盤中零股不能改價改量，請刪單後重新委託','bad');
  openDlg(`改單 ${o.no}`,`<p class="su-sub" style="margin:0 0 10px">${I.name}・${o.side==='B'?'買進':'賣出'}・已成交 ${fq(o.filled)}／原始 ${fq(o.qty0)} ${mk.unit}</p>
    <div class="dlg-row"><label class="su-field"><span>委託價</span><input id="dlgPx" type="number" step="${mk.tick(I,o.price)}" value="${fp(o.price,I)}"></label>
    <label class="su-field"><span>剩餘${mk.unit}數（只能減量）</span><input id="dlgQty" type="number" min="${mk.min}" max="${o.qty}" step="${mk.step}" value="${o.qty}"></label></div>
    <p class="sltp-hint" style="margin-top:8px">改價後若已可成交，會立刻撮合；延緩撮合或收盤集合競價期間則等撮合時一起處理。</p>`,
    `<button class="btn-main" data-d="modok">確認改單</button><button class="ghost" data-d="modcancel">刪單</button><button class="ghost" data-d="close">取消</button>`,{kind:'mod',o});
}
function applyMod(){
  const o=dlgCtx.o,I=S.instMap[o.inst],mk=S.mk,D=I.ser;if(!S.orders.includes(o)){toast('這筆委託已成交或失效','bad');closeDlg();return}
  let px=mk.snap(I,parseFloat($('dlgPx').value)),q=rq(parseFloat($('dlgQty').value));
  if(!(px>0))return toast('請輸入委託價','bad');
  if(D.up!=null&&(px>D.up||px<D.dn))return toast(`價格須介於跌停 ${fp(D.dn,I)} 與漲停 ${fp(D.up,I)} 之間`,'bad');
  if(!(q>=mk.min))return toast('數量太小','bad');
  if(q>o.qty+1e-9)return toast('改量只能減少，要加量請另外下單','bad');
  const chg=[];if(Math.abs(px-o.price)>1e-12){o.price=px;o.mkt=false;chg.push(`改價 ${fp(px,I)}`)}
  if(q<o.qty-1e-9){o.qty0=rq(o.filled+q);o.qty=q;chg.push(`減量為 ${fq(q)}`)}
  if(chg.length){o.note=(o.note.includes('已改')?o.note:o.note+'・已改單');S.listDirty=true;toast(`委託回報 ${o.no}：改單成功（${chg.join('、')}）`);if(!halted(I)&&!inAuction())tryMatch(o)}
  closeDlg();
}
function openOco(I){
  const mk=S.mk,q=qtyOf(I);if(!q)return toast('這檔目前沒有部位','bad');
  const m=mark(I),unit=mk.id==='fx'?'pips':mk.id==='fut'?'點':'檔',P=S.pos[I.id];
  const cur=S.conds.filter(c=>c.status==='armed'&&c.inst===I.id&&c.reduce);
  const val=k=>{const c=cur.find(x=>x.role===k);return c?fp(k==='trail'?c.n:c.trig,I):''};
  const tpV=mk.id==='fx'&&P.tp!=null?fp(P.tp,I):val('tp'),slV=mk.id==='fx'&&P.sl!=null?fp(P.sl,I):val('sl');
  openDlg(`${I.name} 停損停利`,`<p class="su-sub" style="margin:0 0 10px">${q>0?'多':'空'}單 ${fq(q)} ${mk.unit}・均價 ${fpx(P.avg,I)}・現價 ${fp(m,I)}。停利與停損互為二擇一（OCO），一邊觸發另一邊自動取消。</p>
    <div class="dlg-row"><label class="su-field"><span>停利價（${q>0?'高於':'低於'}現價）</span><input id="dlgTp" type="number" step="${mk.tick(I,m)}" value="${tpV}" placeholder="不設"></label>
    <label class="su-field"><span>停損價（${q>0?'低於':'高於'}現價）</span><input id="dlgSl" type="number" step="${mk.tick(I,m)}" value="${slV}" placeholder="不設"></label></div>
    <label class="su-field" style="margin-top:8px"><span>移動停損：從最有利價回檔多少${unit}就出場</span><input id="dlgTrail" type="number" min="1" step="1" value="${val('trail')}" placeholder="不設"></label>
    <p class="sltp-hint" style="margin-top:8px">${mk.id==='fx'?'停利停損以可平倉價（多單看買價、空單看賣價）觸發。':'停利觸價後送限價單、停損觸價後送市價單，都以成交價判斷。'}跳空、延緩撮合或流動性消失時，停損成交價可能比設定差很多。</p>`,
    `<button class="btn-main" data-d="ocook">設定</button><button class="ghost" data-d="ococlear">全部取消</button><button class="ghost" data-d="close">關閉</button>`,{kind:'oco',I});
}
function applyOco(clear){
  const I=dlgCtx.I,mk=S.mk,q=qtyOf(I),m=mark(I),P=S.pos[I.id];
  for(const c of S.conds)if(c.status==='armed'&&c.inst===I.id&&c.reduce){c.status='cancelled';c.reason='重新設定停損停利'}
  if(mk.id==='fx'){P.sl=null;P.tp=null}
  S.listDirty=true;
  if(clear||!q){toast(`${I.name} 的停損停利已全部取消`);closeDlg();return}
  const tp=parseFloat($('dlgTp').value),sl=parseFloat($('dlgSl').value),n=parseInt($('dlgTrail').value,10);
  const long=q>0,side=long?'S':'B',grp='G'+(oid++),done=[];
  if(!isNaN(tp)){const v=mk.snap(I,tp);if(long?v<=m:v>=m)return toast(`停利價要${long?'高於':'低於'}現價 ${fp(m,I)}`,'bad');
    if(mk.id==='fx')P.tp=v;else addCond(I,{side,qty:Math.abs(q),kind:'TOUCH',trig:v,dir:long?'>=':'<=',then:{type:'LMT',price:v},label:'停利',role:'tp',reduce:true,group:grp});done.push(`停利 ${fp(v,I)}`)}
  if(!isNaN(sl)){const v=mk.snap(I,sl);if(long?v>=m:v<=m)return toast(`停損價要${long?'低於':'高於'}現價 ${fp(m,I)}`,'bad');
    if(mk.id==='fx')P.sl=v;else addCond(I,{side,qty:Math.abs(q),kind:'TOUCH',trig:v,dir:long?'<=':'>=',then:{type:'MKT'},label:'停損',role:'sl',reduce:true,group:grp});done.push(`停損 ${fp(v,I)}`)}
  if(n>0){let d=0,p=m;for(let k=0;k<n;k++){const p2=long?mk.dn(I,p):mk.up(I,p);d+=Math.abs(p2-p);p=p2}
    addCond(I,{side,qty:Math.abs(q),kind:'TRAIL',dist:d,n,ext:m,trig:long?m-d:m+d,dir:long?'<=':'>=',then:{type:'MKT'},label:'移動停損',role:'trail',reduce:true,group:grp});done.push(`移動停損 ${n} ${mk.id==='fx'?'pips':mk.id==='fut'?'點':'檔'}`)}
  toast(done.length?`${I.name} 已設定：${done.join('、')}`:'沒有設定任何條件');closeDlg();
}
$('dlg').addEventListener('click',e=>{
  if(e.target===$('dlg')){closeDlg();return}
  const d=e.target.closest('[data-d]')?.dataset.d;if(!d)return;
  if(d==='close')closeDlg();
  else if(d==='modok')applyMod();
  else if(d==='modcancel'){const o=dlgCtx.o;if(S.orders.includes(o)){ordClose(o,'cancelled','使用者刪單');toast(`委託回報 ${o.no}：刪單成功`)}closeDlg()}
  else if(d==='ocook')applyOco(false);
  else if(d==='ococlear')applyOco(true);
});

/* ---------- build per-day UI ---------- */
const wRows={};
const WF={q:'',f:'all',sort:'grp'};
const favs=()=>store.fav||(store.fav=[]);
function buildWatch(){
  const mk=S.mk,many=S.inst.length>8;
  const groups=[...new Set(S.inst.map(I=>I.grp))];
  if(!many){WF.q='';WF.f='all';WF.sort='grp'}
  if(WF.f!=='all'&&WF.f!=='fav'&&!groups.includes(WF.f))WF.f='all';
  $('watch').innerHTML=(many?`<div class="w-tools">
      <input id="wSearch" type="search" placeholder="搜尋名稱或代號" value="${WF.q}" aria-label="搜尋股票">
      <select id="wSort" aria-label="排序"><option value="grp">依產業</option><option value="up">漲幅</option><option value="dn">跌幅</option><option value="vol">成交量</option></select>
      <div class="w-filt" id="wFilt">${[['all','全部'],['fav','★ 自選'],...groups.map(g=>[g,g])].map(([v,t])=>`<button type="button" data-f="${v}" aria-pressed="${WF.f===v}">${t}</button>`).join('')}</div>
    </div>`:'')+
    `<div class="w-head"><span>商品</span><span>${mk.id==='fx'?'中價':'成交'}</span><span>漲跌%</span></div><div class="w-list" id="wList">`+
    groups.map(g=>`<div class="w-grp" data-g="${g}">${g}</div>`).join('')+
    S.inst.map(I=>`<div class="w-item" data-id="${I.id}" data-g="${I.grp}"><button class="w-row" data-id="${I.id}" type="button"><span class="w-n"><b>${I.name}</b><small>${I.code}${I.tag?` · ${I.tag}`:''}</small></span><span class="w-p num"></span><span class="w-c num"></span><span class="w-pos"></span></button>${many?`<button class="w-star" type="button" data-star="${I.id}" aria-label="加入自選"></button>`:''}</div>`).join('')+`</div>`;
  if(many)$('wSort').value=WF.sort;
  for(const k in wRows)delete wRows[k];
  for(const el of $('watch').querySelectorAll('.w-item'))wRows[el.dataset.id]={item:el,el:el.querySelector('.w-row'),p:el.querySelector('.w-p'),c:el.querySelector('.w-c'),pos:el.querySelector('.w-pos'),star:el.querySelector('.w-star')};
  $('watchSub').textContent=mk.id==='stock'?`${isReal()?groups.length:SECTORS.length} 大產業・${S.inst.length} 檔`:mk.id==='fut'?'指數與類股期貨':'主要貨幣對';
  applyWatch();
}
let wSortTick=-1;
function applyWatch(){
  const list=$('wList');if(!list)return;
  const q=WF.q.trim().toLowerCase(),fv=favs();
  const vis=I=>(WF.f==='all'||(WF.f==='fav'?fv.includes(I.id):I.grp===WF.f))&&(!q||I.name.toLowerCase().includes(q)||I.code.toLowerCase().includes(q));
  const items=S.inst.filter(vis);
  const metric=I=>{const D=I.ser,p=mark(I);return WF.sort==='vol'?D.cumVol:(p-D.ref)/D.ref};
  const frag=document.createDocumentFragment();
  if(WF.sort==='grp'){
    for(const g of [...new Set(S.inst.map(I=>I.grp))]){const its=items.filter(I=>I.grp===g);if(!its.length)continue;frag.appendChild([...list.querySelectorAll('.w-grp')].find(x=>x.dataset.g===g));for(const I of its)frag.appendChild(wRows[I.id].item)}
  }else{
    const sorted=[...items].sort((a,b)=>WF.sort==='dn'?metric(a)-metric(b):metric(b)-metric(a));
    for(const I of sorted)frag.appendChild(wRows[I.id].item);
  }
  for(const el of list.children)el.hidden=true;
  for(const el of frag.children)el.hidden=false;
  list.prepend(frag);
  let empty=list.querySelector('.w-empty');
  if(!items.length){if(!empty){empty=document.createElement('div');empty.className='empty w-empty';list.prepend(empty)}empty.hidden=false;empty.textContent=WF.f==='fav'&&!q?'還沒有自選股。點股票名稱左邊的星號加入。':'找不到符合的股票。'}else if(empty)empty.hidden=true;
  for(const f of $('watch').querySelectorAll('#wFilt button'))f.setAttribute('aria-pressed',f.dataset.f===WF.f);
}
function stepper(id,label){return `<div class="stepper"><button type="button" data-act="${id}-" aria-label="減少${label}">−</button><input id="f_${id}" inputmode="decimal" aria-label="${label}"><button type="button" data-act="${id}+" aria-label="增加${label}">＋</button></div>`}
function segHTML(g,items,cls=''){return `<div class="seg ${cls}" data-g="${g}">${items.map(([v,t])=>`<button type="button" data-v="${v}">${t}</button>`).join('')}</div>`}
function buildTicket(){
  const mk=S.mk,I=sel();let h='';
  const qty=`<div><div class="lbl"><span>${mk.unit}數</span><span>${mk.unitNote}</span></div>${stepper('lot',mk.unit+'數')}<div class="qchips">${mk.chips.map(c=>`<button type="button" data-q="${c}">${c}</button>`).join('')}</div></div>`;
  const acts=`<div class="sub-actions"><button class="ghost" type="button" data-act="flat">平倉這檔</button><button class="ghost" type="button" data-act="rev">反手</button></div>`;
  if(mk.id==='fx'){
    h=`${segHTML('type',[['MKT','市價成交'],['LMT','限價掛單'],['STP','停損掛單']])}
      <div id="fTrigWrap"><div class="lbl"><span>觸發價</span><span id="trigLbl"></span></div>${stepper('trig','觸發價')}<div class="sltp-hint" id="trigHint"></div></div>
      <div id="fPxWrap"><div class="lbl"><span>掛單價格</span><span id="tickLbl"></span></div>${stepper('px','價格')}</div>
      ${qty}
      <div class="sltp"><label class="su-field"><span>停損 SL</span><input id="f_sl" inputmode="decimal" placeholder="不設"></label><label class="su-field"><span>停利 TP</span><input id="f_tp" inputmode="decimal" placeholder="不設"></label></div>
      <div class="sltp-hint" id="sltpHint"></div>
      <dl class="preview" id="preview"></dl>
      <div class="fx-btns"><button class="fx-sell" type="button" data-act="sell"><small id="fxSellL">賣出 SELL</small><b id="fxBid">—</b></button><span class="fx-spr num" id="fxSpr"></span><button class="fx-buy" type="button" data-act="buy"><small id="fxBuyL">買進 BUY</small><b id="fxAsk">—</b></button></div>
      ${acts}
      <button class="ghost tut-btn" type="button" data-act="tut">新手教學：一手與倍率怎麼算</button>`;
  }else{
    const types=mk.id==='fut'?[['LMT','限價'],['MKT','市價'],['MWP','範圍'],['STP','觸價']]:[['LMT','限價'],['MKT','市價'],['STP','觸價']];
    const qp=mk.id==='stock'?[['dn','跌停','d'],['ref','平盤',''],['last','現價',''],['up','漲停','u']]:[['dn','跌停','d'],['last','現價',''],['up','漲停','u']];
    const odd=mk.id==='stock'&&S.form.lt==='O';
    const qtyBox=odd?`<div><div class="lbl"><span>股數</span><span>1～999 股</span></div>${stepper('lot','股數')}<div class="qchips">${[1,10,50,100,500].map(c=>`<button type="button" data-q="${c}">${c}</button>`).join('')}</div></div>`:qty;
    h=`${mk.id==='stock'?segHTML('lt',[['R','整股（張）'],['O','零股（股）']],'sm'):''}
      ${segHTML('side',[['B','買進'],['S','賣出']])}
      ${odd?`<div class="ord-row"><span class="dt-chip">盤中零股</span><span class="su-sub">不能當沖・限價 ROD・09:10 起每 5 秒撮合</span></div>`:mk.id==='stock'?`<div class="ord-row">${isSwing()?'<span class="dt-chip">現股波段</span><span class="su-sub">可留倉・不能槓桿・不能先賣後買</span>':'<span class="dt-chip">現股當沖</span><span class="su-sub">先賣後買須於收盤前回補</span>'}</div>`:`<div class="ord-row"><span class="lbl-i">開平倉</span>${segHTML('oc',[['AUTO','自動'],['OPEN','新倉'],['CLOSE','平倉']],'sm')}</div>`}
      <div class="ord-row"><span class="lbl-i">委託</span>${segHTML('type',types,'sm')}</div>
      <div class="ord-row" id="tifRow"><span class="lbl-i">條件</span>${segHTML('tif',[['ROD','ROD'],['IOC','IOC'],['FOK','FOK']],'sm')}</div>
      <div id="fTrigWrap"><div class="lbl"><span>觸發價</span><span id="trigLbl"></span></div>${stepper('trig','觸發價')}
        <div class="ord-row" style="margin-top:6px"><span class="lbl-i">觸發後</span>${segHTML('then',[['MKT','市價'],['LMT','限價']],'sm')}</div>
        <div class="sltp-hint" id="trigHint"></div></div>
      <div id="fPxWrap"><div class="lbl"><span>價格</span><span id="tickLbl"></span></div>${stepper('px','價格')}<div class="qp">${qp.map(([k,t,c])=>`<button type="button" class="${c}" data-qp="${k}">${t}</button>`).join('')}</div></div>
      ${typeof qtyBox!=='undefined'?qtyBox:qty}
      <dl class="preview" id="preview"></dl>
      <button class="submit b" type="button" data-act="submit" id="btnSubmit">買進</button>
      ${acts}
      <div class="kbd-hint"><kbd>B</kbd> 市價買 · <kbd>S</kbd> 市價賣 · <kbd>F</kbd> 平倉 · <kbd>Space</kbd> 暫停</div>`;
  }
  $('ticket').innerHTML=h;
}

/* ---------- rendering ---------- */
function syncMarketUI(){
  const mk=S.mk;
  $('mktName').textContent=mk.tab;$('mktSub').textContent=mk.sub;
  $('ladUnit').textContent=mk.unit+'數';
  const z=$('cZone');
  if(mk.auction!=null){z.hidden=false;z.style.left=(mk.auction/mk.N*100)+'%';z.style.width=((mk.N-mk.auction)/mk.N*100)+'%'}
  else{const e=S.news.find(n=>n.sched);if(e){z.hidden=false;z.style.left=(e.i/mk.N*100)+'%';z.style.width='.6%'}else z.hidden=true}
  $('foot').textContent=mk.id==='stock'
    ?'價格隨機生成，標的皆為虛構，你的委託不會影響價格。手續費 0.1425%（可打折，無條件捨去，有最低收費）、現股當沖證交稅 0.15%（減半優惠至 2027 年底，賣出時收取）。漲跌幅 10%、升降單位依股價級距；13:25–13:30 收盤集合競價，委託於 13:30 一次撮合。下單只檢查當沖額度，不檢查本金。ROD 當日有效、IOC 立即成交否則取消、FOK 立即全部成交否則取消。'
    :mk.id==='fut'
    ?'指數隨機生成。原始／維持保證金採期交所 2026/8/12 公告：大台 701,000／538,000、小台 175,250／134,500、微台 35,050／26,900、電子期 978,000／750,000、金融期 158,000／122,000，實際以期交所與期貨商為準；當沖減收 50% 原始保證金。期交稅十萬分之二（買賣各收），手續費為示意值。風險指標＝權益數 ÷ 所需保證金，低於 25% 代沖銷。市價單只能 IOC／FOK；範圍市價以現價上下約 0.3% 為保護價。交易時段 08:45–13:45（不含夜盤）。'
    :`報價隨機生成，不代表真實匯價。帳戶以新台幣計價；USD/TWD 直接以報價結算，其他貨幣對以 USD/TWD 固定 ${USDTWD} 換算（示意）。1 手＝100,000 基礎貨幣，成本內含在點差中，不計隔夜利息。保證金水平＝淨值 ÷ 已用保證金，低於 100% 追繳警示、低於 50% 強制平倉。停損停利以可平倉價（多單看買價、空單看賣價）觸發，跳空時成交價可能比設定更差。20:30 美國 CPI 公布時點差會瞬間擴大。`;
  if(isSwing())$('foot').textContent='波段投資：股價取自真實日K，盤中走勢由日K合成（不是當時的逐筆成交）。只能用自有資金買進現股，不能槓桿或先賣後買；持股可留倉，隔天接續。手續費 0.1425%（可打折，有最低收費），賣出證交稅 0.3%（模擬中同日買賣也以 0.3% 計）。委託於 13:25–13:30 收盤集合競價，13:30 一次撮合；不模擬 T+2 交割與除權息。';
  else if(isReal())$('foot').textContent=$('foot').textContent.replace('價格隨機生成，標的皆為虛構，','股價取自真實日K，盤中走勢由日K合成（不是當時的逐筆成交），'+(S.mk.realDay?`模擬交易日 ${S.mk.realDay}；`:'')+'真實市場不一定每檔都能當沖，本模擬不檢查資格。');
  setPane(isMobile()?S.pane:'trade');
}

function render(){
  if(!S.mk)return;
  const mk=S.mk,I=sel(),D=I.ser,m=mark(I),ch=m-D.ref,N=mk.N;
  // quote
  $('qName').textContent=I.name;
  $('qCode').textContent=`${I.code} · ${I.grp}${mk.id==='stock'?(isReal()?' · 真實日K合成':' · 虛構標的'):' · 模擬報價'} · ${mk.tLabel}${tLabel()}`;
  const ql=$('qLast');ql.textContent=fp(m);ql.className='q-last '+cls(ch);
  const qc=$('qChg');qc.className='q-chg '+cls(ch);
  const chTxt=mk.id==='fx'?`${(Math.abs(ch)/I.PR.pip).toFixed(1)} pips`:fp(Math.abs(ch));
  qc.textContent=`${arrow(ch)} ${chTxt}　${pct(ch/D.ref*100,2)}`;
  renderStats(I);
  // clock
  $('cTime').textContent=hms(S.t);
  const ph=$('cPhase'),ev=S.news.find(n=>n.sched);
  ph.textContent=S.t>=N?(mk.id==='fx'?'時段結束':'已收盤'):inAuction()?'收盤集合競價':S.t===0&&!S.running?`${hm(0)} 開盤`:ev&&S.t>=ev.i&&S.t<ev.i+120?'數據公布中':mk.id==='fx'?'倫敦／紐約時段':mk.id==='fut'?'日盤 逐筆交易':'盤中 逐筆交易';
  ph.className='pill'+(inAuction()||(ev&&S.t>=ev.i-300&&S.t<ev.i+120)?' hot':'');
  $('cBar').style.width=(S.t/N*100)+'%';
  $('btnPlay').textContent=S.ended&&(!S.spectate||S.t>=N)?'下一個交易日':S.running?'暫停 ❚❚':S.t===0?`${hm(0)} 開盤 ▶`:'繼續 ▶';
  const lk=D.lock[Math.min(S.t,N)];let tag='';
  if(halted(I)){const r=I.ser.halt.end-S.t;tag=`<span class="lock-tag w">延緩撮合中 剩 ${Math.floor(r/60)}:${String(r%60).padStart(2,'0')}</span>`}
  else if(lk===1)tag='<span class="lock-tag u">漲停鎖死</span>';else if(lk===-1)tag='<span class="lock-tag d">跌停鎖死</span>';
  else if(ev&&S.t<ev.i&&S.t>=ev.i-1800)tag=`<span class="lock-tag w">${hm(ev.i)} 數據公布倒數 ${Math.ceil((ev.i-S.t)/60)} 分</span>`;
  else if(mk.id==='fx'&&D.sp[Math.min(S.t,N)]>1.5)tag='<span class="lock-tag w">點差擴大中</span>';
  $('lockTag').innerHTML=tag;
  renderWatch();renderBook();renderTicket();renderPosMini();renderAcct();renderPositions();
  if(S.listDirty){renderLists();S.listDirty=false}
  renderNews();renderBadges();
  drawChart();
  if(S.pendingReport){const r=S.pendingReport;S.pendingReport=null;showReport(r)}
}
function renderStats(I){
  const mk=S.mk,D=I.ser,b=bookOf(I),N=mk.N,c=p=>cls(p-D.ref);let rows;
  if(mk.id==='fx')rows=[['開盤',fp(D.px[0]),''],['最高',fp(D.hi),c(D.hi)],['最低',fp(D.lo),c(D.lo)],['買價',fp(b.bids[0].p),''],['賣價',fp(b.asks[0].p),''],['點差',b.spread.toFixed(1)+' pips',D.sp[Math.min(S.t,N)]>1.5?'down':''],['每 pip/手',money(mk.tickValue(I,mark(I))),''],['倍率','1 : '+S.cfg.fx.lev,'']];
  else rows=[['參考',fp(D.ref),''],['漲停',fp(D.up),'up'],['跌停',fp(D.dn),'down'],['開盤',fp(D.px[0]),c(D.px[0])],['最高',fp(D.hi),c(D.hi)],['最低',fp(D.lo),c(D.lo)],['總量',money(D.cumVol),''],[mk.id==='fut'?'每跳/口':'每檔/張',money(mk.tickValue(I,mark(I))),'']];
  $('qStats').innerHTML=rows.map(([k,v,cl])=>`<div><dt>${k}</dt><dd class="${cl}">${v}</dd></div>`).join('');
}
function renderWatch(){
  for(const I of S.inst){
    const R=wRows[I.id];if(!R)continue;
    if(R.item.hidden)continue;
    const D=I.ser,p=mark(I),ch=(p-D.ref)/D.ref*100,lk=D.lock[Math.min(S.t,S.mk.N)];
    const hq=S.hold&&S.hold[I.id],key=`${p}|${lk}|${halted(I)}|${qtyOf(I)}|${I.id===S.sel}|${hq?hq.qty+hq.fq:0}|${R.star?favs().includes(I.id):''}`;   // 300 檔時只更新有變的列
    if(R.k===key)continue;R.k=key;
    R.p.textContent=fp(p,I);R.p.className='w-p num '+(lk===1||(D.up!=null&&p>=D.up)?'lu':lk===-1||(D.dn!=null&&p<=D.dn)?'ld':cls(ch));
    R.c.textContent=halted(I)?'延緩撮合':pct(ch,2);R.c.className='w-c num '+(halted(I)?'':cls(ch));if(halted(I))R.c.style.color='var(--warn)';else R.c.style.color='';
    const q=qtyOf(I),H=S.hold&&S.hold[I.id];R.pos.textContent=q?`${q>0?'多':'空'} ${fq(q)}`:H?`零 ${H.qty+H.fq}股`:'';R.pos.className='w-pos '+(q>0?'up':q<0?'down':'muted');
    R.el.setAttribute('aria-current',I.id===S.sel);
    if(R.star){const on=favs().includes(I.id);R.star.textContent=on?'★':'☆';R.star.setAttribute('aria-pressed',on)}
  }
  const m=Math.floor(S.t/60);if(WF.sort!=='grp'&&m!==wSortTick){wSortTick=m;applyWatch()}
}
const askRows=[],bidRows=[];
function buildBook(){
  for(const [box,arr,c] of [[$('asks'),askRows,'lad-ask'],[$('bids'),bidRows,'lad-bid']]){
    for(let i=0;i<5;i++){
      const b=document.createElement('button');b.className='lad-row '+c;b.type='button';
      b.innerHTML='<i class="bar"></i><span class="p"></span><span class="q"></span>';
      b.addEventListener('click',()=>{if(b.dataset.p){S.form.type='LMT';if(S.form.tif!=='ROD'&&S.mk.id==='fx')S.form.tif='ROD';S.form.px=+b.dataset.p;render()}});
      box.appendChild(b);arr.push(b);
    }
  }
}
function renderBook(){
  const mk=S.mk,I=sel(),D=I.ser,b=bookOf(I);
  const asks=b.asks.slice(0,5),bids=b.bids.slice(0,5);
  const mx=Math.max(1e-9,...asks.map(x=>x.q),...bids.map(x=>x.q));
  const fill=(row,lv)=>{
    const p=row.querySelector('.p'),q=row.querySelector('.q'),bar=row.querySelector('.bar');
    if(!lv){p.textContent='';q.textContent='';bar.style.width='0';row.dataset.p='';row.disabled=true;return}
    row.disabled=false;row.dataset.p=lv.p;
    p.textContent=fp(lv.p,I);p.className='p '+cls(lv.p-D.ref);
    q.textContent=mk.id==='fx'?lv.q.toFixed(1):money(lv.q);bar.style.width=Math.min(100,lv.q/mx*100)+'%';
  };
  for(let i=0;i<5;i++)fill(askRows[i],asks[4-i]);
  for(let i=0;i<5;i++)fill(bidRows[i],bids[i]);
  const m=mark(I);
  $('midLbl').textContent=halted(I)?`延緩撮合・試撮 剩 ${Math.max(0,I.ser.halt.end-S.t)} 秒`:b.lock===1?'漲停鎖死　賣方掛單 0':b.lock===-1?'跌停鎖死　買方掛單 0':inAuction()?'試撮價':mk.id==='fx'?`中價　點差 ${b.spread.toFixed(1)}`:'成交';
  const mp=$('midPx');mp.textContent=fp(halted(I)?D.px[D.halt.trialT]:inAuction()?D.px[S.t]:m,I);mp.className='num '+cls(m-D.ref);
}
function defTrig(I){const mk=S.mk,m=mark(I),side=S.form.side;let p=m;const n=mk.id==='fx'?15:5;for(let k=0;k<n;k++)p=side==='B'?mk.up(I,p):mk.dn(I,p);return p}
function setSeg(g,v,colorSide){
  const el=$('ticket').querySelector(`[data-g="${g}"]`);if(!el)return;
  for(const b of el.children){const on=b.dataset.v===v;b.className=on?(colorSide?(v==='B'?'on-b':'on-s'):'on'):''}
}
function renderTicket(){
  const f=S.form,mk=S.mk,I=sel(),D=I.ser,T0=$('ticket');
  if(!T0.firstChild)return;
  if(mk.id==='fut'&&f.type==='MKT'&&f.tif==='ROD')f.tif='IOC';
  setSeg('side',f.side,true);setSeg('type',f.type);setSeg('tif',f.tif);setSeg('oc',f.oc);setSeg('then',f.then);
  const isStp=f.type==='STP',tw=$('fTrigWrap');
  if(tw){tw.hidden=!isStp;const ti=$('f_trig');if(!(f.trig>0))f.trig=defTrig(I);if(document.activeElement!==ti)ti.value=fp(f.trig,I);
    const now=condBasis(I,f.side),lbl=isStp?condLabel(I,f.side,f.trig,now):'';
    $('trigLbl').textContent=lbl;
    if(isStp){const dir=f.trig>now?'≥':'≤',then=mk.id==='fx'||f.then==='MKT'?'市價':`限價 ${fp(f.px,I)}`;
      $('trigHint').textContent=`${mk.id==='fx'?(f.side==='B'?'賣價':'買價'):'成交價'} ${dir} ${fp(f.trig,I)} 時，送出${then}${f.side==='B'?'買進':'賣出'}。跳空或延緩撮合時，成交價可能比觸發價差很多。`}}
  const odd=mk.id==='stock'&&f.lt==='O';setSeg('lt',f.lt||'R');
  if(odd){f.type='LMT';f.tif='ROD'}
  const tr=$('tifRow');if(tr)tr.hidden=isStp||odd;
  const tyRow=T0.querySelector('[data-g="type"]')?.parentElement;if(tyRow)tyRow.hidden=odd;
  const tifSeg=T0.querySelector('[data-g="tif"]');if(tifSeg)tifSeg.querySelector('[data-v="ROD"]').disabled=mk.id==='fut'&&f.type==='MKT';
  const lmt=f.type==='LMT'||(f.type==='STP'&&f.then==='LMT'&&mk.id!=='fx'),pin=$('f_px');
  if(pin){
    if(document.activeElement!==pin)pin.value=lmt?fp(f.px,I):f.type==='MWP'?'範圍市價':f.type==='STP'?'觸發後市價':'市價';
    pin.disabled=!lmt;T0.querySelector('[data-act="px-"]').disabled=!lmt;T0.querySelector('[data-act="px+"]').disabled=!lmt;
    $('fPxWrap').hidden=mk.id==='fx'?f.type!=='LMT':(f.type==='STP'&&f.then!=='LMT');
  }
  const lin=$('f_lot');if(document.activeElement!==lin)lin.value=mk.step<1?f.lots.toFixed(2):f.lots;
  const b=bookOf(I),m=mark(I);
  const tl=$('tickLbl');if(tl)tl.textContent=mk.id==='fx'?`1 pip = ${I.PR.pip}`:`檔距 ${mk.tick(I,lmt?f.px:m)}`;
  const side=f.side,best=side==='B'?b.asks[0]?.p:b.bids[0]?.p,price=lmt?f.px:(best??m);
  const q=f.lots,amt=mk.value(I,price,q),c=mk.costs(I,side,q,price),eq=equity();const odd2=mk.id==='stock'&&f.lt==='O';
  const levOf=s=>{const nq=rq(qtyOf(I)+(s==='B'?q:-q)),T=totals({id:I.id,q:nq,p:price});return eq>0?T.ex/eq:Infinity};
  const la=levOf(side);
  const levTxt=v=>`<dd style="${v>=10?'color:var(--danger)':v>=5?'color:var(--warn)':''}">${isFinite(v)?v.toFixed(1)+'×':'∞'}</dd>`;
  let rows='';
  if(odd){
    const oc=oddCosts(side,q,f.px),H=holdOf(I),can=H.qty-oddPendingSell(I),avail=equity()-freshCost();
    rows=`<dt>預估金額</dt><dd>${money(oc.amt)}</dd><dt>手續費</dt><dd>${money(oc.fee)}（${(oc.fee/Math.max(1,oc.amt)*100).toFixed(2)}%）</dd><dt>證交稅</dt><dd>${side==='S'?money(oc.tax)+'（0.3%）':'賣出時收 0.3%'}</dd>`+
      (side==='B'?`<dt>可用自有資金</dt><dd>${money(Math.max(0,avail))}</dd>`:`<dt>可賣股數</dt><dd>${Math.max(0,can)} 股${H.fq?`（今日買進 ${H.fq} 股明天才能賣）`:''}</dd>`)+`<dt>持有零股</dt><dd>${H.qty+H.fq} 股</dd>`;
  }else if(mk.id==='stock'){
    const n=Math.ceil(price*(2*FEE*S.cfg.stock.disc+DT_TAX)/tickOf(price)-1e-9),T=totals();
    rows=`<dt>預估金額</dt><dd>${money(amt)}</dd><dt>手續費</dt><dd>${money(c.fee)}</dd><dt>證交稅</dt><dd>${side==='S'?money(c.tax):'賣出時收'}</dd>${isSwing()?`<dt>可用現金</dt><dd>${money(Math.max(0,equity()-T.ex))}</dd>`:`<dt>剩餘額度</dt><dd>${money(Math.max(0,S.cfg.stock.quota-T.ex))}</dd><dt>下單後槓桿</dt>${levTxt(la)}<dt>來回兩平</dt><dd>要走 ${n} 檔</dd>`}`;
  }else if(mk.id==='fut'){
    const rt=(2*(c.fee+c.tax))/(I.K.pv*q),T=totals();
    rows=`<dt>合約價值</dt><dd>${money(amt)}</dd><dt>所需保證金</dt><dd>${money(mk.req(I,q))}</dd><dt>可用保證金</dt><dd>${money(eq-T.req)}</dd><dt>手續費＋期交稅</dt><dd>${money(c.fee+c.tax)}</dd><dt>下單後槓桿</dt>${levTxt(la)}<dt>每 1 點損益</dt><dd>${money(I.K.pv*q)} 元</dd><dt>來回成本</dt><dd>約 ${rt.toFixed(2)} 點</dd>`;
  }else{
    const pv=mk.tickValue(I,price)*q,T=totals();
    rows=`<dt>名目價值</dt><dd>${money(amt)}</dd><dt>所需保證金</dt><dd>${money(mk.req(I,q,price))}</dd><dt>可用保證金</dt><dd>${money(eq-T.req)}</dd><dt>點差成本</dt><dd>${money(b.spread*pv)}</dd><dt>每 1 pip 損益</dt><dd>${money(pv)} 元</dd><dt>下單後槓桿 買／賣</dt><dd><span style="${levOf('B')>=10?'color:var(--danger)':''}">${levOf('B').toFixed(1)}×</span> / <span style="${levOf('S')>=10?'color:var(--danger)':''}">${levOf('S').toFixed(1)}×</span></dd>`;
    $('fxBid').textContent=fp(b.bids[0].p,I);$('fxAsk').textContent=fp(b.asks[0].p,I);$('fxSpr').textContent=b.spread.toFixed(1);
    $('fxSellL').textContent=f.type==='STP'?'Sell Stop':lmt?'賣出掛單':'賣出 SELL';$('fxBuyL').textContent=f.type==='STP'?'Buy Stop':lmt?'買進掛單':'買進 BUY';
    if(lmt){$('fxBid').textContent=fp(f.px,I);$('fxAsk').textContent=fp(f.px,I)}
    if(f.type==='STP'){$('fxBid').textContent=fp(f.trig,I);$('fxAsk').textContent=fp(f.trig,I)}
    const sl=$('f_sl'),tp=$('f_tp');if(document.activeElement!==sl)sl.value=f.sl;if(document.activeElement!==tp)tp.value=f.tp;
    const hint=[];const ref=lmt?f.px:null;
    const desc=(v,name)=>{const x=parseFloat(v);if(isNaN(x))return;const bp=ref??b.asks[0].p,sp=ref??b.bids[0].p;
      const pB=(x-bp)/I.PR.pip,pS=(sp-x)/I.PR.pip;hint.push(`${name} ${fp(x,I)}：多單 ${pB>=0?'+':''}${pB.toFixed(0)} pips（${sgn(pB*pv)}）、空單 ${pS>=0?'+':''}${pS.toFixed(0)} pips（${sgn(pS*pv)}）`)};
    desc(f.sl,'SL');desc(f.tp,'TP');
    $('sltpHint').textContent=hint.join('　')||'可選填停損、停利價；成交後掛在這筆部位上。';
    for(const k of ['sell','buy'])T0.querySelector(`[data-act="${k}"]`).disabled=!canTrade();
  }
  if(halted(I))rows=`<dt style="color:var(--warn)">延緩撮合中</dt><dd style="color:var(--warn)">只收 ROD 限價</dd>`+rows;
  $('preview').innerHTML=rows;
  const sb=$('btnSubmit');
  if(sb){sb.className='submit '+(side==='B'?'b':'s');sb.textContent=odd2?`零股${side==='B'?'買進':'賣出'} ${q} 股・${fp(f.px,I)}・ROD`:f.type==='STP'?`設定條件單・${side==='B'?'買進':'賣出'} ${q} ${mk.unit}`:`${side==='B'?'買進':'賣出'} ${q} ${mk.unit}・${lmt?fp(f.px,I):f.type==='MWP'?'範圍市價':'市價'}・${f.tif}`;sb.disabled=!canTrade()}
  T0.querySelector('[data-act="flat"]').disabled=!canTrade();T0.querySelector('[data-act="rev"]').disabled=!canTrade()||!qtyOf(I);
}
function liqDistance(I){
  const mk=S.mk,q=qtyOf(I);if(!q)return null;
  const p=mark(I),eq=equity(),thr=mk.thr(totals()),per=Math.abs(q)*mk.uv(I,p);
  return Math.max(0,(eq-thr)/per);
}
function distText(I){
  const mk=S.mk,d=liqDistance(I),q=qtyOf(I);if(d==null)return['—',''];
  const m=mark(I),pc=d/m*100,dir=q>0?'跌':'漲';
  const style=mk.id==='stock'?(pc<5?'color:var(--danger)':pc<15?'color:var(--warn)':''):(pc<1?'color:var(--danger)':pc<3?'color:var(--warn)':'');
  if(mk.id==='stock')return[pc>=100?'不會歸零':`${dir} ${pc.toFixed(1)}%`,style];
  if(pc>50)return['超過 50%',''];
  if(mk.id==='fut')return[`${dir} ${(d/I.K.tick*I.K.tick).toFixed(I.K.dig)} 點`,style];
  return[`${dir} ${(d/I.PR.pip).toFixed(0)} pips`,style];
}
function breakEven(I){
  const mk=S.mk,P=S.pos[I.id];if(!P||!P.qty)return'—';const q=P.qty;
  if(mk.id==='stock'){const c=FEE*S.cfg.stock.disc;let raw=q>0?P.avg*(1+c)/(1-c-DT_TAX):P.avg*(1-c-DT_TAX)/(1+c);const t=tickOf(raw);return fp(q>0?r2(Math.ceil(raw/t-1e-9)*t):r2(Math.floor(raw/t+1e-9)*t),I)}
  if(mk.id==='fut'){const c=mk.costs(I,'S',1,mark(I)),pts=Math.ceil(2*(c.fee+c.tax)/I.K.pv/I.K.tick)*I.K.tick;return fp(fsnap(q>0?P.avg+pts:P.avg-pts,I.K),I)}
  return fp(P.avg,I);
}
function renderPosMini(){
  const I=sel(),q=qtyOf(I),el=$('posMini');
  if(!q){el.innerHTML=`<span class="grow muted">${I.name} 目前沒有部位</span><span class="muted" style="font-size:12px">全部持倉 ${totals().n} 檔</span>`;return}
  const u=unrealOf(I),[dt,ds]=distText(I);
  el.innerHTML=`<span class="pill ${q>0?'up':'down'}">${q>0?'多':'空'} ${fq(q)} ${S.mk.unit}</span><span class="grow">均價 <b class="num">${fpx(S.pos[I.id].avg,I)}</b>　未實現 <b class="num ${cls(u)}">${sgn(u)}</b>　<span class="num" style="${ds}">${dt}</span></span>`;
}
let posKey='';
function renderPositions(){
  const mk=S.mk,list=S.inst.filter(I=>qtyOf(I)),box=$('posCards');
  $('cntPos').textContent=list.length+Object.keys(S.hold||{}).length;renderHold();
  const key=list.map(I=>I.id+':'+Math.sign(qtyOf(I))).join(',')+'|'+mk.id;
  if(key!==posKey||!box.firstChild){
    posKey=key;
    box.innerHTML=list.length?`<div class="pcards">${list.map(I=>`<div class="pcard" data-id="${I.id}"><div class="pc-h"><b>${I.name}</b><span class="muted num" style="font-size:11px">${I.code}</span><span class="grow"></span><span class="pill" data-f="side"></span><button class="x-btn" data-oco="${I.id}" type="button">停損停利</button><button class="x-btn" data-close="${I.id}" type="button">平倉</button></div><div class="sltp-hint" data-f="conds"></div><div class="pc-g">${['均價','現價','未實現','報酬率','損益兩平',mk.id==='stock'?'反向多少歸零':mk.id==='fut'?'距離代沖銷':'距離強平'].map((k,i)=>`<div class="kv"><span>${k}</span><b data-f="v${i}"></b></div>`).join('')}${mk.id==='fx'?`<div class="kv"><span>停損 SL</span><b data-f="sl"></b></div><div class="kv"><span>停利 TP</span><b data-f="tp"></b></div>`:''}</div></div>`).join('')}</div>${list.length>1?'<div style="margin-top:10px"><button class="ghost" type="button" data-closeall="1">全部平倉</button></div>':''}`
      :(Object.keys(S.hold||{}).length?'':'<div class="empty">目前沒有持倉。從觀察清單挑一檔、到下單頁送出委託。</div>');
  }
  for(const card of box.querySelectorAll('.pcard')){
    const I=S.instMap[card.dataset.id],P=S.pos[I.id],q=P.qty,u=unrealOf(I),cost=mk.value(I,P.avg,q);
    const margin=mk.id==='stock'?cost:mk.req(I,q,mark(I));
    const f=k=>card.querySelector(`[data-f="${k}"]`);
    const sd=f('side');sd.textContent=`${q>0?'多':'空'} ${fq(q)} ${mk.unit}`;sd.className='pill '+(q>0?'up':'down');
    f('v0').textContent=fpx(P.avg,I);f('v1').textContent=fp(closePx(I,q),I);
    const v2=f('v2');v2.textContent=sgn(u);v2.className=cls(u);
    const v3=f('v3');const rr=margin?u/margin*100:0;v3.textContent=pct(rr,1);v3.className=cls(rr);
    f('v4').textContent=breakEven(I);
    const[dt,ds]=distText(I),v5=f('v5');v5.textContent=dt;v5.style.cssText=ds;
    if(mk.id==='fx'){f('sl').textContent=P.sl!=null?fp(P.sl,I):'—';f('tp').textContent=P.tp!=null?fp(P.tp,I):'—'}
    const cs=S.conds.filter(c=>c.status==='armed'&&c.inst===I.id);f('conds').textContent=cs.length?'條件單：'+cs.map(c=>`${c.label} ${c.dir==='>='?'≥':'≤'} ${fp(c.trig,I)}`).join('；'):'';
  }
}
let holdKey='';
function renderHold(){
  const box=$('holdBox'),ids=Object.keys(S.hold||{});
  if(!ids.length){if(holdKey!==''){box.innerHTML='';holdKey=''}return}
  const key=ids.join(',');
  if(key!==holdKey){holdKey=key;box.innerHTML=`<div class="lst-h" style="margin-top:12px">零股庫存（沒有槓桿，不能當沖）</div><div class="tbl-wrap"><table><thead><tr><th>商品</th><th>股數</th><th>可賣</th><th>均價</th><th>現價</th><th>市值</th><th>未實現</th><th></th></tr></thead><tbody>${ids.map(id=>`<tr data-h="${id}"><td class="nm">${S.instMap[id].name}</td><td data-f="q"></td><td data-f="c"></td><td data-f="a"></td><td data-f="m"></td><td data-f="v"></td><td data-f="u"></td><td><button class="x-btn" data-oddsell="${id}" type="button">賣出</button></td></tr>`).join('')}</tbody></table></div>`}
  for(const tr of box.querySelectorAll('tr[data-h]')){
    const I=S.instMap[tr.dataset.h],H=S.hold[I.id];if(!H)continue;const m=mark(I),sh=H.qty+H.fq,u=sh*(m-H.avg),f=k=>tr.querySelector(`[data-f="${k}"]`);
    f('q').textContent=sh;f('c').textContent=Math.max(0,H.qty-oddPendingSell(I));f('a').textContent=fpx(H.avg,I);f('m').textContent=fp(m,I);f('v').textContent=money(sh*m);
    const uu=f('u');uu.textContent=sgn(u);uu.className=cls(u);
    tr.querySelector('[data-oddsell]').disabled=!canTrade()||H.qty-oddPendingSell(I)<=0;
  }
}
function kv(label,val,cl='',big=false,style=''){return`<div class="kv${big?' big':''}"><span>${label}</span><b class="${cl}" style="${style}">${val}</b></div>`}
function renderAcct(){
  const mk=S.mk,eq=equity(),pnl=eq-S.startEq,T=totals(),u=unreal();
  $('dayLbl').textContent=`模擬第 ${store.history.length+(S.ended?0:1)} 天`+(isReal()?`・${S.mk.realDay}`:'');
  let h=kv(mk.id==='fut'?'權益數':'帳戶淨值',money(eq),cls(pnl),true)+kv('今日損益',`${sgn(pnl)}（${pct(pnl/S.startEq*100,2)}）`,cls(pnl))+kv(isSwing()?'今日開盤淨值':'期初本金',money(S.startEq))+kv('未實現',sgn(u),cls(u))+kv('已實現（毛）',sgn(S.realized),cls(S.realized));
  if(mk.id==='stock')h+=kv('手續費＋證交稅',money(S.fees+S.taxes))+kv('零股庫存市值',money(holdVal()))+(isSwing()?kv('持股市值',money(T.ex))+kv('可用現金',money(Math.max(0,eq-T.ex))):kv('當沖曝險',money(T.ex))+kv('剩餘當沖額度',money(Math.max(0,S.cfg.stock.quota-T.ex))))+kv('最大回撤',(S.maxDD*100).toFixed(1)+'%');
  else if(mk.id==='fut'){const lvl=T.req?eq/T.req*100:0;h+=kv('手續費＋期交稅',money(S.fees+S.taxes))+kv('所需保證金',money(T.req))+kv('可用保證金',money(eq-T.req),eq-T.req<0?'down':'')+kv('風險指標',T.n?Math.round(lvl)+'%':'—','',false,!T.n?'':lvl<50?'color:var(--danger)':lvl<100?'color:var(--warn)':'')+kv('代沖銷次數',S.liqs.length,'',false,S.liqs.length?'color:var(--danger)':'')+kv('最大回撤',(S.maxDD*100).toFixed(1)+'%')}
  else{const lvl=T.req?eq/T.req*100:0;h+=kv('點差＋滑價',money(S.slip))+kv('已用保證金',money(T.req))+kv('可用保證金',money(eq-T.req),eq-T.req<0?'down':'')+kv('保證金水平',T.n?Math.round(lvl)+'%':'—','',false,!T.n?'':lvl<80?'color:var(--danger)':lvl<150?'color:var(--warn)':'')+kv('強平／停損停利',`${S.liqs.length} / ${S.stops}`,'',false,S.liqs.length?'color:var(--danger)':'')+kv('最大回撤',(S.maxDD*100).toFixed(1)+'%')}
  $('acctGrid').innerHTML=h;
  const lev=T.ex?(eq>0?T.ex/eq:Infinity):0;
  $('pLev').textContent=isFinite(lev)?lev.toFixed(1)+'×':'∞';
  const bar=$('pLevBar');bar.style.width=Math.min(100,(isFinite(lev)?lev:20)/20*100)+'%';
  bar.style.background=lev>=10?'var(--danger)':lev>=5?'var(--warn)':lev>=2?'var(--accent)':'var(--muted)';
  const rk=$('risk');let k='',txt='';
  if(S.bankrupt){k='danger';txt=`淨值在 ${hm(S.bankruptAt)} 歸零，今日停止交易。`}
  else if(!T.n){txt=mk.id==='stock'?isSwing()?'目前沒有持股。波段投資只能用自有資金買進，持股可以留倉過夜，隔天會接著今天的部位；不能槓桿，也不能先賣後買。':`目前沒有部位。現股當沖不必先付全額，下單只看當沖額度 ${money(S.cfg.stock.quota)} 元，這就是槓桿的來源。`:mk.id==='fut'?'目前沒有部位。期貨只要繳保證金就能控制整口合約，先天就帶著十幾倍以上的槓桿。':`目前沒有部位。1:${S.cfg.fx.lev} 槓桿代表價格反向 ${(100/S.cfg.fx.lev).toFixed(2)}% 就吃掉全部保證金。`;
    if(S.liqs.length){k='warn';txt=`今天已被${mk.id==='fut'?'代沖銷':'強制平倉'} ${S.liqs.length} 次。`+txt}}
  else if(mk.id==='stock'){
    if(lev>=10){k='danger';txt=`槓桿 ${lev.toFixed(1)} 倍：持股整體只要反向 ${(eq/T.ex*100).toFixed(1)}%，本金就全部賠光。`}
    else if(lev>=5){k='warn';txt=`槓桿 ${lev.toFixed(1)} 倍：一則利空新聞就可能讓整個類股一起殺下來。`}
    else txt=isSwing()?`持股市值 ${money(T.ex)} 元，可以留倉；隔天開盤可能跳空，未實現損益會直接帶到下一個交易日。`:`收盤前要全部沖銷，否則 T+2 必須交割約 ${money(T.ex)} 元。`;
  }else if(mk.id==='fut'){
    const lvl=eq/T.req*100;
    if(lvl<50){k='danger';txt=`風險指標 ${Math.round(lvl)}%：跌破 25% 期貨商會把所有部位用市價砍掉。`}
    else if(lvl<100){k='warn';txt=`風險指標 ${Math.round(lvl)}%：已低於所需保證金，若留倉盤後會收到追繳通知。`}
    else if(lev>=10){k='warn';txt=`實質槓桿 ${lev.toFixed(1)} 倍：指數反向 ${(eq/T.ex*100).toFixed(1)}% 就賠光權益數。`}
    else txt='留意新聞：美債殖利率、聯準會發言都會在幾分鐘內推動台指。';
  }else{
    const lvl=eq/T.req*100;
    if(lvl<100){k='danger';txt=`保證金水平 ${Math.round(lvl)}%：已觸發追繳（Margin Call），跌破 50% 會被強制平倉。`}
    else if(lvl<200){k='warn';txt=`保證金水平 ${Math.round(lvl)}%：離強制平倉不遠，數據公布時一跳就可能跳過去。`}
    else txt=`總名目部位 ${money(T.ex)} 元。20:30 CPI 公布前後，點差和滑價都會變大。`;
  }
  rk.className='risk'+(k?' '+k:'');rk.textContent=txt;
}
function ordStatus(r){if(r.status==='cancelled'&&r.filled>0)return'部分成交，餘量取消';return STATUS_N[r.status]}
function renderLists(){
  const mk=S.mk,armed=S.conds.filter(c=>c.status==='armed');
  $('cntOrd').textContent=S.orders.length+armed.length;$('cntFill').textContent=S.fills.length;
  const po=$('pnl-ord');let h='';
  h+=`<div class="lst-h">委託中 ${S.orders.length}</div>`+(S.orders.length?`<div class="tbl-wrap"><table><thead><tr><th>書號</th><th>商品</th><th>買賣</th><th>剩餘/原始</th><th>價格</th><th>條件</th><th>狀態</th><th></th></tr></thead><tbody>`+
    S.orders.map(o=>{const I=S.instMap[o.inst];return`<tr><td>${o.no}</td><td class="nm">${I.name}</td><td class="${o.side==='B'?'up':'down'}">${o.side==='B'?'買':'賣'}</td><td>${fq(o.qty)}/${fq(o.qty0)}</td><td>${o.price==null?'市價':fp(o.price,I)}</td><td>${o.tif}</td><td class="note">${ordStatus(o)}・${o.note}</td><td><button class="x-btn" data-mod="${o.id}" type="button">改單</button> <button class="x-btn" data-cancel="${o.id}" type="button">刪單</button></td></tr>`}).join('')+'</tbody></table></div>':'<div class="empty">沒有掛單。點五檔價格可快速帶入限價。</div>');
  h+=`<div class="lst-h">條件單 ${armed.length}</div>`+(armed.length?`<div class="tbl-wrap"><table><thead><tr><th>書號</th><th>商品</th><th>類型</th><th>觸發</th><th>觸發後</th><th>${mk.unit}</th><th></th></tr></thead><tbody>`+
    armed.map(c=>{const I=S.instMap[c.inst];return`<tr><td>${c.no}</td><td class="nm">${I.name}</td><td class="note">${c.label}${c.group?'（二擇一）':''}</td><td>${mk.id==='fx'?'':'成交價 '}${c.dir==='>='?'≥':'≤'} ${fp(c.trig,I)}</td><td class="note">${c.then.type==='LMT'?'限價 '+fp(c.then.price,I):'市價'}${c.side==='B'?'買':'賣'}</td><td>${c.reduce?'全部':fq(c.qty)}</td><td><button class="x-btn" data-ccancel="${c.id}" type="button">刪除</button></td></tr>`}).join('')+'</tbody></table></div>':'<div class="empty">沒有條件單。下單區選「觸價」，或在持倉卡片設定停損停利。</div>');
  const done=S.ords.filter(r=>!S.orders.includes(r)).slice(-60).reverse(),cdone=S.conds.filter(c=>c.status!=='armed').slice(-30).reverse();
  h+=`<div class="lst-h">歷史委託</div>`+(done.length||cdone.length?`<div class="tbl-wrap"><table><thead><tr><th>書號</th><th>時間</th><th>商品</th><th>內容</th><th>成交</th><th>狀態</th></tr></thead><tbody>`+
    done.map(r=>{const I=S.instMap[r.inst];return`<tr><td>${r.no}</td><td>${hms(r.t)}</td><td class="nm">${I.name}</td><td class="note">${r.side==='B'?'買':'賣'} ${fq(r.qty0)} ${r.type==='LMT'?fp(r.price,I):TYPE_N[r.type]} ${r.tif}${r.src?'・'+r.src:''}</td><td>${r.filled?`${fq(r.filled)} @ ${fpx(r.fillCost/r.filled,I)}`:'—'}</td><td class="note" style="${r.status==='rejected'?'color:var(--danger)':''}">${ordStatus(r)}${r.reason?'：'+r.reason:''}</td></tr>`}).join('')+
    cdone.map(c=>{const I=S.instMap[c.inst];return`<tr><td>${c.no}</td><td>${hms(c.tHit??c.t)}</td><td class="nm">${I.name}</td><td class="note">${c.label} ${c.dir==='>='?'≥':'≤'} ${fp(c.trig,I)}</td><td>${c.pHit!=null?'觸發 @ '+fp(c.pHit,I):'—'}</td><td class="note">${c.status==='triggered'?'已觸發':'已取消'}${c.reason?'：'+c.reason:''}</td></tr>`}).join('')+'</tbody></table></div>':'<div class="empty">今天還沒有委託紀錄。</div>');
  po.innerHTML=h;
  const pf=$('pnl-fill');
  if(!S.fills.length)pf.innerHTML='<div class="empty">今天還沒有成交。</div>';
  else pf.innerHTML=`<div class="tbl-wrap"><table><thead><tr><th>時間</th><th>書號</th><th>商品</th><th>買賣</th><th>${mk.unit}</th><th>價格</th>${mk.id==='fx'?'':`<th>手續費</th><th>${mk.taxName}</th>`}<th>損益(毛)</th><th>備註</th></tr></thead><tbody>`+
    [...S.fills].reverse().map(f=>{const I=S.instMap[f.id];return`<tr><td>${hms(f.t)}</td><td>${f.no||'—'}</td><td class="nm">${I.name}</td><td class="${f.side==='B'?'up':'down'}">${f.side==='B'?'買':'賣'}</td><td>${fq(f.qty)}</td><td>${fpx(f.price,I)}</td>${mk.id==='fx'?'':`<td>${money(f.fee)}</td><td>${f.tax?money(f.tax):'—'}</td>`}<td class="${cls(f.pnl)}">${f.pnl?sgn(f.pnl):'—'}</td><td class="note">${f.note}</td></tr>`}).join('')+'</tbody></table></div>';
  renderLog();renderPerf();
}
const dur=s=>s<60?`${s} 秒`:s<3600?`${Math.floor(s/60)} 分 ${s%60} 秒`:`${Math.floor(s/3600)} 時 ${Math.floor(s%3600/60)} 分`;
function journalStats(){
  const R=S.rounds.filter(Boolean),w=R.filter(r=>r.pnl>0),l=R.filter(r=>r.pnl<=0);
  const avg=a=>a.length?a.reduce((x,r)=>x+r.pnl,0)/a.length:0;
  const giveBack=R.filter(r=>r.mfe>0&&r.pnl<0);
  return{R,w,l,avgW:avg(w),avgL:avg(l),giveBack,hold:R.length?R.reduce((x,r)=>x+(r.end-r.start),0)/R.length:0};
}
function renderLog(){
  const mk=S.mk,box=$('pnl-log'),open=S.inst.map(I=>S.round[I.id]).filter(r=>r&&qtyOf(S.instMap[r.id])),J=journalStats();
  $('cntLog').textContent=J.R.length;
  if(!J.R.length&&!open.length){box.innerHTML='<div class="empty">每完成一趟交易（從建立部位到全部平倉），這裡會記下進出場、持有時間，以及途中最大浮盈與最大浮虧。</div>';return}
  const row=(r,isOpen)=>{const I=S.instMap[r.id],ai=r.inQ?r.inC/r.inQ:null,ao=r.outQ?r.outC/r.outQ:null,cur=isOpen?r.pnl+unrealOf(I):r.pnl;
    return`<tr><td>${hm(r.start)}${isOpen?' → 持有中':' → '+hm(r.end)}</td><td class="nm">${I.name}</td><td class="${r.dir>0?'up':'down'}">${r.dir>0?'多':'空'} ${fq(r.maxQ)}</td><td>${ai!=null?fpx(ai,I):'—'}</td><td>${ao!=null?fpx(ao,I):'—'}</td><td>${dur((isOpen?S.t:r.end)-r.start)}</td><td class="${cls(cur)}">${sgn(cur)}</td><td class="up">${sgn(r.mfe)}</td><td class="down">${sgn(r.mae)}</td><td class="note">${isOpen?'—':r.how||''}</td></tr>`};
  box.innerHTML=`<div class="hist-sum">${kv('完成趟數',`${J.R.length}（勝 ${J.w.length}）`)}${kv('平均獲利／平均虧損',`${sgn(J.avgW)} / ${sgn(J.avgL)}`,J.avgW<Math.abs(J.avgL)?'down':'')}${kv('曾浮盈卻虧損收場',`${J.giveBack.length} 趟`,'',false,J.giveBack.length?'color:var(--warn)':'')}${kv('平均持有',dur(Math.round(J.hold)))}</div>
    <div class="tbl-wrap"><table><thead><tr><th>進→出</th><th>商品</th><th>方向/最大量</th><th>均進</th><th>均出</th><th>持有</th><th>淨損益</th><th>最大浮盈</th><th>最大浮虧</th><th>結束方式</th></tr></thead><tbody>${open.map(r=>row(r,true)).join('')}${[...J.R].reverse().map(r=>row(r,false)).join('')}</tbody></table></div>`;
}
function renderPerf(){
  const H=store.history,pp=$('pnl-perf');
  if(!H.length){pp.innerHTML='<div class="empty">完成第一個交易日後，這裡會累積每一天的損益、交易成本和最高槓桿，三個市場一起計算。</div>';return}
  const net=H.reduce((a,h)=>a+h.net,0),cost=H.reduce((a,h)=>a+h.fees+h.taxes+(h.mkt==='fx'?h.slip||0:0),0),winD=H.filter(h=>h.net>0).length,bk=H.filter(h=>h.bankrupt).length,lq=H.reduce((a,h)=>a+(h.liqs||0),0);
  const tabName={stock:'股票',fut:'期貨',fx:'外匯'};
  pp.innerHTML=`<div class="hist-sum">${kv('累積淨損益',sgn(net),cls(net))}${kv('獲利天數',`${winD} / ${H.length}`)}${kv('累積交易成本',money(cost))}${kv('歸零／強平',`${bk} / ${lq}`,'',false,bk+lq?'color:var(--danger)':'')}</div>
    <canvas id="histChart" aria-label="逐日帳戶淨值"></canvas>
    <div class="tbl-wrap"><table><thead><tr><th>天</th><th>市場</th><th>淨損益</th><th>報酬率</th><th>成本</th><th>勝/趟</th><th>最高槓桿</th></tr></thead><tbody>${
    [...H].reverse().map(h=>`<tr><td>${h.n}${h.bankrupt?' ✕':''}</td><td class="note">${tabName[h.mkt]||'股票'}・${h.sub||h.name}・${h.temper}</td><td class="${cls(h.net)}">${sgn(h.net)}</td><td class="${cls(h.net)}">${pct(h.net/h.capital*100)}</td><td>${money(h.fees+h.taxes+(h.mkt==='fx'?h.slip||0:0))}</td><td>${h.wins}/${h.rounds}</td><td>${h.maxLev>=999?'∞':h.maxLev.toFixed(1)+'×'}</td></tr>`).join('')}</tbody></table></div>`;
  requestAnimationFrame(()=>{const c=$('histChart');if(c&&!c.closest('[hidden]'))drawLine(c,[H[0].capital,...H.map(h=>h.endEq)],H[0].capital)});
}
let indTick=-1;
function renderNews(){
  const m=Math.floor(S.t/60);
  if(m!==indTick||S.newsDirty){
    indTick=m;
    $('ind').innerHTML=isReal()?'':Object.entries(IND).map(([k,d])=>{const v=indVal(k,S.t),b=S.ind[k].base;const ch=d.type==='abs'?(v-b)*100:(v/b-1)*100;
      const chTxt=d.type==='abs'?`${ch>=0?'+':'−'}${Math.abs(ch).toFixed(1)} bp`:pct(ch,2);
      return`<div class="ind-i"><span>${d.name}</span><b>${v.toFixed(d.dig)}${d.unit}</b><i class="${cls(Math.round(ch*100))}">${Math.abs(ch)<.005?'平':chTxt}</i></div>`}).join('');
  }
  if(!S.newsDirty)return;S.newsDirty=false;
  const shown=S.news.filter(n=>n.shown).sort((a,b)=>b.seenAt-a.seenAt||b.i-a.i);
  const sched=S.news.filter(n=>!n.shown&&n.sched);
  const chip=([nm,v])=>`<span class="${v>0?'up':'down'}">${nm} ${arrow(v)}</span>`;
  $('feed').innerHTML=sched.map(n=>`<li class="sched"><div class="f-top"><span class="cat c-${n.cat}">預定</span><span>${hm(n.i)}</span></div><div class="f-title">${n.sched}，可能引發劇烈波動</div></li>`).join('')+
    shown.map((n,i)=>`<li class="${i===0&&n.i>0?'new':''}"><div class="f-top"><span class="cat c-${n.cat}">${n.cat}</span><span>${n.pre?(S.mk.id==='fx'?'今日稍早':'盤前'):hm(n.i)}</span></div><div class="f-title">${n.title}</div>${n.chips&&n.chips.length?`<div class="f-imp">${n.chips.map(chip).join('')}</div>`:''}</li>`).join('')||(isReal()?'<li class="sched"><div class="f-title">真實股票模式沒有模擬新聞與總經指標。今天的開高低收量取自真實日K，盤中走勢是合成的。</div></li>':'<li class="sched"><div class="f-title">尚無新聞</div></li>');
}
function renderBadges(){
  const n=totals().n,bp=$('bdgPos');bp.hidden=!n;bp.textContent=n;
  if(!isMobile()||S.pane==='news')S.newsUnread=0;
  const bn=$('bdgNews');bn.hidden=!S.newsUnread;bn.textContent=S.newsUnread;
}

/* ---------- canvas ---------- */
const C={};
function readColors(){const cs=getComputedStyle(document.documentElement);for(const k of ['bg','panel','raise','line','fg','muted','dim','up','down','accent','warn','danger'])C[k]=cs.getPropertyValue('--'+k).trim()}
function prep(cv){const r=cv.getBoundingClientRect(),d=window.devicePixelRatio||1;const w=Math.max(1,Math.round(r.width*d)),h=Math.max(1,Math.round(r.height*d));if(cv.width!==w||cv.height!==h){cv.width=w;cv.height=h}const x=cv.getContext('2d');x.setTransform(d,0,0,d,0,0);x.clearRect(0,0,r.width,r.height);return[x,r.width,r.height]}
const NUMF='"IBM Plex Mono", ui-monospace, monospace';
function drawChart(){
  if(!S.mk)return;
  const cv=$('chart');if(!cv.offsetParent)return;
  if((S.view==='day'||S.view==='dayk')&&isReal())return drawDaily(cv);
  const[ctx,CW,CH]=prep(cv);if(CW<50||CH<60)return;
  const mk=S.mk,I=sel(),D=I.ser,MIN=MINS(),padL=4,padR=mk.id==='fx'?66:58,padT=10,padB=18,W=CW-padL-padR,H=CH-padT-padB,volH=H*.17,priceH=H-volH-8;
  const F=S.tf,xr=padL+W,P=D.prev?D.prev.length:0,full=MIN+P;
  const span=S.win&&S.win<full?S.win:full,cm=Math.min(MIN,S.t/60);
  let wEnd=S.win&&S.win<full?Math.max(span-P,cm+span*.15):MIN;wEnd=Math.min(MIN,wEnd);
  const wStart=Math.max(-P,wEnd-span);
  const cw=W/span,mx=m=>padL+(m-wStart)*cw;
  const candleAt=m=>m<0?D.prev[m+P]:D.candles[m];
  const k0=Math.floor(wStart/F),k1=Math.ceil(wEnd/F),bars=[];
  for(let k=k0;k<k1;k++){let b=null;for(let m=Math.max(-P,k*F);m<Math.min(MIN,k*F+F);m++){const c=candleAt(m);if(!c)continue;if(!b)b={k,o:c.o,h:c.h,l:c.l,c:c.c,v:c.v};else{b.h=Math.max(b.h,c.h);b.l=Math.min(b.l,c.l);b.c=c.c;b.v+=c.v}}if(b)bars.push(b)}
  const bx=k=>mx(Math.min(k*F+F/2,MIN-.5));
  const m0=mark(I);let lo=Infinity,hi=-Infinity,bvmax=1e-9;
  for(const b of bars){lo=Math.min(lo,b.l);hi=Math.max(hi,b.h);bvmax=Math.max(bvmax,b.v)}
  if(!bars.length){lo=hi=m0}
  const minSpan=(mk.id==='fx'?D.ref*.0015:D.ref*.006)*(span/MIN*.6+.4);
  if(hi-lo<minSpan){const mid=(hi+lo)/2;lo=mid-minSpan/2;hi=mid+minSpan/2}
  const Pq=S.pos[I.id];
  if(Pq&&Pq.qty){lo=Math.min(lo,Pq.avg);hi=Math.max(hi,Pq.avg)}
  for(const o of S.orders)if(o.inst===I.id&&o.price!=null){lo=Math.min(lo,o.price);hi=Math.max(hi,o.price)}
  for(const c of S.conds)if(c.status==='armed'&&c.inst===I.id){lo=Math.min(lo,c.trig);hi=Math.max(hi,c.trig)}
  const pd=(hi-lo)*.08;lo-=pd;hi+=pd;
  const y=p=>padT+(hi-p)/(hi-lo)*priceH;
  ctx.font=`10px ${NUMF}`;ctx.textBaseline='middle';
  ctx.strokeStyle=C.line;ctx.lineWidth=1;ctx.fillStyle=C.dim;ctx.textAlign='left';
  for(let i=0;i<=5;i++){const p=lo+(hi-lo)*i/5,yy=Math.round(y(p))+.5;ctx.beginPath();ctx.moveTo(padL,yy);ctx.lineTo(xr,yy);ctx.stroke();ctx.fillText(fp(mk.snap(I,p),I),xr+6,yy)}
  const step=span<=60?10:span<=120?15:span<=240?30:60;
  ctx.textAlign='center';ctx.textBaseline='alphabetic';
  const s0=mk.start/60,yc=(mk.start+mk.N)/60,ticks=[];
  if(wStart<0){for(let a=Math.ceil((yc+wStart)/step)*step;a<yc+Math.min(0,wEnd);a+=step)ticks.push([a-yc,a])}
  if(wEnd>0){for(let a=Math.ceil((s0+Math.max(0,wStart))/step)*step;a<=s0+wEnd;a+=step)ticks.push([a-s0,a])}
  for(const [m,a] of ticks){
    const xx=mx(m);if(xx<padL+16||xx>xr-16)continue;
    ctx.strokeStyle=C.line;ctx.globalAlpha=.5;ctx.beginPath();ctx.moveTo(Math.round(xx)+.5,padT);ctx.lineTo(Math.round(xx)+.5,padT+priceH);ctx.stroke();ctx.globalAlpha=1;
    const h=Math.floor(a/60)%24,mm=a%60;ctx.fillStyle=C.dim;ctx.fillText(`${h}:${String(mm).padStart(2,'0')}`,xx,CH-4);
  }
  ctx.save();ctx.beginPath();ctx.rect(padL,0,W,CH);ctx.clip();
  if(mk.auction!=null){ctx.fillStyle=C.raise;ctx.fillRect(mx(mk.auction/60),padT,(mk.N-mk.auction)/60*cw,priceH)}
  if(wStart<0){const wx=mx(0);ctx.fillStyle=C.raise;ctx.globalAlpha=.5;ctx.fillRect(padL,padT,wx-padL,priceH+8+volH);ctx.globalAlpha=1;
    ctx.strokeStyle=C.muted;ctx.setLineDash([4,3]);ctx.beginPath();ctx.moveTo(Math.round(wx)+.5,padT);ctx.lineTo(Math.round(wx)+.5,padT+priceH+8+volH);ctx.stroke();ctx.setLineDash([]);
    ctx.fillStyle=C.muted;ctx.textBaseline='top';
    if(wx-padL>60){ctx.textAlign='right';ctx.fillText('昨日收盤前',wx-4,padT+priceH-14)}
    ctx.textAlign='left';ctx.fillText('今日',wx+4,padT+priceH-14)}
  // 延緩撮合區段
  for(const h of D.halts||[]){const x0=mx(h.start/60),x1=mx((h.end<=S.t?h.end:S.t)/60);if(x1<padL||x0>xr)continue;ctx.fillStyle=C.warn;ctx.globalAlpha=.14;ctx.fillRect(x0,padT,Math.max(2,x1-x0),priceH);ctx.globalAlpha=1;ctx.fillStyle=C.warn;ctx.textAlign='left';ctx.textBaseline='bottom';ctx.fillText('延緩撮合',x0+2,padT+priceH-2)}
  // 新聞時間點
  for(const n of S.news){if(!n.shown||n.pre)continue;const xx=Math.round(mx(n.i/60))+.5;if(xx<padL||xx>xr)continue;
    ctx.save();ctx.strokeStyle=n.big?C.danger:C.warn;ctx.setLineDash([3,3]);ctx.globalAlpha=.6;ctx.beginPath();ctx.moveTo(xx,padT);ctx.lineTo(xx,padT+priceH);ctx.stroke();ctx.restore();
    ctx.fillStyle=n.big?C.danger:C.warn;ctx.textAlign='center';ctx.textBaseline='top';ctx.fillText(n.cat,xx,padT+1)}
  const sch=S.news.find(n=>n.sched&&!n.shown);if(sch){const xx=Math.round(mx(sch.i/60))+.5;if(xx>padL&&xx<xr){ctx.save();ctx.strokeStyle=C.warn;ctx.setLineDash([2,4]);ctx.globalAlpha=.4;ctx.beginPath();ctx.moveTo(xx,padT);ctx.lineTo(xx,padT+priceH);ctx.stroke();ctx.restore();ctx.fillStyle=C.warn;ctx.textAlign=xx>CW/2?'right':'left';ctx.textBaseline='top';ctx.fillText(sch.sched,xx+(xx>CW/2?-4:4),padT+14)}}
  const hline=(p,col,dash,label)=>{if(p==null||p<lo||p>hi)return;const yy=Math.round(y(p))+.5;ctx.save();ctx.strokeStyle=col;ctx.setLineDash(dash);ctx.beginPath();ctx.moveTo(padL,yy);ctx.lineTo(xr,yy);ctx.stroke();ctx.restore();if(label){ctx.fillStyle=col;ctx.textAlign='left';ctx.textBaseline='bottom';ctx.fillText(label,padL+4,yy-2)}};
  hline(D.ref,C.muted,[2,3],(mk.id==='fx'?'昨收 ':'參考 ')+fp(D.ref,I));
  hline(D.up,C.up,[6,4],'漲停 '+fp(D.up,I));
  hline(D.dn,C.down,[6,4],'跌停 '+fp(D.dn,I));
  const vb=padT+priceH+8+volH,bw=Math.max(1,Math.min(cw*F*.66,28));
  for(const c of bars){const h=c.v/bvmax*volH;ctx.globalAlpha=.45;ctx.fillStyle=c.c>c.o?C.up:c.c<c.o?C.down:C.muted;ctx.fillRect(bx(c.k)-bw/2,vb-h,bw,h)}
  ctx.globalAlpha=1;
  if(S.view==='line'&&bars.length>1){
    const lc=m0>=D.ref?C.up:C.down;ctx.beginPath();bars.forEach((c,i)=>i?ctx.lineTo(bx(c.k),y(c.c)):ctx.moveTo(bx(c.k),y(c.c)));
    ctx.strokeStyle=lc;ctx.lineWidth=1.6;ctx.stroke();
    ctx.lineTo(bx(bars[bars.length-1].k),padT+priceH);ctx.lineTo(bx(bars[0].k),padT+priceH);ctx.closePath();ctx.globalAlpha=.1;ctx.fillStyle=lc;ctx.fill();ctx.globalAlpha=1;
  }else
  for(const c of bars){const col=c.c>c.o?C.up:c.c<c.o?C.down:C.fg;ctx.strokeStyle=col;ctx.fillStyle=col;const xx=Math.round(bx(c.k))+.5;ctx.lineWidth=bw>8?1.5:1;ctx.beginPath();ctx.moveTo(xx,y(c.h));ctx.lineTo(xx,y(c.l));ctx.stroke();const t=y(Math.max(c.o,c.c)),b=y(Math.min(c.o,c.c));ctx.fillRect(xx-bw/2,t,bw,Math.max(1,b-t))}
  ctx.lineWidth=1;
  if(Pq&&Pq.qty){
    hline(Pq.avg,C.accent,[4,3],`均價 ${fpx(Pq.avg,I)}　${fq(Pq.qty)} ${mk.unit}${Pq.qty>0?'多':'空'}`);
    const d=liqDistance(I);if(d!=null){const lp=Pq.qty>0?m0-d:m0+d;hline(lp,C.danger,[2,2],mk.id==='stock'?`歸零價 ${fp(mk.snap(I,lp),I)}`:`${mk.id==='fut'?'代沖銷':'強平'}價 ${fp(mk.snap(I,lp),I)}`)}
    if(Pq.sl!=null)hline(Pq.sl,C.danger,[6,2],`SL ${fp(Pq.sl,I)}`);
    if(Pq.tp!=null)hline(Pq.tp,C.down,[6,2],`TP ${fp(Pq.tp,I)}`);
  }
  for(const o of S.orders)if(o.inst===I.id&&o.price!=null)hline(o.price,o.side==='B'?C.up:C.down,[1,3],`${o.no} ${o.side==='B'?'買':'賣'}掛 ${fp(o.price,I)}`);
  for(const c of S.conds)if(c.status==='armed'&&c.inst===I.id)hline(c.trig,C.accent,[8,3,2,3],`${c.label} ${c.dir==='>='?'≥':'≤'} ${fp(c.trig,I)}`);
  for(const f of S.fills){if(f.id!==I.id)continue;const m=Math.min(MIN-1,Math.floor(f.t/60)),xx=bx(Math.floor(m/F)),yy=y(f.price);if(xx<padL||xx>xr)continue;ctx.fillStyle=f.side==='B'?C.up:C.down;ctx.strokeStyle=C.panel;ctx.lineWidth=1;ctx.beginPath();if(f.side==='B'){ctx.moveTo(xx,yy+3);ctx.lineTo(xx-5,yy+11);ctx.lineTo(xx+5,yy+11)}else{ctx.moveTo(xx,yy-3);ctx.lineTo(xx-5,yy-11);ctx.lineTo(xx+5,yy-11)}ctx.closePath();ctx.fill();ctx.stroke()}
  if(S.t<mk.N){ctx.strokeStyle=C.dim;ctx.setLineDash([1,2]);const nx=Math.round(mx(S.t/60))+.5;ctx.beginPath();ctx.moveTo(nx,padT);ctx.lineTo(nx,vb);ctx.stroke();ctx.setLineDash([])}
  ctx.restore();
  const ty=Math.min(padT+priceH-8,Math.max(padT+8,y(m0)));
  ctx.fillStyle=m0>D.ref?C.up:m0<D.ref?C.down:C.muted;ctx.fillRect(xr+1,ty-8,padR-2,16);
  ctx.fillStyle=m0<D.ref?'#04150E':'#fff';ctx.textAlign='left';ctx.textBaseline='middle';ctx.font=`600 10.5px ${NUMF}`;ctx.fillText(fp(m0,I),xr+4,ty+.5);
}
function drawLine(cv,vals,base){
  const[ctx,W,H]=prep(cv);if(W<50||vals.length<2)return;
  const pl=4,pr=72,pt=8,pb=8;let lo=Math.min(base,...vals),hi=Math.max(base,...vals);if(hi===lo){hi+=1;lo-=1}const pd=(hi-lo)*.1;lo-=pd;hi+=pd;
  const X=i=>pl+i/(vals.length-1)*(W-pl-pr),Y=v=>pt+(hi-v)/(hi-lo)*(H-pt-pb);
  ctx.font=`10px ${NUMF}`;ctx.textBaseline='middle';ctx.textAlign='left';
  ctx.strokeStyle=C.line;ctx.setLineDash([2,3]);ctx.beginPath();ctx.moveTo(pl,Y(base));ctx.lineTo(W-pr,Y(base));ctx.stroke();ctx.setLineDash([]);
  ctx.fillStyle=C.dim;ctx.fillText(money(base),W-pr+6,Y(base));
  if(lo<0&&hi>0){ctx.strokeStyle=C.danger;ctx.beginPath();ctx.moveTo(pl,Y(0));ctx.lineTo(W-pr,Y(0));ctx.stroke();ctx.fillStyle=C.danger;ctx.fillText('0',W-pr+6,Y(0))}
  const end=vals[vals.length-1],col=end>=base?C.up:C.down;
  ctx.beginPath();vals.forEach((v,i)=>i?ctx.lineTo(X(i),Y(v)):ctx.moveTo(X(i),Y(v)));
  ctx.strokeStyle=col;ctx.lineWidth=1.6;ctx.stroke();
  ctx.lineTo(X(vals.length-1),Y(base));ctx.lineTo(X(0),Y(base));ctx.closePath();ctx.globalAlpha=.12;ctx.fillStyle=col;ctx.fill();ctx.globalAlpha=1;
  ctx.beginPath();ctx.arc(X(vals.length-1),Y(end),3,0,7);ctx.fillStyle=col;ctx.fill();
  ctx.fillText(money(end),W-pr+6,Math.min(H-6,Math.max(6,Y(end))));
}

/* ---------- report ---------- */
function showReport({rec:r,settle,eqBefore,traded}){
  const mk=S.mk,eq=r.endEq,cost=r.fees+r.taxes+(mk.id==='fx'?r.slip:0);
  $('repTitle').textContent=(r.bankrupt?`第 ${r.n} 天・帳戶淨值歸零`:`第 ${r.n} 天・${mk.id==='fx'?'時段結算':'收盤結算'}`)+(isReal()?`（${mk.realDay}）`:'');
  const big=$('repNet');big.textContent=sgn(r.net);big.className='sheet-big num '+cls(r.net);
  $('repSub').textContent=`${mk.tab}・${mk.tLabel}${r.temper}・交易 ${traded} 檔　報酬率 ${pct(r.net/r.capital*100,2)}　結算後淨值 ${money(eq)} 元`;
  const costLbl=mk.id==='stock'?'手續費＋證交稅':mk.id==='fut'?'手續費＋期交稅':'點差＋滑價';
  const st=[['毛損益',sgn(r.gross),cls(r.gross)],[costLbl,money(cost),''],[mk.id==='stock'?'成交金額':'名目成交額',money(r.turnover),''],['交易趟數',`${r.rounds}`,''],['勝率',r.rounds?`${Math.round(r.wins/r.rounds*100)}%`:'—',''],['最高槓桿',r.maxLev>=999?'∞':r.maxLev.toFixed(1)+'×','']];
  $('repStats').innerHTML=st.map(([k,v,c])=>kv(k,v,c,false,k==='最高槓桿'&&r.maxLev>=10?'color:var(--danger)':'')).join('');
  const L=[];
  const sw=S.news.find(n=>n.swan);
  if(S.hidden)L.push([`今天的盤勢揭曉：${mk.T[S.key].label}。${sw?'':'沒有發生黑天鵝，但你在盤中無法確定，這正是風險。'}`,'']);
  if(sw){
    const ser=(S.inst.find(I=>I.ser.key==='idx')||S.inst[0]).ser,p0=ser.px[Math.max(0,sw.i-1)];
    let ext=p0,et=sw.i;for(let t=sw.i;t<=Math.min(mk.N,sw.i+3600);t++){const v=ser.px[t];if(sw.swan.dir<0?v<ext:v>ext){ext=v;et=t}}
    const mv=(ext/p0-1)*100,end=(ser.px[mk.N]/p0-1)*100;
    L.push([`黑天鵝在 ${hm(sw.i)} 發生${S.news.some(n=>n.tpl.k==='rumor')?'（之前已有傳言）':'，事前沒有任何預兆'}：台指 ${Math.round((et-sw.i)/60)} 分鐘內${sw.swan.dir<0?'最多跌':'最多漲'} ${Math.abs(mv).toFixed(1)}%，收盤時${end>=0?'上漲':'下跌'} ${Math.abs(end).toFixed(1)}%。崩跌當下五檔掛單變薄、價差拉開，市價單和代沖銷都會成交在很差的價位。`,'hot']);
  }
  if(r.swing&&r.held)L.push([`${r.held} 檔持股留倉，收盤市值約 ${money(r.heldVal)} 元。明天開盤價可能跳空，這部分風險當沖不會碰到，但波段一定會。`,'']);
  if(isSwing()&&!REAL.peekNext(true)&&!(S.cfg.carry&&eq<=0))L.push(['已到最新的交易日，波段到這裡結束。持股以最新收盤價計入淨值。','hot']);
  if(!r.turnover)L.push(['今天沒有交易。看盤不出手，也是紀律的一部分。','']);
  else{
    L.push([`${mk.id==='stock'?'成交金額':'名目成交額'} ${money(r.turnover)} 元，是本金的 ${(r.turnover/r.capital).toFixed(1)} 倍；${costLbl}共 ${money(cost)} 元（本金的 ${(cost/r.capital*100).toFixed(2)}%）。`,'']);
    if(r.gross>0&&r.net<=0)L.push(['毛利是正的，扣掉交易成本後卻是虧損。進出越頻繁，成本越容易吃掉獲利。','hot']);
    else if(r.gross!==0)L.push([`交易成本佔毛損益的 ${Math.round(cost/Math.abs(r.gross)*100)}%。`,'']);
  }
  const bigNews=S.news.filter(n=>n.shown&&!n.pre).sort((a,b)=>Math.abs(b.mag)-Math.abs(a.mag))[0];
  if(bigNews)L.push([`今天影響最大的消息：${hm(bigNews.i)}「${bigNews.title}」。總經新聞會讓同一類股、甚至整個市場同時往同一個方向動，分散持有也擋不住。`,'']);
  if(mk.id==='stock'&&Object.keys(S.hold).length){const n=Object.keys(S.hold).length,v=holdVal(),fresh=Object.values(S.hold).reduce((a,h)=>a+h.fq,0);
    L.push([S.cfg.carry?`零股庫存 ${n} 檔、市值約 ${money(v)} 元會留到明天。${fresh?`今天買的 ${fresh} 股不能當沖，最快明天才能賣；`:''}零股是用自有資金全額買進，沒有槓桿，但每筆最低手續費對小額交易很吃重。`:`你關閉了「本金逐日延續」，零股庫存無法留到明天，模擬中以收盤價計入淨值。真實的零股會留在庫存，最快明天才能賣。`,''])}
  if(S.haltCount)L.push([`今天觸發 ${S.haltCount} 次瞬間價格穩定措施：股價短時間偏離前 5 分鐘均價 3.5% 以上就延緩撮合 2 分鐘，這段時間市價單會被退單，想停損也出不去。`,'']);
  {const J=journalStats();
    if(J.giveBack.length){const b=[...J.giveBack].sort((a,b)=>b.mfe-a.mfe)[0];L.push([`有 ${J.giveBack.length} 趟交易一度是賺錢的，最後卻虧損出場；最明顯的一趟在 ${S.instMap[b.id].name}，最多浮盈 ${sgn(b.mfe)}，結果 ${sgn(b.pnl)}。`,'hot'])}
    if(J.w.length&&J.l.length&&J.avgW<Math.abs(J.avgL))L.push([`平均每趟獲利 ${sgn(J.avgW)}、平均每趟虧損 ${sgn(J.avgL)}：賺小賠大，勝率再高也難以長期獲利。`,'hot'])}
  {const sl=S.conds.filter(c=>c.status==='triggered'&&c.ord&&c.ord.filled&&c.then.type==='MKT').map(c=>({c,I:S.instMap[c.inst],gap:Math.abs(c.ord.fillCost/c.ord.filled-c.trig)})).sort((a,b)=>b.gap-a.gap)[0];
    if(sl&&sl.gap>0)L.push([`條件單 ${sl.c.no}（${sl.c.label}）設在 ${fp(sl.c.trig,sl.I)}，實際成交在 ${fpx(sl.c.ord.fillCost/sl.c.ord.filled,sl.I)}，滑價 ${fp(sl.gap,sl.I)}。觸價後送出的是市價單，不保證成交在觸發價。`,''])}
  if(mk.id==='fx')L.push([`1:${S.cfg.fx.lev} 槓桿的意思是：滿倉時價格反向 ${(100/S.cfg.fx.lev).toFixed(2)}% 就吃掉全部保證金。今天點差最寬到 ${S.maxSpread.toFixed(1)} pips。`,S.cfg.fx.lev>=200?'hot':'']);
  if(r.maxLev>=3&&r.maxLev<999)L.push([`今天最高曝險是淨值的 ${r.maxLev.toFixed(1)} 倍。那一刻價格只要整體反向 ${(100/r.maxLev).toFixed(1)}%，本金就全部賠光。`,r.maxLev>=10?'hot':'']);
  if(r.liqs)L.push([mk.id==='fut'?`今天被期貨商代沖銷 ${r.liqs} 次（首次 ${hm(S.liqs[0])}）：風險指標跌破 25%，所有部位以市價砍掉，常常砍在最低點。`:`今天被強制平倉 ${r.liqs} 次（首次 ${hm(S.liqs[0])}）：保證金水平跌破 50%，平台以當下最差的報價替你平倉。`,'hot']);
  if(r.stops)L.push([`停損停利觸發 ${r.stops} 次。停損擋得住慢慢的虧損，擋不住數據公布時的跳空。`,'']);
  if(settle.length){
    const names=settle.map(s=>`${s.I.name} ${s.qty>0?'多':'空'} ${fq(s.qty)}`).join('、');
    const tot=settle.reduce((a,s)=>a+s.notional,0);
    if(mk.id==='stock'){
      const longs=settle.filter(s=>s.qty>0).reduce((a,s)=>a+s.notional,0),shorts=settle.filter(s=>s.qty<0);
      if(longs)L.push([`收盤時還有多單沒沖銷（${settle.filter(s=>s.qty>0).map(s=>`${s.I.name} ${fq(s.qty)} 張`).join('、')}）。真實情況下 T+2 要交割約 ${money(longs)} 元，${longs>Math.max(0,eqBefore)?`遠超過你的淨值 ${money(Math.max(0,eqBefore))} 元，付不出來就構成違約交割。`:'得準備足額現金。'}`,'hot']);
      if(shorts.length)L.push([`先賣的空單沒有回補（${shorts.map(s=>s.I.name).join('、')}）。手上沒有股票可交割，必須借券或被標借，成本可能遠高於收盤價。`,'hot']);
    }else if(mk.id==='fut')L.push([`收盤時還有部位未平倉（${names}）。用當沖減半的保證金留倉，必須補足全額原始保證金，不補就會被代沖銷，還要承擔夜盤和隔日跳空的風險。`,'hot']);
    else L.push([`時段結束時還有部位（${names}，名目約 ${money(tot)} 元），模擬中以收盤價平掉。真實情況會繼續持有，要付隔夜利息，也要面對深夜和週末的跳空。`,'']);
  }
  if(r.bankrupt){
    L.push([`帳戶在 ${hm(S.bankruptAt)} 淨值歸零。${mk.id==='stock'?'真實的現股當沖不會有券商替你停損，虧損會在 T+2 交割日一次結算。':'鎖停板或跳空時，強制平倉也救不了你。'}`,'hot']);
    if(eq<0)L.push([`結算後淨值是 −${money(-eq)} 元：本金全數賠光之外，還欠 ${money(-eq)} 元。${mk.id==='fx'?'有些海外平台有負餘額保護，有些沒有。':mk.id==='fut'?'這筆超額損失期貨商會向你追討。':''}`,'hot']);
  }
  $('repLessons').innerHTML=L.map(([t,c])=>`<li class="${c}">${t}</li>`).join('');
  const acts=[];
  if(S.cfg.carry&&eq<=0)acts.push(`<button class="btn-main" data-act="refill">重新入金 ${money(S.cfg.capital)} 元</button>`);
  else if(!(isSwing()&&!REAL.peekNext(true)))acts.push(`<button class="btn-main" data-act="next">下一個交易日${isReal()?`（${REAL.peekNext(isSwing())}）`:''}</button>`);
  if(r.bankrupt&&S.t<mk.N)acts.push('<button class="ghost" data-act="watch">看完今天的走勢</button>');
  acts.push('<button class="ghost" data-act="setup">換市場／設定</button>');
  acts.push('<button class="ghost" data-act="close">回到盤面</button>');
  $('repActions').innerHTML=acts.join('');
  $('sheet').hidden=false;
  requestAnimationFrame(()=>drawLine($('repChart'),S.eqCurve,S.startEq));
  $('repActions').querySelector('button').focus({preventScroll:true});
}
function hideSheet(){$('sheet').hidden=true}
$('repActions').addEventListener('click',e=>{
  const a=e.target.closest('[data-act]')?.dataset.act;if(!a)return;
  if(a==='next')realNextDay();
  else if(a==='refill'){resetCarry();save();if(isReal())REAL.advance(false);newDay();toast(`已重新入金 ${money(S.cfg.capital)} 元`)}
  else if(a==='setup')goSetup();
  else if(a==='watch'){S.spectate=true;S.running=true;hideSheet();render()}
  else hideSheet();
});

/* ---------- toast ---------- */
function toast(msg,kind=''){
  const el=document.createElement('div');el.className='toast '+kind;el.textContent=msg;
  const box=$('toasts');box.prepend(el);while(box.children.length>3)box.lastChild.remove();
  setTimeout(()=>el.remove(),kind==='news'?4200:2800);
}

/* ---------- wiring ---------- */
$('btnPlay').addEventListener('click',togglePlay);
$('btnSetup').addEventListener('click',goSetup);
$('qSwitch').addEventListener('click',()=>{if(isMobile())setPane('watch');else $('watch').querySelector('.w-row')?.focus()});
$('watch').addEventListener('click',e=>{
  const st=e.target.closest('[data-star]');if(st){const f=favs(),id=st.dataset.star,i=f.indexOf(id);if(i>=0)f.splice(i,1);else f.push(id);save();renderWatch();if(WF.f==='fav')applyWatch();return}
  const fb=e.target.closest('#wFilt button');if(fb){WF.f=fb.dataset.f;applyWatch();return}
  const r=e.target.closest('.w-row');if(r)selectInst(r.dataset.id,true);
});
$('watch').addEventListener('input',e=>{if(e.target.id==='wSearch'){WF.q=e.target.value;applyWatch()}});
$('watch').addEventListener('change',e=>{if(e.target.id==='wSort'){WF.sort=e.target.value;wSortTick=-1;applyWatch()}});
$('tabbar').addEventListener('click',e=>{const b=e.target.closest('[data-pane]');if(b)setPane(b.dataset.pane)});
function syncSpeed(){
  S.speed=SPEEDS[S.si]*S.tf;
  document.querySelectorAll('[data-si]').forEach(b=>{const i=+b.dataset.si;b.textContent=SPEEDS[i]*S.tf+'×';b.setAttribute('aria-pressed',i===S.si)});
  document.querySelectorAll('[data-tf]').forEach(b=>b.setAttribute('aria-pressed',+b.dataset.tf===S.tf));
}
document.querySelectorAll('[data-si]').forEach(b=>b.addEventListener('click',()=>{S.si=+b.dataset.si;syncSpeed()}));
$('winSeg').addEventListener('click',e=>{const b=e.target.closest('[data-win]');if(!b)return;S.win=+b.dataset.win;for(const x of $('winSeg').children)x.setAttribute('aria-pressed',x===b);drawChart()});
$('tfSeg').addEventListener('click',e=>{const f=e.target.closest('[data-tf]');if(!f)return;S.tf=+f.dataset.tf;syncSpeed();drawChart()});
const clampPx=(I,p)=>{const D=I.ser;return D.up!=null?Math.min(D.up,Math.max(D.dn,p)):p};
const setLots=n=>{const mk=S.mk;if(mk.id==='stock'&&S.form.lt==='O'){S.form.lots=Math.max(1,Math.min(999,Math.round(+n||1)));render();return}let v=Math.round((+n||mk.min)/mk.step)*mk.step;S.form.lots=rq(Math.max(mk.min,Math.min(mk.max,v)));render()};
$('ticket').addEventListener('click',e=>{
  const b=e.target.closest('button');if(!b||b.disabled)return;
  const mk=S.mk,I=sel(),f=S.form,seg=b.closest('[data-g]');
  if(seg){const g=seg.dataset.g,v=b.dataset.v;f[g]=v;
    if(g==='lt'){f.lots=v==='O'?Math.min(999,Math.max(1,f.lots<10?100:f.lots)):1;f.type='LMT';f.tif='ROD';f.px=mark(I);buildTicket();render();return}
    if(g==='type'){if(v==='STP')f.trig=defTrig(I);if(v==='LMT')f.px=mark(I);if(v==='MKT'&&mk.id==='fut'&&f.tif==='ROD')f.tif='IOC';if(mk.id==='fx')f.tif=v==='MKT'?'IOC':'ROD'}
    render();return}
  if(b.dataset.q){setLots(+b.dataset.q);return}
  if(b.dataset.qp){const D=I.ser,k=b.dataset.qp;f.type='LMT';if(mk.id==='fut'&&f.tif!=='ROD')f.tif='ROD';
    f.px=k==='up'?D.up:k==='dn'?D.dn:k==='ref'?D.ref:mark(I);render();return}
  const a=b.dataset.act;
  if(a==='trig+'){f.trig=clampPx(I,mk.up(I,mk.snap(I,f.trig)));render()}
  else if(a==='trig-'){f.trig=clampPx(I,mk.dn(I,mk.snap(I,f.trig)));render()}
  else if(a==='px+'){f.px=clampPx(I,mk.up(I,mk.snap(I,f.px)));render()}
  else if(a==='px-'){f.px=clampPx(I,mk.dn(I,mk.snap(I,f.px)));render()}
  else if(a==='lot+')setLots(f.lots+(f.lt==='O'&&mk.id==='stock'?10:mk.step<1?.1:1));
  else if(a==='lot-')setLots(f.lots-(f.lt==='O'&&mk.id==='stock'?10:mk.step<1?.1:1));
  else if(a==='submit')submit();
  else if(a==='buy'||a==='sell'){f.side=a==='buy'?'B':'S';submit(f.side)}
  else if(a==='flat')flatten();
  else if(a==='rev')reverse();
  else if(a==='tut')openTut();
});
$('ticket').addEventListener('change',e=>{
  const t=e.target,mk=S.mk,I=sel(),f=S.form;
  if(t.id==='f_px'){const v=parseFloat(t.value);if(!isNaN(v)&&v>0)f.px=clampPx(I,mk.snap(I,v));t.blur();render()}
  else if(t.id==='f_trig'){const v=parseFloat(t.value);if(!isNaN(v)&&v>0)f.trig=clampPx(I,mk.snap(I,v));t.blur();render()}
  else if(t.id==='f_lot'){setLots(parseFloat(t.value));t.blur()}
  else if(t.id==='f_sl'||t.id==='f_tp'){f[t.id==='f_sl'?'sl':'tp']=t.value.trim();render()}
});
$('pnl-ord').addEventListener('click',e=>{
  const b=e.target.closest('button');if(!b)return;
  if(b.dataset.cancel){const o=S.orders.find(x=>x.id===+b.dataset.cancel);if(o){ordClose(o,'cancelled','使用者刪單');toast(`委託回報 ${o.no}：刪單成功`);render()}}
  else if(b.dataset.mod){const o=S.orders.find(x=>x.id===+b.dataset.mod);if(o)openMod(o)}
  else if(b.dataset.ccancel){cancelCond(+b.dataset.ccancel,'使用者刪除');toast('條件單已刪除');render()}
});
$('pnl-pos').addEventListener('click',e=>{
  const c=e.target.closest('[data-close]');if(c){flatten(S.instMap[c.dataset.close]);return}
  const oc=e.target.closest('[data-oco]');if(oc){openOco(S.instMap[oc.dataset.oco]);return}
  const os=e.target.closest('[data-oddsell]');if(os){const I=S.instMap[os.dataset.oddsell],H=S.hold[I.id];selectInst(I.id,true);Object.assign(S.form,{lt:'O',side:'S',type:'LMT',tif:'ROD',lots:Math.max(1,Math.min(999,H.qty-oddPendingSell(I))),px:mark(I)});buildTicket();render();return}
  if(e.target.closest('[data-closeall]')){flattenAll();return}
  const card=e.target.closest('.pcard');if(card)selectInst(card.dataset.id,true);
});
$('posMini').addEventListener('click',()=>setPane('pos'));
$('posTabs').addEventListener('click',e=>{
  const t=e.target.closest('[data-tab]')?.dataset.tab;if(!t)return;S.ptab=t;
  for(const b of $('posTabs').children)b.setAttribute('aria-selected',b.dataset.tab===t);
  for(const k of ['pos','ord','fill','log','perf'])$('pnl-'+k).hidden=k!==t;
  if(t==='perf')renderPerf();
});
document.addEventListener('keydown',e=>{
  if(!$('tut').hidden){if(e.key==='Escape')closeTut();return}
  if(!$('dlg').hidden){if(e.key==='Escape')closeDlg();if(e.key==='Enter'&&dlgCtx){e.preventDefault();dlgCtx.kind==='mod'?applyMod():applyOco(false)}return}
  if($('game').hidden)return;
  if(e.target.matches('input,select,textarea')||e.metaKey||e.ctrlKey||e.altKey)return;
  if(!$('sheet').hidden){if(e.key==='Escape')hideSheet();return}
  const k=e.key.toLowerCase(),I=sel();
  if(k===' '){e.preventDefault();togglePlay()}
  else if(k==='b')execute(I,'B',S.form.lots,{type:'MKT',tif:'IOC',sl:S.form.sl,tp:S.form.tp});
  else if(k==='s')execute(I,'S',S.form.lots,{type:'MKT',tif:'IOC',sl:S.form.sl,tp:S.form.tp});
  else if(k==='f')flatten();
});
window.matchMedia('(max-width:1023.98px)').addEventListener?.('change',()=>{if(S.mk)setPane(isMobile()?S.pane:'trade')});

/* ---------- setup screen ---------- */
const SU=JSON.parse(JSON.stringify(S.cfg));SU.useBal=false;
const wan=n=>n>=10000&&n%10000===0?`${nf.format(n/10000)} 萬`:money(n);
const CAPS=[100000,500000,1000000,3000000,10000000],QUOTAS=[1000000,3000000,5000000,10000000],QUOTA_MAX=10000000,LEVS=[20,50,100,200,500];
const MDESC={stock:{t:'股票',s:'現股當沖',d:'10 大產業 30 檔，可先賣後買',lev:'槓桿＝額度 ÷ 本金'},
  fut:{t:'期貨',s:'台指期當沖',d:'大台、小台、微台、電子期、金融期',lev:'先天約 10–25 倍'},
  fx:{t:'外匯',s:'保證金交易',d:'EUR/USD、AUD/USD、USD/JPY、USD/CNH、USD/TWD',lev:'最高 1:500'}};
function pickHTML(items,cur,fmt=x=>x){return items.map(v=>`<button type="button" data-v="${v}" aria-pressed="${String(v)===String(cur)}">${fmt(v)}</button>`).join('')}
function renderSetup(){
  const m=SU.market,mk=MK[m];
  $('suMkts').innerHTML=Object.entries(MDESC).map(([k,o])=>`<button type="button" class="opt" data-m="${k}" aria-pressed="${k===m}"><b>${o.t}</b><small>${o.s}・${o.d}</small><span class="lev">${o.lev}</span></button>`).join('');
  $('suCapChips').innerHTML=pickHTML(CAPS,SU.useBal?'':SU.capital,wan);
  const ci=$('suCap');if(document.activeElement!==ci)ci.value=SU.capital;
  const bal=store.equity;
  $('suBal').innerHTML=bal>0&&(Math.round(bal)!==SU.capital||SU.useBal)?`<div class="pick text"><button type="button" id="suUseBal" aria-pressed="${SU.useBal}">沿用上次結餘 ${money(bal)} 元${Object.keys(store.hold||{}).length?`（含零股庫存 ${Object.keys(store.hold).length} 檔）`:''}</button></div>`:'';
  let cond='';
  if(m==='stock'){
    $('suCondLbl').textContent=REAL.status==='ready'?'交易方式與手續費':'當沖額度與手續費';
    const old_cond=`<div class="su-sub">券商核給的當沖額度決定你最多能買多少，和本金無關；所有股票共用這個額度，上限 1,000 萬元。買不起 1 張的高價股，可以改用零股。</div>
      <div class="pick" data-k="stock.quota">${pickHTML(QUOTAS,SU.stock.quota,wan)}</div>
      <div class="row"><label class="su-field"><span>自訂額度（元）</span><input type="number" id="suQuota" min="100000" max="10000000" step="100000" value="${SU.stock.quota}"></label>
      <label class="su-field"><span>手續費折扣</span><select id="suDisc">${[[1,'無折扣'],[.6,'6 折'],[.38,'3.8 折'],[.28,'2.8 折']].map(([v,t])=>`<option value="${v}" ${+SU.stock.disc===v?'selected':''}>${t}</option>`).join('')}</select></label>
      <label class="su-field"><span>每筆最低手續費</span><select id="suMin"><option value="20" ${SU.stock.minFee==20?'selected':''}>20 元</option><option value="1" ${SU.stock.minFee==1?'selected':''}>1 元</option></select></label></div>`;
    const swingPick=REAL.status==='ready'?`<div class="su-modes" data-k="stock.swing">${[[0,'當沖','收盤前全部沖銷，可用當沖額度放大槓桿、可先賣後買','高槓桿・快進快出'],[1,'波段投資','只用自有資金買現股，持股可以留倉過夜，隔天接續','不能槓桿・可留倉']].map(([v,t,d,tag])=>`<button type="button" class="opt mode${v?' new':''}" data-v="${v}" aria-pressed="${(SU.stock.swing?1:0)===v}"><b>${t}</b><small>${d}</small><span class="lev">${tag}</span></button>`).join('')}</div>`:'';
    const fees=`<div class="row"><label class="su-field"><span>手續費折扣</span><select id="suDisc">${[[1,'無折扣'],[.6,'6 折'],[.38,'3.8 折'],[.28,'2.8 折']].map(([v,t])=>`<option value="${v}" ${+SU.stock.disc===v?'selected':''}>${t}</option>`).join('')}</select></label>
      <label class="su-field"><span>每筆最低手續費</span><select id="suMin"><option value="20" ${SU.stock.minFee==20?'selected':''}>20 元</option><option value="1" ${SU.stock.minFee==1?'selected':''}>1 元</option></select></label></div>`;
    cond=REAL.status==='ready'&&SU.stock.swing?`${swingPick}<div class="su-sub">波段投資用自有資金買進現股，不能槓桿、不能先賣後買；持股可以留倉過夜，隔天接續。賣出證交稅 0.3%。持股在最新的交易日停止。</div>${fees}`
      :`${swingPick}`+old_cond;
  }else if(m==='fut'){
    $('suCondLbl').textContent='預設商品與保證金';
    cond=`<div class="su-sub">盤中可在觀察清單切換其他商品，保證金合併計算。</div><div class="su-cards">${Object.entries(CONTRACTS).map(([k,K])=>`<button type="button" class="opt" data-c="${k}" aria-pressed="${k===SU.fut.contract}"><b>${K.short} ${K.code}</b><small>每點 ${money(K.pv)} 元</small><small>原始保證金 ${money(K.im)}</small></button>`).join('')}</div>
      <label class="su-chk"><input type="checkbox" id="suDT" ${SU.fut.dayTrade?'checked':''}> 當沖保證金減半（只能當沖，收盤前要平倉）</label>`;
  }else{
    $('suCondLbl').textContent='預設貨幣對與槓桿';
    cond=`<div class="su-cards">${Object.entries(PAIRS).map(([k,P])=>`<button type="button" class="opt" data-p="${k}" aria-pressed="${k===SU.fx.pair}"><b>${P.code}</b><small>${P.name}・1 pip = ${P.pip}</small></button>`).join('')}</div>
      <div class="su-sub">槓桿越高，同樣本金能開的部位越大，被強制平倉的距離也越近。</div>
      <div class="pick" data-k="fx.lev">${pickHTML(LEVS,SU.fx.lev,v=>'1 : '+v)}</div>
      <div><button type="button" class="ghost tut-btn" id="suTut" style="width:auto">新手教學：一手與倍率怎麼算</button></div>`;
  }
  $('suCond').innerHTML=cond;
  $('suTLbl').textContent=mk.tLabel;
  $('suTemper').innerHTML=Object.entries(mk.T).filter(([k])=>k!=='real').map(([k,t])=>`<button type="button" data-t="${k}" aria-pressed="${k===SU[m].temper}">${t.label}</button>`).join('');
  $('suTDesc').textContent=mk.tDesc||'';
  if(m==='stock')realSetup();
  $('suCarry').checked=SU.carry;
  renderSetupSum();
  const H=store.history;
  $('suHist').innerHTML=H.length?`已模擬 ${H.length} 天，累積 <span class="${cls(H.reduce((a,h)=>a+h.net,0))}">${sgn(H.reduce((a,h)=>a+h.net,0))}</span> 元 <button class="ghost" id="suClear" type="button">清除紀錄</button>`:'';
}
function renderSetupSum(){
  const m=SU.market,cap=SU.useBal&&store.equity>0?store.equity:SU.capital;let rows=[],warn='';
  if(m==='stock'){
    const q=SU.stock.quota,lev=q/cap,c=(2*FEE*SU.stock.disc+DT_TAX)*100;
    rows=[['初始本金',money(cap)],['當沖額度',money(q)],['最大槓桿',lev.toFixed(1)+'×',lev>=3],['來回成本',`約 ${c.toFixed(3)}%`],['商品',REAL.status==='ready'?`市值前 ${REAL.data.stocks.length} 大真實股票`:'10 產業 × 3 檔'],['交易時段','09:00–13:30']];
    warn=`額度用滿時，持股整體只要反向 ${(100/lev).toFixed(1)}%，本金就全部賠光；利空新聞常讓同類股一起跌停。`;
    if(REAL.status==='ready'&&SU.stock.swing){
      rows=[['初始本金',money(cap)],['交易方式','波段投資（可留倉）'],['最大槓桿','1×（不能槓桿）'],['來回成本',`約 ${((2*FEE*SU.stock.disc+.003)*100).toFixed(3)}%`],['商品',`市值前 ${REAL.data.stocks.length} 大真實股票`],['交易時段','09:00–13:30']];
      warn='波段沒有槓桿，不會被強制平倉，但持股可能連續下跌，隔天開盤也可能直接跳空；賣出證交稅 0.3%，比當沖高。';
    }
  }else if(m==='fut'){
    const K=CONTRACTS[SU.fut.contract],req=K.im*(SU.fut.dayTrade?.5:1),lots=Math.floor(cap/req),cv=K.mid*K.pv,lev=lots*cv/cap;
    rows=[['初始本金',money(cap)],[`1 口${K.short}保證金`,money(req)],['最多可下',`${lots} 口`,lots===0],['1 口合約價值',`約 ${money(cv)}`],['滿倉槓桿',lots?lev.toFixed(1)+'×':'—',lev>=5],['指數動 1%',lots?`約 ${money(cv*.01*lots)} 元`:'—']];
    warn=lots?`滿倉 ${lots} 口${K.short}時，價格反向約 ${(cap*.75/(lots*K.pv)).toFixed(K.dig)} 點（${(cap*.75/(lots*cv)*100).toFixed(1)}%）就會被代沖銷。`:`本金不夠繳 1 口${K.short}的保證金，換小一點的商品或加本金。`;
  }else{
    const P=PAIRS[SU.fx.pair],lev=SU.fx.lev,mid=(P.lo+P.hi)/2,lotV=LOT*(P.base==='USD'?(P.quote==='TWD'?mid:USDTWD):mid*USDTWD);
    rows=[['初始本金',money(cap)],['槓桿',`1 : ${lev}`],['最大名目部位',money(cap*lev),lev>=100],[`1 手 ${P.code} 名目`,`約 ${money(lotV)}`],['1 手保證金',`約 ${money(lotV/lev)}`],['交易時段','16:00–23:00，20:30 CPI']];
    warn=`滿倉時價格反向 ${(100/lev*.5).toFixed(2)}% 就觸發強制平倉（保證金水平 50%），數據公布時一跳就可能跳過。`;
  }
  const tk=SU[m].temper,TT=MK[m].T[tk];
  if(m==='stock'&&REAL.status==='ready')rows.push(['模擬交易日',REAL.pickDay(SU.stock.date)]);
  else rows.push([MK[m].tLabel,TT?(TT.random?'隨機・收盤揭曉':TT.label):'—',!!(TT&&(TT.shock||TT.random))]);
  $('suSum').innerHTML=rows.map(([k,v,h])=>`<dt>${k}</dt><dd class="${h?'hot':''}">${v}</dd>`).join('');
  $('suWarn').textContent=warn;
}
$('setup').addEventListener('click',e=>{
  const b=e.target.closest('button');if(!b)return;
  if(b.id==='suGo'){startFromSetup();return}
  if(b.id==='suTut'){openTut();return}
  if(b.id==='suUseBal'){SU.useBal=!SU.useBal;renderSetup();return}
  if(b.id==='suClear'){if(b.dataset.arm){store.history=[];resetCarry();save();SU.useBal=false;renderSetup()}else{b.dataset.arm='1';b.textContent='再按一次確認'}return}
  if(b.dataset.m){SU.market=b.dataset.m;renderSetup();return}
  if(b.dataset.c){SU.fut.contract=b.dataset.c;renderSetup();return}
  if(b.dataset.p){SU.fx.pair=b.dataset.p;renderSetup();return}
  if(b.dataset.t){SU[SU.market].temper=b.dataset.t;renderSetup();return}
  const grp=b.closest('[data-k]');
  if(b.dataset.v!=null&&grp){const [a,k]=grp.dataset.k.split('.');SU[a][k]=+b.dataset.v;renderSetup();return}
  if(b.dataset.v!=null&&b.closest('#suCapChips')){SU.capital=+b.dataset.v;SU.useBal=false;renderSetup()}
});
$('setup').addEventListener('change',e=>{
  const t=e.target;
  if(t.id==='suCap'){SU.capital=Math.max(10000,Math.round(+t.value||DEF.capital));SU.useBal=false;renderSetup()}
  else if(t.id==='suQuota'){SU.stock.quota=Math.min(QUOTA_MAX,Math.max(100000,Math.round(+t.value||DEF.stock.quota)));if(+t.value>QUOTA_MAX)toast('當沖額度上限為 1,000 萬元','bad');renderSetup()}
  else if(t.id==='suDisc'){SU.stock.disc=+t.value;renderSetupSum()}
  else if(t.id==='suMin'){SU.stock.minFee=+t.value;renderSetupSum()}
  else if(t.id==='suDT'){SU.fut.dayTrade=t.checked;renderSetupSum()}
  else if(t.id==='suCarry'){SU.carry=t.checked}
});
function startFromSetup(){
  if(SU.market==='stock'&&REAL.status==='loading'){toast('真實股價載入中，請稍候再按一次','bad');return}
  const {useBal,...c}=SU;
  Object.assign(S.cfg,JSON.parse(JSON.stringify(c)));
  if(!(useBal&&store.equity>0))resetCarry();
  if(SU.market==='stock'&&REAL.on){
    if(SU.stock.swing)S.cfg.carry=true;
    const ds=REAL.data.dates,cont=SU.stock.swing&&useBal&&store.swing&&store.swingDay&&ds.includes(store.swingDay);
    if(cont){const i=ds.indexOf(store.swingDay)+1;REAL.day=i<=REAL.defIdx?ds[i]:store.swingDay}
    else REAL.setDay(SU.stock.date);
  }
  S.cfg.stock.date='';          // 不記住日期：每次開局預設都是最新的一天
  store.cfg=S.cfg;save();
  $('setup').hidden=true;$('game').hidden=false;
  S.pane='trade';
  newDay();window.scrollTo({top:0});
  let seen=false;try{seen=!!localStorage.getItem('dtsim:tutSeen')}catch(e){}
  if(S.mk.id==='fx'&&!seen)openTut();
}

/* ---------- forex tutorial ---------- */
const TC={pair:'EURUSD',lev:100,lots:10,cap:1000000,px:null};
const pairMid=k=>{const P=PAIRS[k];return +((P.lo+P.hi)/2).toFixed(P.dig-1)};
const inFxGame=()=>!$('game').hidden&&S.mk&&S.mk.id==='fx';
function openTut(){
  const g=inFxGame();
  TC.pair=g?sel().id:SU.fx.pair;TC.lev=g?S.cfg.fx.lev:SU.fx.lev;
  TC.cap=Math.round(g?equity():(SU.useBal&&store.equity>0?store.equity:SU.capital));
  TC.px=g?mark(sel()):pairMid(TC.pair);TC.lots=10;
  $('tcLots').value=TC.lots;$('tcCap').value=TC.cap;
  renderTut();$('tut').hidden=false;S.tutWasRunning=S.running;S.running=false;
  try{localStorage.setItem('dtsim:tutSeen','1')}catch(e){}
  $('tutClose').focus({preventScroll:true});
}
function closeTut(){$('tut').hidden=true;if(S.tutWasRunning){S.running=true;S.tutWasRunning=false}if(S.mk&&!$('game').hidden)render()}
const fq2=q=>(+q).toFixed(2).replace(/\.00$/,'');
const CCYN={EUR:'歐元',USD:'美元',AUD:'澳幣',JPY:'日圓',CNH:'人民幣',TWD:'台幣'};
function renderTut(){
  const P=PAIRS[TC.pair],p=TC.px,q=TC.lots,lev=TC.lev,cap=TC.cap;
  $('tcPair').innerHTML=Object.entries(PAIRS).map(([k,x])=>`<button type="button" data-tp="${k}" aria-pressed="${k===TC.pair}">${x.code}</button>`).join('');
  $('tcLev').innerHTML=LEVS.map(v=>`<button type="button" data-tl="${v}" aria-pressed="${v===lev}">1 : ${v}</button>`).join('');
  const px=$('tcPx');if(document.activeElement!==px){px.value=p.toFixed(P.dig-1);px.step=P.pip}
  const units=q*LOT;let notional,nF,pipTWD,pF;
  if(P.base!=='USD'){notional=units*p*USDTWD;nF=`${fq2(q)} × 100,000 ${CCYN[P.base]} × ${p} × ${USDTWD}（美元→台幣）`}
  else if(P.quote==='TWD'){notional=units*p;nF=`${fq2(q)} × 100,000 美元 × ${p}`}
  else{notional=units*USDTWD;nF=`${fq2(q)} × 100,000 美元 × ${USDTWD}（美元→台幣）`}
  if(P.quote==='USD'){pipTWD=units*P.pip*USDTWD;pF=`${fq2(q)} × 100,000 × ${P.pip} = ${money(units*P.pip)} 美元 × ${USDTWD}`}
  else if(P.quote==='TWD'){pipTWD=units*P.pip;pF=`${fq2(q)} × 100,000 × ${P.pip} 台幣`}
  else{pipTWD=units*P.pip/p*USDTWD;pF=`${fq2(q)} × 100,000 × ${P.pip} = ${money(units*P.pip)} ${CCYN[P.quote]} ÷ ${p} × ${USDTWD}`}
  const margin=notional/lev,lvl=cap/margin*100,realLev=notional/cap;
  const stopEq=margin*.5,pipsToStop=(cap-stopEq)/pipTWD,pctToStop=pipsToStop*P.pip/p*100;
  const lines=[['名目價值',nF,money(notional)+' 元'],['所需保證金',`${money(notional)} ÷ ${lev}`,money(margin)+' 元'],['每 1 pip 損益',pF,money(pipTWD)+' 元'],
    ['實際槓桿',`名目 ${money(notional)} ÷ 本金 ${money(cap)}`,realLev.toFixed(1)+'×'],['保證金水平',`本金 ${money(cap)} ÷ 保證金 ${money(margin)}`,margin>cap?'不足':Math.round(lvl)+'%'],
    ['距離強制平倉',`本金要賠到剩 ${money(stopEq)}（保證金的 50%）`,margin>cap?'—':`${Math.round(pipsToStop)} pips`]];
  let warn;
  if(margin>cap)warn=`<p class="risk danger">保證金 ${money(margin)} 元超過本金，這筆單送不出去。把手數降到 ${(Math.floor(cap*lev/(notional/q)*100)/100).toFixed(2)} 手以下，或提高倍率。</p>`;
  else warn=`<p class="risk ${pctToStop<1?'danger':pctToStop<3?'warn':''}">價格反向 ${Math.round(pipsToStop)} pips（約 ${pctToStop.toFixed(2)}%）就會被強制平倉。${P.code} 一天波動常見 ${['USDTWD','USDCNH'].includes(TC.pair)?.3:.6}% 左右，數據公布時可能一次跳數十 pips。</p>`;
  $('tcOut').innerHTML=lines.map(([k,f,v])=>`<div class="tc-line"><span>${k}</span><code>${f}</code><b>${v}</b></div>`).join('')+warn;
}
$('tut').addEventListener('click',e=>{
  const b=e.target.closest('button');
  if(e.target===$('tut')){closeTut();return}
  if(!b)return;
  if(b.id==='tutClose'||b.id==='tutDone'){closeTut();return}
  if(b.dataset.tp){TC.pair=b.dataset.tp;TC.px=inFxGame()&&S.instMap[TC.pair]?mark(S.instMap[TC.pair]):pairMid(TC.pair);renderTut()}
  if(b.dataset.tl){TC.lev=+b.dataset.tl;renderTut()}
});
$('tut').addEventListener('input',e=>{
  const t=e.target,v=parseFloat(t.value);if(isNaN(v)||v<=0)return;
  if(t.id==='tcLots')TC.lots=Math.max(.01,Math.round(v*100)/100);
  else if(t.id==='tcCap')TC.cap=Math.max(1000,v);
  else if(t.id==='tcPx')TC.px=v;
  renderTut();
});

/* ---------- loop ---------- */
let last=performance.now();
function frame(now){
  const dt=Math.min(.25,(now-last)/1000);last=now;
  if(S.running){
    S.acc+=dt*S.speed;let n=Math.floor(S.acc);S.acc-=n;
    while(n-->0&&S.running)step();
    render();
  }
  requestAnimationFrame(frame);
}
readColors();buildBook();syncSpeed();renderSetup();
new ResizeObserver(()=>drawChart()).observe($('chart').parentElement);
if(document.fonts)document.fonts.ready.then(()=>drawChart());
requestAnimationFrame(frame);
