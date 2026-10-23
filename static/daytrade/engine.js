/* 當沖模擬器｜交易引擎：盤面狀態、撮合、委託、條件單、零股、風控、收盤結算 */
'use strict';
/* ---------- state ---------- */
const SPEEDS=[1,5,10],PREV=30;
const S={cfg:store.cfg,speed:5,si:1,tf:1,win:60,running:false,acc:0,pane:'trade',ptab:'pos',
  form:{side:'B',type:'LMT',tif:'ROD',oc:'AUTO',lots:1,px:0,sl:'',tp:''},listDirty:true,newsDirty:true,newsUnread:0};
let oid=1;
const MINS=()=>Math.ceil(S.mk.N/60);
const hms=t=>{const s=(S.mk.start+t)%86400,h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;return `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(x).padStart(2,'0')}`};
const hm=t=>hms(t).slice(0,5);
const sel=()=>S.instMap[S.sel];
const fp=(p,I=sel())=>p==null||isNaN(p)?'—':S.mk.fmt(I,p);
const fpx=(p,I=sel())=>p==null||isNaN(p)?'—':S.mk.fmtAvg(I,p);
const fq=q=>S.mk.step<1?Math.abs(q).toFixed(2):String(Math.abs(q));
const tLabel=()=>S.hidden&&!S.ended?'？（隨機，收盤揭曉）':S.mk.T[S.key].label+(S.hidden?'（隨機）':'');
const pos=I=>S.pos[I.id]||(S.pos[I.id]={qty:0,avg:0,sl:null,tp:null});
const qtyOf=I=>S.pos[I.id]?.qty||0;
const isMobile=()=>window.matchMedia('(max-width:1023.98px)').matches;

function genPrevTail(ser){
  const r=mulberry32((ser.seed^0x2c1b3c6d)>>>0),n=PREV*60;
  // 以前兩小時的 1 分鐘報酬估計波動，去掉最大的 20%（避免新聞、黑天鵝等跳動把昨日尾盤也放大）
  const rs=[];for(let m=1;m*60<Math.min(ser.px.length-1,7200);m++)rs.push(Math.abs(Math.log(ser.px[m*60]/ser.px[(m-1)*60])));
  rs.sort((a,b)=>a-b);const keep=rs.slice(0,Math.max(1,Math.floor(rs.length*.8)));
  const s=Math.max(Math.sqrt(keep.reduce((a,x)=>a+x*x,0)/keep.length)/Math.sqrt(60),2e-5)*.9;
  const px=new Array(n+1);let x=Math.log(ser.ref);px[n]=ser.ref;const drift=gauss(r)*s*.05;
  for(let i=n-1;i>=0;i--){x-=drift+s*gauss(r);let p=ser.snap(Math.exp(x));if(ser.up!=null)p=Math.min(ser.up,Math.max(ser.dn,p));px[i]=p}
  let avg=0;const L=Math.min(ser.vol.length,3600);for(let i=1;i<L;i++)avg+=ser.vol[i];avg/=L;
  const out=[];
  for(let m=0;m<PREV;m++){const seg=px.slice(m*60,m*60+61);out.push({o:seg[0],h:Math.max(...seg),l:Math.min(...seg),c:seg[seg.length-1],v:avg*60*(1+m/PREV)*(.6+r()*.8)})}
  return out;
}

function newDay(){
  const mk=MK[S.cfg.market];S.mk=mk;
  const seed=(Math.random()*2**31)>>>0;S.seed=seed;
  let key=S.cfg[mk.id].temper;if(!mk.T[key])key=Object.keys(mk.T)[0];
  S.hidden=!!mk.T[key].random;
  if(S.hidden){const w=mk.T[key].w,rr=Math.random();let acc=0;key=Object.keys(w).find(k=>(acc+=w[k])>=rr)||Object.keys(w)[0]}
  if(mk.id==='stock'&&REAL.on){key='real';S.hidden=false}
  S.key=key;
  const g=mk.gen(seed,{...S.cfg[mk.id],temper:key});
  S.series=g.series;S.inst=g.inst;S.instMap=Object.fromEntries(g.inst.map(I=>[I.id,I]));S.news=g.news;
  S.ind=genInd(mulberry32(seed^0x1234567),MINS()+1);
  S.sel=mk.defaultSel(S.cfg[mk.id]);if(!S.instMap[S.sel])S.sel=g.inst[0].id;
  S.t=0;S.acc=0;S.running=false;S.ended=false;S.bankrupt=false;S.spectate=false;S.bankruptAt=null;
  const swingOn=mk.id==='stock'&&REAL.on&&!!S.cfg.stock.swing&&S.cfg.carry;
  if(!swingOn)store.swing=null;
  S.capital=S.cfg.carry&&store.equity>0?(store.swing&&store.swingBase!=null?store.swingBase:store.equity):S.cfg.capital;
  S.pos={};S.realized=0;S.fees=0;S.taxes=0;S.turnover=0;S.slip=0;S.maxSpread=0;
  S.orders=[];S.ords=[];S.conds=[];ordSeq=0;S.haltCount=0;S.fills=[];S.rounds=[];S.round={};S.liqs=[];S.pendingReport=null;S.stops=0;
  S.hold={};S.oddBuys=0;
  // 波段投資：昨天留倉的整股部位接續到今天（成本價不變，未實現損益跟著今天的真實開盤跳空）
  if(swingOn&&store.swing&&store.equity>0)for(const id in store.swing){
    const h=store.swing[id],I=S.instMap[id];
    if(!I){toast(`${id} 今天沒有交易資料，持股暫以成本計價並移出盤面`,'bad');continue}
    S.pos[id]={qty:h.qty,avg:h.avg,sl:null,tp:null};
    S.round[id]={id,dir:1,start:0,pnl:0,inQ:h.qty,inC:h.qty*h.avg,outQ:0,outC:0,maxQ:h.qty,mae:0,mfe:0};
  }
  S.startEq=S.capital;S.peak=S.capital;S.maxDD=0;S.maxLev=0;S.eqCurve=[S.capital];
  if(mk.id==='stock'&&S.cfg.carry&&store.equity>0)for(const id in store.hold||{}){const h=store.hold[id],I=S.instMap[id];if(I&&h.qty>0)S.hold[id]={qty:h.qty,avg:h.avg,dayRef:I.ser.ref,fq:0,fc:0}}
  for(const ser of S.series){const p0=ser.px[0];ser.hi=ser.lo=p0;ser.cumVol=ser.vol[0];ser.candles=new Array(MINS()).fill(null);ser.candles[0]={o:p0,h:p0,l:p0,c:p0,v:ser.vol[0]};ser.prev=genPrevTail(ser);
    ser.halt=null;ser.halts=[];ser.last=p0;ser.pvA=new Float64Array(VW);ser.vA=new Float64Array(VW);ser.vwPV=0;ser.vwV=0;vwAdd(ser,0,p0,ser.vol[0])}
  for(const n of S.news){n.shown=false;n.title=null}
  S.startEq=swingOn&&store.swing&&store.equity>0?store.equity:equity();   // 波段：以昨天收盤淨值為起點，開盤跳空也算今天的損益
  S.peak=S.startEq;S.eqCurve=[S.startEq];
  S.newsUnread=0;revealNews(0);
  Object.assign(S.form,{lt:'R',side:'B',type:mk.defType,tif:mk.defType==='MKT'?'IOC':'ROD',oc:'AUTO',lots:mk.dq,sl:'',tp:'',then:'MKT',trig:0});
  S.form.px=mark(sel());
  S.listDirty=true;S.newsDirty=true;
  buildWatch();buildTicket();syncMarketUI();syncViewSeg();hideSheet();render();
}

