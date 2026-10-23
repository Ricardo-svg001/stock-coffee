/* 當沖模擬器｜真實股票：市值前 300 大近 60 日日K → 合成盤中走勢（資料 /tw/api/daytrade/real；失敗時退回虛構股票；模擬日預設＝早於今天的最新一天） */
'use strict';
/* 盤中每秒價格是依當天真實開高低收合成的路徑：從真實開盤價開始、碰到真實最高最低、停在真實收盤價；中間不是逐筆成交（證交所沒有歷史分K） */
const REAL={on:false,status:'loading',data:null,day:null,map:null,defIdx:1};
const REAL_URL='/tw/api/daytrade/real';

/* ---------- 載入 ---------- */
REAL.load=function(){
  fetch(REAL_URL,{credentials:'same-origin'}).then(r=>r.json()).then(d=>{
    if(!d||!d.ok||!d.stocks||!d.stocks.length||!d.dates||d.dates.length<3)throw new Error('building');
    REAL.data=d;REAL.map=new Map(d.stocks.map(s=>[s.c,s]));
    const di=d.dates.indexOf(d.default_date);
    REAL.defIdx=Math.max(1,di>=0?di:d.dates.length-1);
    REAL.on=true;REAL.status='ready';
    MDESC.stock.d=`市值前 ${d.stocks.length} 大真實股票，可先賣後買`;MDESC.stock.lev='槓桿＝額度 ÷ 本金';
  }).catch(()=>{REAL.on=false;REAL.status='off'}).finally(()=>{
    if(typeof renderSetup==='function')renderSetup();
  });
};
REAL.idx=()=>REAL.data.dates.indexOf(REAL.day);
/** 使用者在設定畫面選的日期；空字串＝自動（預設最新）。至少要有前一天的收盤價當參考價 */
REAL.pickDay=function(want){
  const ds=REAL.data.dates,i=ds.indexOf(want);
  return ds[i>=1?i:REAL.defIdx];
};
REAL.setDay=function(want){REAL.day=REAL.pickDay(want)};
/** 下一個交易日；到了預設的最新日就回到最舊可玩的一天 */
REAL.peekNext=function(){
  const ds=REAL.data.dates,i=ds.indexOf(REAL.day)+1;
  return i<=REAL.defIdx?ds[i]:ds[1];
};
REAL.advance=function(){
  const nx=REAL.peekNext(),wrapped=REAL.data.dates.indexOf(nx)<=REAL.data.dates.indexOf(REAL.day);
  REAL.day=nx;return wrapped;
};
const isReal=()=>!!(S.mk&&S.mk.realDay);