const inAuction=()=>S.mk.auction!=null&&S.t>=S.mk.auction&&S.t<S.mk.N;
const halted=I=>!!(I.ser.halt&&S.t<I.ser.halt.end);
function mark(I){const N=S.mk.N,D=I.ser;if(D.halt&&S.t<D.halt.end)return D.halt.last;if(S.mk.auction!=null&&S.t>=S.mk.auction&&S.t<N)return D.px[S.mk.auction-1];return D.px[Math.min(S.t,N)]}
const bookOf=I=>{const D=I.ser;return S.mk.book(I,D.halt&&S.t<D.halt.end?D.halt.trialT:Math.min(S.t,S.mk.N))};
function closePx(I,q){if(S.mk.id!=='fx')return mark(I);const b=bookOf(I);return q>0?b.bids[0].p:b.asks[0].p}
function unrealOf(I){const P=S.pos[I.id];return P&&P.qty?S.mk.pnl(I,P.avg,closePx(I,P.qty),P.qty):0}
function unreal(){let u=0;for(const I of S.inst)u+=unrealOf(I);return u}
// 零股庫存：qty＝昨日以前買進（可賣），fq／fc＝今天買進的股數與成本（不能當沖，最快明天賣）
function holdPnl(){let v=0;for(const id in S.hold){const H=S.hold[id],I=S.instMap[id];if(!I)continue;const m=mark(I);v+=H.qty*(m-H.dayRef)+H.fq*m-H.fc}return v}
const holdVal=()=>{let v=0;for(const id in S.hold){const H=S.hold[id],I=S.instMap[id];if(I)v+=(H.qty+H.fq)*mark(I)}return v};
const freshCost=()=>{let v=0;for(const id in S.hold)v+=S.hold[id].fc;for(const o of S.orders)if(o.odd&&o.side==='B')v+=o.qty*o.price;return v};
const equity=()=>S.capital+S.realized-S.fees-S.taxes+unreal()+holdPnl();
function totals(over){
  let ex=0,req=0,n=0;const mk=S.mk;
  for(const I of S.inst){let q=qtyOf(I),p=mark(I);if(over&&over.id===I.id){q=over.q;if(over.p!=null)p=over.p}if(!q)continue;n++;ex+=mk.value(I,p,q);req+=mk.req(I,q,p)}
  return{ex,req,n};
}
const canTrade=()=>!S.ended&&!S.bankrupt&&S.t<S.mk.N;
const instOfSer=ser=>S.inst.filter(I=>I.ser===ser);

/* ---------- engine ---------- */
const VW=300; // 前 5 分鐘成交量加權平均價
function vwAdd(ser,t,p,v){const k=t%VW;ser.vwPV-=ser.pvA[k];ser.vwV-=ser.vA[k];ser.pvA[k]=p*v;ser.vA[k]=v;ser.vwPV+=p*v;ser.vwV+=v}
function updCandle(ser,t,pOver,vOver){
  const p=pOver??ser.px[t],m=Math.min(MINS()-1,Math.floor(t/60)),c=ser.candles[m],v=vOver??ser.vol[t];
  if(c){c.h=Math.max(c.h,p);c.l=Math.min(c.l,p);c.c=p;c.v+=v}else ser.candles[m]={o:p,h:p,l:p,c:p,v};
  ser.hi=Math.max(ser.hi,p);ser.lo=Math.min(ser.lo,p);ser.cumVol+=v;ser.last=p;
  if(ser.pvA)vwAdd(ser,t,p,v);
}
function closePrint(ser){const N=S.mk.N,p=ser.px[N],m=MINS()-1;ser.candles[m]={o:p,h:p,l:p,c:p,v:ser.vol[N]};ser.cumVol+=ser.vol[N];ser.hi=Math.max(ser.hi,p);ser.lo=Math.min(ser.lo,p);ser.last=p}
// 股票瞬間價格穩定措施：可能成交價偏離前 5 分鐘加權平均價 ±3.5%，延緩撮合 2 分鐘，期間每 5 秒揭示試撮，結束後集合競價
function stockTick(ser,t){
  const mk=S.mk;
  if(ser.halt){
    if(t<ser.halt.end&&t<mk.auction){ser.halt.vol+=ser.vol[t];vwAdd(ser,t,0,0);if((t-ser.halt.start)%5===0)ser.halt.trialT=t;return}
    const p=ser.px[t],h=ser.halt;ser.halt=null;h.end=t;
    updCandle(ser,t,p,h.vol+ser.vol[t]);
    for(const I of instOfSer(ser))haltAuction(I,p);
    toast(`${instOfSer(ser)[0].name} 延緩撮合結束，集合競價成交 ${fp(p,instOfSer(ser)[0])}`,'news');
    return;
  }
  const p=ser.px[t],vw=ser.vwV>0?ser.vwPV/ser.vwV:p;
  if(t>=60&&t<mk.auction&&!ser.lock[t]&&!ser.lock[t-1]&&p<ser.up&&p>ser.dn&&Math.abs(p/vw-1)>.035){
    ser.halt={start:t,end:t+120,last:ser.last??ser.px[t-1],trialT:t,vol:ser.vol[t],vw};ser.halts.push(ser.halt);S.haltCount++;
    for(const I of instOfSer(ser)){
      for(const o of [...S.orders])if(o.inst===I.id&&o.mkt)ordClose(o,'cancelled','延緩撮合：留存的市價委託被刪除');
      toast(`${I.name} 觸發瞬間價格穩定措施：試撮價偏離前 5 分鐘均價 ${pct((p/vw-1)*100,1)}，延緩撮合 2 分鐘`,'bad');
    }
    return;
  }
  updCandle(ser,t);
}
function haltAuction(I,price){
  for(const o of [...S.orders]){
    if(o.inst!==I.id||o.odd)continue;
    if(!(o.side==='B'?o.price>=price-1e-12:o.price<=price+1e-12))continue;
    const nq=rq(qtyOf(I)+(o.side==='B'?o.qty:-o.qty));
    if(grows(I,nq)){const err=S.mk.check(I,nq,price);if(err){ordClose(o,'rejected',err);toast(`委託回報 ${o.no} 退單：${err}`,'bad');continue}}
    applyFill(I,o.side,o.qty,price,'延緩撮合後集合競價',o);
  }
}
function newsTitle(n,t){
  const k=Object.keys(n.ind).find(x=>x!=='dxy');let v='',d='';
  if(k){const D=IND[k];v=indVal(k,t).toFixed(D.dig);d=Math.abs(n.ind[k]).toFixed(1)}
  return n.tpl[n.sign>0?'up':'dn'].replace('{v}',v).replace('{d}',d);
}
function revealNews(t){
  for(const n of S.news){
    if(n.shown||n.i>t)continue;
    n.shown=true;n.title=newsTitle(n,t);n.seenAt=t;S.newsUnread++;S.newsDirty=true;
    if(t>0)toast(`【${n.cat}】${n.title}`,'news');
  }
}
function step(){
  const mk=S.mk,N=mk.N;
  if(S.t>=N)return;
  S.t++;const t=S.t;
  for(const ser of S.series){
    if(mk.id==='stock'){if(t<mk.auction)stockTick(ser,t);else if(t===mk.auction&&ser.halt)stockTick(ser,t);if(t===N)closePrint(ser)}
    else updCandle(ser,t);
  }
  if(mk.id==='fx'){for(const I of S.inst)S.maxSpread=Math.max(S.maxSpread,mk.book(I,t).spread)}
  revealNews(t);
  if(S.spectate){if(t>=N)S.running=false;return}
  if(!inAuction())matchPending();
  matchOdd();
  if(mk.id==='fx')checkStops();
  if(!inAuction())checkConds();
  if(t===N&&mk.auction!=null)auctionMatch();
  trackRounds();
  checkRisk();
  if(t%60===0)S.eqCurve.push(equity());
  if(t===N&&!S.ended)endDay();
}

/* ---------- order records ---------- */
let ordSeq=0;
const TYPE_N={MKT:'市價',LMT:'限價',MWP:'範圍市價'};
const STATUS_N={working:'委託中',partial:'部分成交',filled:'完全成交',cancelled:'已刪單',rejected:'退單',expired:'已失效'};
function newOrd(I,side,q,o,extra={}){
  const r={id:oid++,no:`${{stock:'S',fut:'F',fx:'X'}[S.mk.id]}${String(++ordSeq).padStart(4,'0')}`,inst:I.id,side,qty0:q,qty:q,filled:0,fillCost:0,
    type:o.type||'MKT',price:o.price??null,tif:o.tif||'ROD',t:S.t,status:'working',note:'',src:o.src||'',sl:o.sl,tp:o.tp,...extra};
  S.ords.push(r);S.listDirty=true;return r;
}
function ordClose(r,status,reason){r.status=status;r.reason=reason;r.tEnd=S.t;S.orders=S.orders.filter(x=>x!==r);S.listDirty=true}
const ordTxt=r=>{const I=S.instMap[r.inst];return`${r.no} ${I.name} ${r.side==='B'?'買':'賣'} ${fq(r.qty0)} ${S.mk.unit} ${r.type==='LMT'?fp(r.price,I):TYPE_N[r.type]} ${r.tif}`};