/* ---------- 合成路徑：錨定真實開高低收 ---------- */
const REAL_SHAPE=u=>1+1.8*Math.exp(-u*14)+.6*Math.exp(-(1-u)*12);
let REAL_SP=null;
function anchoredPath(seed,a){
  const r=mulberry32(seed),N=a.N,A=a.end;               // A：收盤集合競價前最後一秒，之後價格維持收盤價
  const px=new Float64Array(N+1),lock=new Int8Array(N+1),vol=new Float32Array(N+1);
  if(!REAL_SP||REAL_SP.length!==N+1)REAL_SP=new Float32Array(N+1).fill(1);
  const eps=1e-9,hi=a.h,lo=a.l;
  const upLock=a.c>=a.up-eps&&hi>=a.up-eps,dnLock=a.c<=a.dn+eps&&lo<=a.dn+eps;
  // 關鍵點：開盤 → 最高／最低 → 收盤。最高或最低就是開盤或收盤時不另外放關鍵點
  const knots=[{t:0,x:Math.log(a.o)}];
  const needH=hi>Math.max(a.o,a.c)+eps,needL=lo<Math.min(a.o,a.c)-eps;
  const ev=[];
  if(needH)ev.push({k:'h',x:Math.log(hi)});
  if(needL)ev.push({k:'l',x:Math.log(lo)});
  if(ev.length===2){
    let highFirst=r()<(a.c>=a.o?.35:.65);
    if(upLock)highFirst=false;if(dnLock)highFirst=true;      // 鎖停板：最後一個極值就是鎖住的那一端
    if(highFirst)ev.sort((p,q)=>p.k==='h'?-1:1);else ev.sort((p,q)=>p.k==='l'?-1:1);
  }
  let t=0;
  ev.forEach((e,i)=>{
    const left=ev.length-i;                                  // 還要放幾個點
    const room=A*.95-t;
    t=t+Math.max(A*.04,room*(left===1?(.25+.7*r()):(.1+.4*r())));
    knots.push({t:Math.floor(Math.min(t,A-5)),x:e.x});
  });
  knots.push({t:A,x:Math.log(a.c)});
  for(let i=1;i<knots.length;i++)if(knots[i].t<=knots[i-1].t)knots[i].t=knots[i-1].t+1;
  ev.forEach((e,i)=>{e.t=knots[i+1].t});
  // 波動大小跟當天振幅成正比，開盤與尾盤較大（與原本的 shape 一致）
  const range=Math.max(Math.log(hi/lo),.0015),s0=range*.5/Math.sqrt(A);
  const x=new Float64Array(N+1);
  for(let q=0;q<knots.length-1;q++){
    const k0=knots[q],k1=knots[q+1],m=k1.t-k0.t,W=new Float64Array(m+1),F=new Float64Array(m+1);
    let w=0,cv=0;
    for(let i=1;i<=m;i++){const sh=REAL_SHAPE((k0.t+i)/N);cv+=sh;F[i]=cv;w+=s0*Math.sqrt(sh)*gauss(r);W[i]=w}
    for(let i=0;i<=m;i++){const f=cv?F[i]/cv:i/m;x[k0.t+i]=k0.x+(k1.x-k0.x)*f+(W[i]-f*W[m])}
  }
  x[0]=knots[0].x;
  const snap=sSnap;
  for(let i=0;i<=A;i++){let p=snap(Math.exp(x[i]));p=Math.min(hi,Math.max(lo,p));px[i]=p}
  for(let i=A+1;i<=N;i++)px[i]=a.c;
  px[0]=a.o;px[A]=a.c;
  // 關鍵點的價格一定要真的出現（取整後可能差一檔）
  for(const k of knots)px[k.t]=Math.min(hi,Math.max(lo,snap(Math.exp(k.x))));
  px[0]=a.o;px[A]=a.c;
  // 鎖漲停／鎖跌停：從碰到極值那一刻起鎖到收盤（一字板則整天）
  let lockAt=-1;
  if(upLock||dnLock){
    // 鎖停的極值就是收盤價，所以沒有「最高／最低」關鍵點；有反向的極值（開低走高再鎖）就從那之後鎖，否則看開盤是否已在停板
    const ex=ev.find(e=>e.k===(upLock?'l':'h')),openAt=upLock?a.o>=a.up-eps:a.o<=a.dn+eps;
    lockAt=ex?ex.t+Math.floor((A-ex.t)*.3*r()):openAt?0:Math.floor(A*(.05+.5*r()));
  }
  if(lockAt>=0){
    const side=upLock?1:-1,lp=upLock?a.up:a.dn;
    for(let i=lockAt;i<=N;i++){px[i]=lp;lock[i]=side}
  }
  // 成交量：依 shape 分配到每一秒，總和＝當天真實成交張數
  let tot=0;const w=new Float64Array(N+1);
  for(let i=0;i<=N;i++){const lk=lock[i]?.12:1;w[i]=REAL_SHAPE(i/N)*(.4+1.2*r())*lk*(i===0?40:1)*(i===N?30:1);tot+=w[i]}
  const V=a.v||0;for(let i=0;i<=N;i++)vol[i]=V*w[i]/tot;
  return{px,lock,vol,sp:REAL_SP};
}