function applyFill(I,side,q,price,note,ord){
  const mk=S.mk,{fee,tax}=mk.costs(I,side,q,price),P=pos(I);
  const signed=side==='B'?q:-q,q0=P.qty;let realized=0;
  let R=S.round[I.id];
  if(q0===0){R=S.round[I.id]={id:I.id,dir:Math.sign(signed),start:S.t,pnl:0,inQ:0,inC:0,outQ:0,outC:0,maxQ:0,mae:0,mfe:0}}
  if(q0===0||Math.sign(q0)===Math.sign(signed)){
    P.avg=(P.avg*Math.abs(q0)+price*q)/(Math.abs(q0)+q);P.qty=rq(q0+signed);R.inQ+=q;R.inC+=q*price;
  }else{
    const cq=Math.min(Math.abs(q0),q);realized=mk.pnl(I,P.avg,price,cq*Math.sign(q0));R.outQ+=cq;R.outC+=cq*price;
    P.qty=rq(q0+signed);
    if(Math.abs(P.qty)<1e-9){P.qty=0;P.avg=0;P.sl=P.tp=null}else if(q>cq+1e-9){P.avg=price;P.sl=P.tp=null}
  }
  const ref=I.ser.px[Math.min(S.t,mk.N)];
  S.slip+=Math.abs(price-ref)*mk.uv(I,price)*q;
  S.realized+=realized;S.fees+=fee;S.taxes+=tax;S.turnover+=mk.value(I,price,q);
  R.pnl+=realized-fee-tax;R.maxQ=Math.max(R.maxQ,Math.abs(P.qty));R.mae=Math.min(R.mae,R.pnl+unrealOf(I));R.mfe=Math.max(R.mfe,R.pnl+unrealOf(I));
  if(q0!==0&&(P.qty===0||Math.sign(P.qty)!==Math.sign(q0))){
    R.end=S.t;R.how=note;S.rounds.push(R);
    S.round[I.id]=null;
    if(P.qty!==0){const rem=Math.abs(P.qty);S.round[I.id]={id:I.id,dir:Math.sign(P.qty),start:S.t,pnl:0,inQ:rem,inC:rem*price,outQ:0,outC:0,maxQ:rem,mae:0,mfe:0}}
    for(const c of S.conds)if(c.status==='armed'&&c.inst===I.id&&c.reduce&&P.qty===0){c.status='cancelled';c.reason='部位已平倉，自動取消'}
  }
  if(ord){ordFill(ord,q,price);if(ord.status==='filled')ordClose(ord,'filled','')}
  S.fills.push({t:S.t,id:I.id,side,qty:q,price,fee,tax,pnl:realized,note,no:ord?.no||''});
  S.listDirty=true;
  const costTxt=mk.id==='fx'?'':`　手續費 ${money(fee)}${tax?`、${mk.taxName} ${money(tax)}`:''}`;
  toast(`成交回報${ord?' '+ord.no:''}　${I.name} ${side==='B'?'買進':'賣出'} ${fq(q)} ${mk.unit} @ ${fpx(price,I)}${costTxt}`,side==='B'?'b':'s');
}
function ordFill(r,q,price){r.filled=rq(r.filled+q);r.fillCost+=q*price;r.qty=rq(r.qty0-r.filled);r.status=r.qty<=1e-9?'filled':'partial'}
function trackRounds(){
  for(const I of S.inst){const R=S.round[I.id];if(!R||!qtyOf(I))continue;const cur=R.pnl+unrealOf(I);if(cur<R.mae)R.mae=cur;if(cur>R.mfe)R.mfe=cur}
}

function walk(I,side,q,cap,slip){
  const mk=S.mk,D=I.ser,b=mk.book(I,S.t),lv=side==='B'?b.asks:b.bids;
  let rem=q,cost=0,lastP=null;
  for(const L of lv){if(side==='B'?L.p>cap+1e-12:L.p<cap-1e-12)break;const take=Math.min(rem,L.q);cost+=take*L.p;rem=rq(rem-take);lastP=L.p;if(rem<=0)break}
  if(rem>0&&slip&&lastP!==null){
    const th=D.sp?D.sp[Math.min(S.t,mk.N)]:1;let p=lastP;for(let k=0;k<Math.ceil(2*th);k++)p=side==='B'?mk.up(I,p):mk.dn(I,p);
    if(D.up!=null)p=Math.min(D.up,Math.max(D.dn,p));
    if(side==='B'?p<=cap+1e-12:p>=cap-1e-12){cost+=rem*p;rem=0}
  }
  return{filled:rq(q-Math.max(0,rem)),cost,rem:Math.max(0,rq(rem)),lv};
}
const grows=(I,nq)=>Math.abs(nq)>Math.abs(qtyOf(I))+1e-9;
function reject(r,msg){ordClose(r,'rejected',msg);toast(`委託回報 ${r.no} 退單：${msg}`,'bad');return false}

function execute(I,side,q,o={}){
  if(!canTrade())return false;
  const mk=S.mk,D=I.ser;q=rq(q);
  if(q<mk.min)return false;
  const q0=qtyOf(I);
  if(o.oc==='CLOSE'){
    if(!q0||(side==='B')===(q0>0)){toast('沒有可平倉的反向部位，請改選「自動」或「新倉」','bad');return false}
    q=Math.min(q,Math.abs(q0));
  }
  if(o.oc==='OPEN'&&q0&&(side==='B')!==(q0>0)){toast('已有反向部位：新倉會直接沖銷，請改選「自動」或「平倉」','bad');return false}
  const nq=rq(q0+(side==='B'?q:-q));
  const type=o.type||'MKT',tif=o.tif||(type==='MKT'?'IOC':'ROD');
  let limit=type==='LMT'?mk.snap(I,o.price):null;
  if(type==='MWP'){const ref=mark(I),band=Math.max(mk.tick(I,ref)*5,ref*.003);limit=mk.snap(I,side==='B'?ref+band:ref-band);if(D.up!=null)limit=Math.min(D.up,Math.max(D.dn,limit))}
  const r=newOrd(I,side,q,{...o,type,tif,price:limit});
  if(limit!=null&&D.up!=null&&(limit>D.up||limit<D.dn))return reject(r,`價格須介於跌停 ${fp(D.dn,I)} 與漲停 ${fp(D.up,I)} 之間`);
  if(halted(I)){
    if(type!=='LMT'||tif!=='ROD')return reject(r,'延緩撮合中，只接受 ROD 限價委託；市價、IOC、FOK 一律退單');
    if(grows(I,nq)){const err=mk.check(I,nq,limit);if(err)return reject(r,err)}
    r.note='延緩撮合中，結束後集合競價';S.orders.push(r);toast(`委託回報 ${r.no}：委託成功，等待延緩撮合結束`);render();return true;
  }
  if(inAuction()){
    if(grows(I,nq)){const err=mk.check(I,nq,limit??mark(I));if(err)return reject(r,err)}
    r.note='收盤集合競價，13:30 撮合';S.orders.push(r);toast(`委託回報 ${r.no}：委託成功，13:30 收盤一次撮合`);render();return true;
  }
  const isMkt=type==='MKT';
  const cap=isMkt?(side==='B'?(D.up??Infinity):(D.dn??-Infinity)):limit;
  const b=mk.book(I,S.t),lv=side==='B'?b.asks:b.bids;
  const est=lv.length?lv[0].p:(isFinite(cap)?cap:mark(I));
  if(grows(I,nq)){const err=mk.check(I,nq,est);if(err)return reject(r,err)}
  if(tif==='FOK'){const dry=walk(I,side,q,cap,isMkt);if(dry.rem>0)return reject(r,'FOK：無法立即全部成交，整筆取消')}
  const w=walk(I,side,q,cap,isMkt);
  if(w.filled>0){applyFill(I,side,w.filled,w.cost/w.filled,TYPE_N[type]+(tif!=='ROD'?' '+tif:'')+(o.src?`（${o.src}）`:''),r);setStops(I,o)}
  if(w.rem>0){
    if(tif==='ROD'){
      r.mkt=isMkt;r.price=cap;r.note=isMkt?(side==='B'?'漲停鎖死，以漲停價排隊':'跌停鎖死，以跌停價排隊'):'限價掛單';
      S.orders.push(r);S.listDirty=true;
      if(isMkt)toast(`委託回報 ${r.no}：${side==='B'?'漲停鎖死，買不到，改以漲停價排隊':'跌停鎖死，賣不掉，改以跌停價排隊'}`,'bad');
      else if(!w.filled)toast(`委託回報 ${r.no}：委託成功，${I.name} ${side==='B'?'買':'賣'} ${fq(q)} @ ${fp(cap,I)} 掛單中`);
    }else{ordClose(r,'cancelled',`${tif} 剩餘 ${fq(w.rem)} 未成交，自動取消`);toast(`委託回報 ${r.no}：${tif} 剩餘 ${fq(w.rem)} ${mk.unit}未成交，已自動取消`,'bad')}
  }
  checkRisk();render();return true;
}
function setStops(I,o){
  if(S.mk.id!=='fx')return;const P=pos(I);if(!P.qty)return;
  const sl=parseFloat(o.sl),tp=parseFloat(o.tp);
  if(!isNaN(sl))P.sl=I.sn(sl);if(!isNaN(tp))P.tp=I.sn(tp);
}
function tryMatch(o){
  const mk=S.mk,I=S.instMap[o.inst];if(o.odd||halted(I))return;
  const b=mk.book(I,S.t);let price=null;
  if(o.side==='B'){const a=b.asks[0];if(a&&a.p<=o.price+1e-12)price=Math.min(o.price,a.p)}
  else{const bb=b.bids[0];if(bb&&bb.p>=o.price-1e-12)price=Math.max(o.price,bb.p)}
  if(price==null)return;
  const nq=rq(qtyOf(I)+(o.side==='B'?o.qty:-o.qty));
  if(grows(I,nq)){const err=mk.check(I,nq,price);if(err){reject(o,'觸價時'+err);return}}
  applyFill(I,o.side,o.qty,price,o.mkt?'排隊成交':'限價',o);setStops(I,o);
}
function matchPending(){for(const o of [...S.orders])tryMatch(o)}
function checkStops(){
  for(const I of S.inst){
    const P=S.pos[I.id];if(!P||!P.qty||(P.sl==null&&P.tp==null))continue;
    const b=bookOf(I),px=P.qty>0?b.bids[0].p:b.asks[0].p;let hit=null;
    if(P.qty>0){if(P.sl!=null&&px<=P.sl)hit='停損 SL';else if(P.tp!=null&&px>=P.tp)hit='停利 TP'}
    else{if(P.sl!=null&&px>=P.sl)hit='停損 SL';else if(P.tp!=null&&px<=P.tp)hit='停利 TP'}
    if(hit){const side=P.qty>0?'S':'B',q=Math.abs(P.qty),r=newOrd(I,side,q,{type:'MKT',tif:'IOC',src:hit}),w=walk(I,side,q,side==='B'?Infinity:-Infinity,true);applyFill(I,side,q,w.cost/q,`${hit}觸發`,r);S.stops++}
  }
}