/* ---------- 一天的全部股票 ---------- */
function realGen(mk,seed){
  const N=mk.N,D=REAL.data,k=REAL.idx();
  mk.realDay=REAL.day;
  const series=[],inst=[];
  D.stocks.forEach((st,j)=>{
    const b=st.d[k],pv=st.d[k-1];
    if(!b||!pv)return;                                        // 當天沒交易或剛上市沒有前收
    const [o,h,l,c,v]=b;let ref=pv[3],tag='';
    if(h>limUp(ref)+1e-9||l<limDn(ref)-1e-9){                // 除權息等調整：反推能容納當天走勢的參考價
      const lo=h/1.1,hi=l/.9;
      ref=lo<=hi?Math.min(Math.max(ref,lo),hi):Math.sqrt(h*l);
      ref=sSnap(ref);tag='參考價調整';
    }
    const up=Math.max(limUp(ref),h),dn=Math.min(limDn(ref),l);
    const sd=(seed+j*7919)>>>0;
    const P=anchoredPath(sd,{N,end:mk.auction-1,o,h,l,c,v,up,dn});
    const ser={...P,ref,up,dn,seed:sd,snap:sSnap};
    series.push(ser);
    inst.push({id:st.c,code:st.c,name:st.n,grp:st.i,ser,qmul:1,tag});
  });
  return{series,inst,news:[]};
}
(function(){
  const fict=MK.stock.gen;
  MK.stock.T.real={label:'真實日K'};
  MK.stock.gen=function(seed,c){
    if(REAL.on&&REAL.day)return realGen(this,seed);
    this.realDay=null;return fict.call(this,seed,c);
  };
  const defSel=MK.stock.defaultSel;
  MK.stock.defaultSel=function(c){return REAL.on&&this.realDay&&REAL.map.has('2330')?'2330':defSel.call(this,c)};
})();

/* ---------- 近 60 日折線 ---------- */
function drawDaily(cv){
  const [ctx,CW,CH]=prep(cv);if(CW<50||CH<60)return;
  const I=sel(),st=REAL.map.get(I.id);if(!st)return;
  const k=REAL.idx(),ds=REAL.data.dates,pts=[];
  for(let j=0;j<k;j++){const b=st.d[j];if(b)pts.push({d:ds[j],c:b[3],v:b[4]})}
  const m=mark(I);pts.push({d:ds[k],c:m,v:I.ser.cumVol,now:true});
  if(pts.length<2){ctx.fillStyle=C.muted;ctx.font=`12px ${NUMF}`;ctx.fillText('日線資料不足',12,24);return}
  const padL=4,padR=58,padT=10,padB=18,W=CW-padL-padR,H=CH-padT-padB,volH=H*.17,priceH=H-volH-8;
  let lo=Math.min(...pts.map(p=>p.c)),hi=Math.max(...pts.map(p=>p.c));
  if(hi-lo<hi*.01){const mid=(hi+lo)/2;lo=mid*.995;hi=mid*1.005}
  const pd=(hi-lo)*.08;lo-=pd;hi+=pd;
  const X=i=>padL+i/(pts.length-1)*W,Y=p=>padT+(hi-p)/(hi-lo)*priceH;
  ctx.font=`10px ${NUMF}`;ctx.textBaseline='middle';ctx.textAlign='left';ctx.strokeStyle=C.line;ctx.lineWidth=1;ctx.fillStyle=C.dim;
  for(let i=0;i<=5;i++){const p=lo+(hi-lo)*i/5,yy=Math.round(Y(p))+.5;ctx.beginPath();ctx.moveTo(padL,yy);ctx.lineTo(padL+W,yy);ctx.stroke();ctx.fillText(fp(sSnap(p),I),padL+W+6,yy)}
  // 日期刻度
  ctx.textAlign='center';ctx.textBaseline='alphabetic';
  const n=pts.length,ticks=[0,Math.round((n-1)/3),Math.round((n-1)*2/3),n-1];
  for(const i of ticks){const x=Math.min(padL+W-18,Math.max(padL+18,X(i)));ctx.fillStyle=C.dim;ctx.fillText(pts[i].d.slice(5),x,CH-4)}
  // 成交量
  const vmax=Math.max(1e-9,...pts.slice(0,-1).map(p=>p.v)),vb=padT+priceH+8+volH,bw=Math.max(1,W/n*.6);
  for(let i=0;i<n;i++){const p=pts[i],h=Math.min(1,p.v/vmax)*volH;ctx.globalAlpha=.45;ctx.fillStyle=i&&p.c>=pts[i-1].c?C.up:C.down;ctx.fillRect(X(i)-bw/2,vb-h,bw,h)}
  ctx.globalAlpha=1;
  // 昨收線
  const ref=I.ser.ref;ctx.save();ctx.strokeStyle=C.muted;ctx.setLineDash([2,3]);ctx.beginPath();ctx.moveTo(padL,Math.round(Y(ref))+.5);ctx.lineTo(padL+W,Math.round(Y(ref))+.5);ctx.stroke();ctx.restore();
  // 折線
  const col=m>=ref?C.up:C.down;
  ctx.beginPath();pts.forEach((p,i)=>i?ctx.lineTo(X(i),Y(p.c)):ctx.moveTo(X(i),Y(p.c)));
  ctx.strokeStyle=col;ctx.lineWidth=1.6;ctx.stroke();
  ctx.lineTo(X(n-1),padT+priceH);ctx.lineTo(X(0),padT+priceH);ctx.closePath();ctx.globalAlpha=.1;ctx.fillStyle=col;ctx.fill();ctx.globalAlpha=1;
  ctx.beginPath();ctx.arc(X(n-1),Y(m),3,0,7);ctx.fillStyle=col;ctx.fill();
  ctx.textAlign='left';ctx.textBaseline='middle';ctx.fillStyle=col;ctx.font=`600 10.5px ${NUMF}`;ctx.fillText(fp(m,I),padL+W+6,Math.min(padT+priceH-6,Math.max(padT+6,Y(m))));
  ctx.font=`10px ${NUMF}`;ctx.fillStyle=C.muted;ctx.textBaseline='top';ctx.textAlign='left';ctx.fillText('每日收盤（最後一點＝模擬中的現價）',padL+4,padT+2);
}