/* ---------- 盤中零股 ---------- */
// 09:00–13:30 委託，09:10 起每 5 秒集合競價一次；只收限價 ROD、不能改價；不能當沖，今天買的最快明天賣；賣出證交稅 0.3%
const ODD_TAX=0.003,ODD_START=600;
function oddCosts(side,sh,p){const amt=p*sh,c=S.cfg.stock;return{amt,fee:Math.max(c.minFee,Math.floor(amt*FEE*c.disc)),tax:side==='S'?Math.floor(amt*ODD_TAX):0}}
const holdOf=I=>S.hold[I.id]||{qty:0,avg:0,dayRef:I.ser.ref,fq:0,fc:0};
const oddPendingSell=I=>S.orders.filter(o=>o.odd&&o.inst===I.id&&o.side==='S').reduce((a,o)=>a+o.qty,0);
function submitOdd(I,side,sh,price){
  if(!canTrade())return false;
  const mk=S.mk,D=I.ser;sh=Math.round(sh);
  if(!(sh>=1&&sh<=999))return toast('零股一次 1～999 股','bad'),false;
  const px=mk.snap(I,price);
  const r=newOrd(I,side,sh,{type:'LMT',tif:'ROD',price:px,src:'零股'},{odd:true});
  if(px>D.up||px<D.dn)return reject(r,`價格須介於跌停 ${fp(D.dn,I)} 與漲停 ${fp(D.up,I)} 之間`);
  if(side==='B'){const need=sh*px+oddCosts('B',sh,px).fee,avail=equity()-freshCost();if(need>avail)return reject(r,`零股要用自有資金全額買進，不能用當沖額度：需 ${money(need)} 元，可用 ${money(Math.max(0,avail))} 元`)}
  else{const H=holdOf(I),can=H.qty-oddPendingSell(I);if(sh>can)return reject(r,H.fq&&can<=0?'零股不能當沖：今天買的最快明天才能賣':`可賣零股只有 ${Math.max(0,can)} 股（今天買的 ${H.fq} 股要明天才能賣）`)}
  r.note=S.t<ODD_START?'盤中零股：09:10 首次撮合':'盤中零股：每 5 秒集合競價';S.orders.push(r);
  toast(`委託回報 ${r.no}：零股委託成功，${I.name} ${side==='B'?'買':'賣'} ${sh} 股 @ ${fp(px,I)}`);
  render();return true;
}
function matchOdd(){
  if(S.mk.id!=='stock'||S.t<ODD_START||S.t%5)return;
  for(const o of [...S.orders]){
    if(!o.odd)continue;const I=S.instMap[o.inst];if(halted(I))continue;
    const p=mark(I);if(o.side==='B'?o.price<p-1e-12:o.price>p+1e-12)continue;
    fillOdd(I,o.side,o.qty,p,o);
  }
}
function fillOdd(I,side,sh,p,o){
  const {amt,fee,tax}=oddCosts(side,sh,p);
  const H=S.hold[I.id]||(S.hold[I.id]={qty:0,avg:0,dayRef:I.ser.ref,fq:0,fc:0});let pnl=0;
  if(side==='B'){H.avg=(H.avg*(H.qty+H.fq)+p*sh)/(H.qty+H.fq+sh);H.fq+=sh;H.fc+=amt;S.oddBuys+=sh}
  else{S.realized+=sh*(p-H.dayRef);pnl=sh*(p-H.avg);H.qty-=sh;if(H.qty+H.fq<=0)delete S.hold[I.id]}
  S.fees+=fee;S.taxes+=tax;S.turnover+=amt;
  ordFill(o,sh,p);ordClose(o,'filled','');
  S.fills.push({t:S.t,id:I.id,side,qty:sh,price:p,fee,tax,pnl,note:'盤中零股',no:o.no,odd:true});S.listDirty=true;
  toast(`成交回報 ${o.no}　${I.name} 零股${side==='B'?'買進':'賣出'} ${sh} 股 @ ${fp(p,I)}　手續費 ${money(fee)}${tax?`、證交稅 ${money(tax)}`:''}`,side==='B'?'b':'s');
}

/* ---------- conditional orders ---------- */
// kind: TOUCH（觸價／停損單）、TRAIL（移動停損）；then：觸發後送出的委託
function addCond(I,c){
  const r={id:oid++,no:`C${String(++ordSeq).padStart(4,'0')}`,inst:I.id,status:'armed',t:S.t,...c};
  S.conds.push(r);S.listDirty=true;return r;
}
function condBasis(I,side){if(S.mk.id!=='fx')return mark(I);const b=bookOf(I);return side==='B'?b.asks[0].p:b.bids[0].p}
function checkConds(){
  for(const c of S.conds){
    if(c.status!=='armed')continue;const I=S.instMap[c.inst];if(halted(I))continue;
    const p=condBasis(I,c.side);
    if(c.reduce){const q=qtyOf(I);if(!q||(c.side==='B')===(q>0)){c.status='cancelled';c.reason='部位已平倉，自動取消';S.listDirty=true;continue}}
    if(c.kind==='TRAIL'){
      if(c.side==='S'){c.ext=Math.max(c.ext,p);c.trig=S.mk.snap(I,c.ext-c.dist)}else{c.ext=Math.min(c.ext,p);c.trig=S.mk.snap(I,c.ext+c.dist)}
    }
    const hit=c.dir==='>='?p>=c.trig-1e-12:p<=c.trig+1e-12;
    if(!hit)continue;
    c.status='triggered';c.tHit=S.t;c.pHit=p;S.listDirty=true;
    for(const x of S.conds)if(x!==c&&x.group&&x.group===c.group&&x.status==='armed'){x.status='cancelled';x.reason=`二擇一：${c.label}已觸發`}
    let q=c.qty;if(c.reduce)q=Math.min(q,Math.abs(qtyOf(I)));
    toast(`條件單 ${c.no} 觸發：${I.name} ${c.label}（${S.mk.id==='fx'?(c.side==='B'?'賣價':'買價'):'成交價'} ${fp(p,I)}）`,'news');
    const n0=S.ords.length;execute(I,c.side,q,{type:c.then.type,price:c.then.price,tif:c.then.type==='LMT'?'ROD':'IOC',src:c.label});c.ord=S.ords[n0]||null;
  }
}
function cancelCond(id,why='已刪除'){const c=S.conds.find(x=>x.id===id);if(c&&c.status==='armed'){c.status='cancelled';c.reason=why;S.listDirty=true}}
function auctionMatch(){
  for(const o of [...S.orders]){
    if(o.odd){ordClose(o,'expired','盤中零股未成交，13:30 失效（不會自動轉盤後零股）');continue}
    const I=S.instMap[o.inst],close=I.ser.px[S.mk.N];
    const ok=o.type==='MKT'||(o.side==='B'?o.price>=close:o.price<=close);
    if(ok)applyFill(I,o.side,o.qty,close,'收盤撮合',o);else ordClose(o,'expired','收盤未成交');
  }
  S.listDirty=true;
}
function forceCloseAll(note){
  for(const I of S.inst){
    const q0=qtyOf(I);if(!q0)continue;
    const D=I.ser,side=q0>0?'S':'B',qq=Math.abs(q0),r=newOrd(I,side,qq,{type:'MKT',tif:'IOC',src:note});
    const w=walk(I,side,qq,side==='B'?(D.up??Infinity):(D.dn??-Infinity),true);
    if(w.filled>0)applyFill(I,side,w.filled,w.cost/w.filled,note,r);
    if(w.rem>0)applyFill(I,side,w.rem,side==='S'?D.dn:D.up,'鎖停板無法成交，以停板價結算（實際可能更差）',r);
  }
}
function cancelAllOrders(why){for(const o of [...S.orders])ordClose(o,'cancelled',why);for(const c of S.conds)if(c.status==='armed'){c.status='cancelled';c.reason=why}S.listDirty=true}
function checkRisk(){
  if(S.ended)return;
  const mk=S.mk,T=totals();let eq=equity();
  S.peak=Math.max(S.peak,eq);S.maxDD=Math.max(S.maxDD,S.peak>0?(S.peak-eq)/S.peak:0);
  if(T.ex>0)S.maxLev=Math.max(S.maxLev,eq>0?T.ex/eq:999);
  if(T.n&&mk.id!=='stock'&&eq<=mk.thr(T)){
    cancelAllOrders('強制平倉前刪除');
    forceCloseAll(mk.id==='fut'?'代沖銷（風險指標低於 25%）':'強制平倉（保證金水平低於 50%）');
    S.liqs.push(S.t);S.listDirty=true;S.running=false;
    toast(`${hm(S.t)} ${mk.id==='fut'?'期貨商代沖銷所有部位':'平台強制平倉所有部位'}，已暫停模擬`,'bad');
    eq=equity();
  }
  if(eq<=0&&!S.bankrupt){
    S.bankrupt=true;S.bankruptAt=S.t;cancelAllOrders('淨值歸零');
    forceCloseAll('淨值歸零，強制平倉');
    endDay();
  }
}
function endDay(){
  if(S.ended)return;
  const mk=S.mk;S.ended=true;S.running=false;
  const settle=[],swing=isSwing();
  for(const I of S.inst){const q=qtyOf(I);if(!q||swing)continue;const close=I.ser.px[mk.N];settle.push({I,qty:q,close,notional:mk.value(I,close,q)})}
  const eqBefore=equity();
  for(const o of [...S.orders])ordClose(o,'expired','收盤失效');
  for(const c of S.conds)if(c.status==='armed'){c.status='cancelled';c.reason='收盤失效'}
  for(const s of settle)applyFill(s.I,s.qty>0?'S':'B',Math.abs(s.qty),s.close,mk.id==='stock'?'收盤留倉，示意結算':mk.id==='fut'?'收盤未平倉，示意結算':'時段結束，示意平倉');
  S.eqCurve.push(equity());
  const eq=equity(),net=eq-S.startEq,wins=S.rounds.filter(r=>r&&r.pnl>0).length;
  const traded=new Set(S.fills.map(f=>f.id)).size;
  const rec={n:store.history.length+1,mkt:mk.id,name:traded?`${traded} 檔商品`:'未交易',sub:traded?`${traded} 檔`:'',temper:mk.T[S.key].label+(S.hidden?'（隨機）':''),capital:S.startEq,net,gross:S.realized,fees:S.fees,taxes:S.taxes,slip:S.slip,rounds:S.rounds.length,wins,maxLev:S.maxLev,turnover:S.turnover,bankrupt:S.bankrupt,liqs:S.liqs.length,stops:S.stops,endEq:eq};
  if(mk.id==='stock'){
    if(S.cfg.carry&&eq>0){store.px=Object.fromEntries(S.inst.map(I=>[I.id,I.ser.px[mk.N]]));store.hold={};for(const id in S.hold){const H=S.hold[id];const q=H.qty+H.fq;if(q>0)store.hold[id]={qty:q,avg:H.avg}}}
    else{store.hold={};store.px={}}
  }
  if(swing){
    const held=S.inst.filter(I=>qtyOf(I)>0);
    store.swing=Object.fromEntries(held.map(I=>[I.id,{qty:qtyOf(I),avg:S.pos[I.id].avg}]));
    store.swingBase=eq>0?eq-unreal():null;store.swingDay=mk.realDay;
    rec.swing=true;rec.held=held.length;rec.heldVal=held.reduce((a,I)=>a+mk.value(I,mark(I),qtyOf(I)),0);
    if(eq<=0)store.swing=null;
  }else store.swing=null;
  rec.holdVal=mk.id==='stock'?holdVal():0;
  store.history.push(rec);store.equity=eq;save();
  if(typeof syncSwingUI==='function')syncSwingUI();
  if(!S.silentEnd)S.pendingReport={rec,settle,eqBefore,traded};
  S.listDirty=true;render();
}