/* ---------- 圖表模式切換：K線／折線／近60日 ---------- */
S.view='k';
function syncViewSeg(){
  const seg=document.getElementById('viewSeg');if(!seg)return;
  const day=seg.querySelector('[data-view="day"]');if(day)day.hidden=!isReal();
  if(S.view==='day'&&!isReal())S.view='k';
  for(const b of seg.querySelectorAll('button'))b.setAttribute('aria-pressed',b.dataset.view===S.view);
  const intraday=S.view!=='day';
  for(const id of ['tfSeg','winSeg']){const el=document.getElementById(id);if(el)el.hidden=!intraday}
}
document.getElementById('viewSeg')?.addEventListener('click',e=>{
  const b=e.target.closest('[data-view]');if(!b)return;
  S.view=b.dataset.view;syncViewSeg();if(typeof drawChart==='function')drawChart();
});

/* ---------- 設定畫面 ---------- */
function realSetup(){
  if(REAL.status==='off')return false;
  $('suTLbl').textContent='模擬交易日';
  if(REAL.status==='loading'){
    $('suTemper').innerHTML='<span class="muted">載入真實股價中…</span>';$('suTDesc').textContent='';return true;
  }
  const ds=REAL.data.dates,cur=SU.stock.date||'';
  const opts=[`<option value="" ${cur===''?'selected':''}>最新（${ds[REAL.defIdx]}）</option>`]
    .concat(ds.map((d,i)=>[d,i]).filter(([d,i])=>i>=1).reverse().map(([d])=>`<option value="${d}" ${cur===d?'selected':''}>${d}</option>`));
  $('suTemper').innerHTML=`<label class="su-field"><span>日期</span><select id="suDate">${opts.join('')}</select></label>`;
  $('suTDesc').textContent=`市值前 ${REAL.data.stocks.length} 大真實股票，開高低收量取自當天日K。盤中每秒走勢由日K合成，不是當時的逐筆成交。預設是資料裡最新、且早於今天的一天。`;
  return true;
}
document.getElementById('setup')?.addEventListener('change',e=>{
  if(e.target.id==='suDate'){SU.stock.date=e.target.value;if(typeof renderSetupSum==='function')renderSetupSum()}
});

REAL.load();