/* ---------- actions ---------- */
function submit(sideOverride){
  const f=S.form,I=sel(),side=sideOverride||f.side;
  if(S.mk.id==='stock'&&f.lt==='O')return submitOdd(I,side,f.lots,f.px);
  if(f.type==='STP')return submitCond(I,side);
  return execute(I,side,f.lots,{type:f.type,price:f.px,tif:f.tif,oc:f.oc,sl:f.sl,tp:f.tp});
}
function condLabel(I,side,trig,now){
  const up=trig>now;
  if(S.mk.id==='fut')return side==='B'?(up?'停損買（STP）':'觸價買（MIT）'):(up?'觸價賣（MIT）':'停損賣（STP）');
  if(S.mk.id==='fx')return side==='B'?'Buy Stop':'Sell Stop';
  return side==='B'?(up?'突破買進':'拉回買進'):(up?'觸價賣出':'停損賣出');
}
function submitCond(I,side){
  if(!canTrade())return false;
  const mk=S.mk,f=S.form,trig=mk.snap(I,f.trig),now=condBasis(I,side);
  if(!(trig>0))return toast('請輸入觸發價','bad'),false;
  if(mk.id==='fx'){
    if(side==='B'&&trig<=now)return toast(`Buy Stop 觸發價要高於目前賣價 ${fp(now,I)}`,'bad'),false;
    if(side==='S'&&trig>=now)return toast(`Sell Stop 觸發價要低於目前買價 ${fp(now,I)}`,'bad'),false;
  }
  if(Math.abs(trig-now)<1e-12)return toast('觸發價等於現價，請直接下單','bad'),false;
  const then=f.then==='LMT'?{type:'LMT',price:mk.snap(I,f.px)}:{type:'MKT'};
  const label=condLabel(I,side,trig,now);
  const c=addCond(I,{side,qty:f.lots,kind:'TOUCH',trig,dir:trig>now?'>=':'<=',then,label});
  toast(`條件單 ${c.no} 已設定：${I.name} ${label}，${mk.id==='fx'?'價格':'成交價'} ${c.dir==='>='?'≥':'≤'} ${fp(trig,I)} 時送出${then.type==='LMT'?`限價 ${fp(then.price,I)}`:'市價'}${side==='B'?'買進':'賣出'} ${fq(f.lots)} ${mk.unit}`);
  render();return true;
}
function flatten(I=sel()){
  if(!canTrade())return;
  let had=false;
  for(const o of [...S.orders])if(o.inst===I.id){ordClose(o,'cancelled','平倉這檔：刪除掛單');had=true}
  for(const c of S.conds)if(c.status==='armed'&&c.inst===I.id){c.status='cancelled';c.reason='平倉這檔：刪除';had=true}
  S.listDirty=true;
  const q=qtyOf(I);
  if(!q){toast(had?'已刪除這檔的委託與條件單':'這檔目前沒有部位');render();return}
  execute(I,q>0?'S':'B',Math.abs(q),{type:'MKT',tif:'IOC',src:'平倉'});
}
function flattenAll(){if(!canTrade())return;cancelAllOrders('全部平倉：刪除');for(const I of S.inst)if(qtyOf(I))execute(I,qtyOf(I)>0?'S':'B',Math.abs(qtyOf(I)),{type:'MKT',tif:'IOC',src:'全部平倉'});render()}
function reverse(){const I=sel(),q=qtyOf(I);if(canTrade()&&q)execute(I,q>0?'S':'B',Math.abs(q)*2,{type:'MKT',tif:'IOC',src:'反手'})}
function togglePlay(){
  if(S.ended&&(!S.spectate||S.t>=S.mk.N)){realNextDay();return}
  S.running=!S.running;render();
}
function goSetup(){
  if(S.day!==undefined||S.mk){
    if(!S.ended&&totals().n&&!isSwing()){toast('請先平倉，才能回到設定','bad');return}
    if(!S.ended&&S.fills.length){S.silentEnd=true;endDay();S.silentEnd=false;toast(`已結算今天的${S.mk.tab}交易，紀錄在績效裡`)}
  }
  S.running=false;hideSheet();
  $('game').hidden=true;$('setup').hidden=false;renderSetup();window.scrollTo({top:0});
}
function selectInst(id,goTrade){
  if(!S.instMap[id])return;
  S.sel=id;const I=sel();S.form.px=mark(I);S.form.trig=defTrig(I);S.form.sl='';S.form.tp='';
  buildTicket();renderWatch(true);render();
  if(goTrade&&isMobile())setPane('trade');
}
function setPane(p){
  S.pane=p;
  for(const sec of document.querySelectorAll('.board .pane'))sec.classList.toggle('off',sec.dataset.p!==p);
  for(const b of $('tabbar').children)b.setAttribute('aria-selected',b.dataset.pane===p);
  if(p==='news'){S.newsUnread=0}
  if(p==='pos')S.listDirty=true;
  window.scrollTo({top:0});render();
}

