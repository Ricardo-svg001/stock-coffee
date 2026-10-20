/* 當沖模擬器｜市場資料與走勢產生：產業、個股、期貨、外匯、新聞、指標、三個市場的規則 */
'use strict';
/* ---------- instruments ---------- */
const SECTORS=[
  {k:'semi',name:'半導體',lo:280,hi:1100,vm:1.1,beta:1.25},
  {k:'ic',name:'IC 設計',lo:150,hi:1500,vm:1.3,beta:1.3},
  {k:'ems',name:'電子代工',lo:60,hi:300,vm:1.15,beta:1.15},
  {k:'opto',name:'光電',lo:15,hi:80,vm:1.2,beta:1},
  {k:'fin',name:'金融',lo:18,hi:70,vm:.55,beta:.7},
  {k:'ship',name:'航運',lo:30,hi:220,vm:1.35,beta:.9},
  {k:'chem',name:'塑化',lo:25,hi:90,vm:.75,beta:.8},
  {k:'steel',name:'鋼鐵',lo:18,hi:60,vm:.8,beta:.8},
  {k:'bio',name:'生技醫療',lo:40,hi:400,vm:1.4,beta:.7},
  {k:'build',name:'營建',lo:25,hi:120,vm:.9,beta:.75}];
// 參考價：本金逐日延續時沿用昨日收盤（價格連續，零股庫存才能跨日）；否則落在 20～8,000 元，以對數尺度平均分層：30 檔各占一層、層內隨機；
// 產業典型價位只用來排順序（加大雜訊），所以高價股多半是半導體、IC 設計，但每天都會洗牌
const PX_LO=20,PX_HI=8000;
function stockRefs(r){
  const prev=S.cfg.carry&&store.equity>0?store.px||{}:{};
  const n=STOCKS.length,slots=[];
  for(let k=0;k<n;k++)slots.push(PX_LO*Math.pow(PX_HI/PX_LO,(k+.15+r()*.7)/n));
  const key=STOCKS.map(([code,,sk])=>{const SC=SECTORS.find(x=>x.k===sk);return{code,v:Math.log(Math.sqrt(SC.lo*SC.hi))+gauss(r)*1.1}}).sort((a,b)=>a.v-b.v);
  const out={};key.forEach((x,i)=>{out[x.code]=prev[x.code]>0?sSnap(prev[x.code]):Math.min(PX_HI,Math.max(PX_LO,sSnap(slots[i])))});
  return out;
}
const SECN={mkt:'大盤',...Object.fromEntries(SECTORS.map(x=>[x.k,x.name]))};
// 10 大產業 × 3 檔，全部為虛構公司
const STOCKS=[
  ['SC11','青嵐半導體','semi'],['SC12','曜石晶圓','semi'],['SC13','星岩封測','semi'],
  ['SC61','墨羽微電','ic'],['SC62','青禾聯芯','ic'],['SC63','晨曦矽智','ic'],
  ['SC21','雲杉電子','ems'],['SC22','松濤電腦','ems'],['SC23','嵐峰科技','ems'],
  ['SC71','琉璃顯示','opto'],['SC72','曜光面板','opto'],['SC73','雪鏡光學','opto'],
  ['SC31','金嶼金控','fin'],['SC32','長汀銀行','fin'],['SC33','鷺洲壽險','fin'],
  ['SC41','北辰航運','ship'],['SC42','霧港海運','ship'],['SC43','東溟航空','ship'],
  ['SC51','白鷺化工','chem'],['SC52','赤岸塑膠','chem'],['SC53','澄湖石化','chem'],
  ['SC81','玄鐵鋼業','steel'],['SC82','鑄岳鋼鐵','steel'],['SC83','銀川不鏽鋼','steel'],
  ['SC91','赤松生技','bio'],['SC92','霧嶺製藥','bio'],['SC93','青檜醫材','bio'],
  ['SC101','松嶺建設','build'],['SC102','河畔營造','build'],['SC103','湖光開發','build']];
// 期交所 2026/8/12 起適用的原始／維持保證金；手續費為示意值
const CONTRACTS={
  TX:{name:'臺股期貨',short:'大台',code:'TX',pv:200,im:701000,mm:538000,fee:50,tick:1,dig:0,bq:14,ser:'idx',grp:'指數期貨',mid:42000,salt:1},
  MTX:{name:'小型臺指',short:'小台',code:'MTX',pv:50,im:175250,mm:134500,fee:25,tick:1,dig:0,bq:40,ser:'idx',grp:'指數期貨',mid:42000,salt:2},
  TMF:{name:'微型臺指',short:'微台',code:'TMF',pv:10,im:35050,mm:26900,fee:12,tick:1,dig:0,bq:30,ser:'idx',grp:'指數期貨',mid:42000,salt:3},
  TE:{name:'電子期貨',short:'電子期',code:'TE',pv:4000,im:978000,mm:750000,fee:50,tick:.05,dig:2,bq:6,ser:'te',grp:'類股期貨',mid:2700,salt:4},
  TF:{name:'金融期貨',short:'金融期',code:'TF',pv:1000,im:158000,mm:122000,fee:40,tick:.2,dig:1,bq:10,ser:'tf',grp:'類股期貨',mid:2100,salt:5}};
const FUT_SER={idx:{lo:38000,hi:46000,bv:8,idio:.35,w:{mkt:1,semi:.45,ems:.25,fin:.12,ship:.09,chem:.09}},
  te:{lo:2400,hi:3000,bv:3,idio:.3,w:{mkt:1,semi:.5,ems:.25}},
  tf:{lo:1900,hi:2300,bv:3,idio:.3,w:{mkt:.7,fin:.7}}};
const PAIRS={
  EURUSD:{name:'歐元／美元',code:'EUR/USD',lo:1.05,hi:1.2,pip:.0001,dig:5,spread:1.0,base:'EUR',quote:'USD',volMul:1,grp:'歐美'},
  AUDUSD:{name:'澳幣／美元',code:'AUD/USD',lo:.62,hi:.7,pip:.0001,dig:5,spread:1.4,base:'AUD',quote:'USD',volMul:1.15,grp:'商品貨幣'},
  USDJPY:{name:'美元／日圓',code:'USD/JPY',lo:140,hi:160,pip:.01,dig:3,spread:1.2,base:'USD',quote:'JPY',volMul:1.1,grp:'亞洲'},
  USDCNH:{name:'美元／離岸人民幣',code:'USD/CNH',lo:7,hi:7.35,pip:.0001,dig:5,spread:3,base:'USD',quote:'CNH',volMul:.4,grp:'亞洲',extMul:.25},
  USDTWD:{name:'美元／台幣',code:'USD/TWD',lo:29.5,hi:33,pip:.001,dig:4,spread:3,base:'USD',quote:'TWD',volMul:.45,grp:'亞洲',extMul:.25}};
const CCYV={USD:1,EUR:.85,JPY:1.1,AUD:1.15,CNH:.3,TWD:.4};

/* ---------- macro indicators & news ---------- */
const IND={
  us10y:{name:'美 10 年債殖利率',lo:4,hi:4.6,dig:2,unit:'%',type:'abs',nv:.006},
  us2y:{name:'美 2 年債殖利率',lo:3.5,hi:4.1,dig:2,unit:'%',type:'abs',nv:.006},
  tw:{name:'央行重貼現率',lo:2,hi:2,dig:3,unit:'%',type:'abs',nv:0},
  brent:{name:'布蘭特原油',lo:62,hi:82,dig:2,unit:'',type:'pct',nv:.0012},
  copper:{name:'LME 銅',lo:9000,hi:11000,dig:0,unit:'',type:'pct',nv:.0008},
  gold:{name:'黃金',lo:2900,hi:3600,dig:1,unit:'',type:'pct',nv:.0006},
  scfi:{name:'SCFI 運價指數',lo:1200,hi:2400,dig:0,unit:'',type:'pct',nv:.0003},
  dxy:{name:'美元指數',lo:96,hi:104,dig:2,unit:'',type:'pct',nv:.0004}};
// eff：股票類股／大盤的對數報酬衝擊；ccy：各貨幣強弱衝擊；ind：指標變動（abs＝百分點，pct＝%）
const NEWS=[
  {k:'us10y',cat:'債券',up:'美國 10 年期公債殖利率升至 {v}%，科技股評價承壓',dn:'美國 10 年期公債殖利率回落至 {v}%，成長股鬆一口氣',ind:{us10y:[.06,.15]},
    eff:{mkt:-.004,semi:-.010,ic:-.012,ems:-.007,opto:-.004,fin:.008,ship:-.002,chem:-.002,steel:-.002,bio:-.005,build:-.007},ccy:{USD:.003,JPY:-.002,TWD:-.0015,AUD:-.001,EUR:-.001}},
  {k:'us2y',cat:'債券',up:'美 2 年期公債殖利率跳升至 {v}%，市場押注升息',dn:'美 2 年期公債殖利率下滑至 {v}%，降息預期升溫',ind:{us2y:[.05,.12]},
    eff:{mkt:-.005,semi:-.008,ic:-.009,ems:-.006,fin:.004,bio:-.003,build:-.004},ccy:{USD:.004,EUR:-.001,JPY:-.003,TWD:-.002,AUD:-.002,CNH:-.001}},
  {k:'fed',cat:'利率',up:'聯準會官員：通膨仍高，不排除再升息',dn:'聯準會主席暗示最快下次會議降息',ind:{us2y:[.03,.08]},
    eff:{mkt:-.008,semi:-.012,ic:-.014,ems:-.009,opto:-.004,fin:.004,ship:-.004,chem:-.003,steel:-.003,bio:-.004,build:-.006},ccy:{USD:.005,EUR:-.002,JPY:-.002,TWD:-.003,AUD:-.003,CNH:-.0015}},
  {k:'cbc',cat:'利率',up:'央行理監事會意外升息半碼，重貼現率升至 {v}%',dn:'央行宣布降息半碼，重貼現率降至 {v}%',ind:{tw:[.125,.125]},
    eff:{mkt:-.005,fin:.006,semi:-.003,ic:-.003,ems:-.003,opto:-.002,ship:-.002,chem:-.002,steel:-.002,bio:-.002,build:-.012},ccy:{TWD:.004}},
  {k:'oil',cat:'原物料',up:'中東局勢升溫，布蘭特原油急漲 {d}%',dn:'OPEC+ 宣布擴大增產，油價重挫 {d}%',ind:{brent:[2,5]},
    eff:{chem:.018,ship:-.008,mkt:-.002,semi:-.002,opto:-.002},ccy:{JPY:-.0015,TWD:-.001,AUD:.001}},
  {k:'scfi',cat:'原物料',up:'航線受阻，SCFI 貨櫃運價指數單週大漲 {d}%',dn:'貨櫃運價連跌，SCFI 單週下滑 {d}%',ind:{scfi:[5,12]},
    eff:{ship:.032,mkt:.001}},
  {k:'copper',cat:'原物料',up:'LME 銅價大漲 {d}%，電子材料成本看升',dn:'LME 銅價回落 {d}%，電子材料成本壓力減輕',ind:{copper:[1.5,3.5]},
    eff:{ems:-.006,semi:-.002,ic:-.002,opto:-.003,chem:.004,steel:.006},ccy:{AUD:.004,CNH:.001}},
  {k:'gold',cat:'原物料',up:'避險需求升溫，金價大漲 {d}%',dn:'風險偏好回升，金價回落 {d}%',ind:{gold:[1,2.5]},
    eff:{mkt:-.007,semi:-.009,ic:-.010,ems:-.006,opto:-.006,fin:-.004,ship:-.005,chem:-.004,steel:-.004,bio:-.002,build:-.004},ccy:{JPY:.004,USD:.001,AUD:-.004,TWD:-.002,CNH:-.001}}];
const CPI={k:'cpi',cat:'總經',up:'美國 CPI 年增率高於預期，升息疑慮再起',dn:'美國 CPI 低於預期，降息預期升溫',ind:{us2y:[.08,.15],us10y:[.05,.1]},
  eff:{mkt:-.01,semi:-.014,ic:-.015,ems:-.01,opto:-.005,fin:.004,ship:-.004,chem:-.004,steel:-.004,bio:-.004,build:-.007},ccy:{USD:.007,EUR:-.003,JPY:-.004,TWD:-.002,AUD:-.004,CNH:-.0015}};
const SWAN_T={dn:['地緣政治衝突升級，全球股市重挫','大型金融機構傳出流動性危機，亞股急殺','美國科技巨頭大幅下修財測，半導體股崩跌','主要產區強震，半導體供應鏈停工疑慮'],
  up:['重大貿易協議達成，全球股市急漲','聯準會臨時會議宣布緊急降息兩碼','主要經濟體宣布大規模刺激方案，股市噴出']};
const RUMOR={k:'rumor',cat:'突發',up:'盤中傳出不明利多，外資期貨空單快速回補',dn:'盤中傳出不明利空，外資期貨空單快速增加',eff:{mkt:-1},ccy:{}};

function genNews(mk,r,scale,opts={}){
  const N=mk.N,out=[],used=new Set();
  const pick=()=>{let t;for(let g=0;g<30;g++){t=NEWS[Math.floor(r()*NEWS.length)];if(!used.has(t.k))break}used.add(t.k);return t};
  const mkN=(tpl,i,o={})=>{
    const sign=o.sign??(r()<.5?1:-1),mag=(o.mag??(.6+r()*.9))*scale;
    const ind={};for(const k in tpl.ind||{}){const[a,b]=tpl.ind[k];ind[k]=(a+r()*(b-a))*sign}
    const eff={};for(const k in tpl.eff||{})eff[k]=tpl.eff[k]*sign*mag*(o.effMul||1);
    const ccy={};for(const k in tpl.ccy||{})ccy[k]=tpl.ccy[k]*sign*mag;
    if(ccy.USD)ind.dxy=(ind.dxy||0)+ccy.USD*25;
    return{i,pre:i===0,tpl,cat:tpl.cat,sign,mag,ind,eff,ccy,R:i===0?1:o.R??(45+Math.floor(r()*120)),big:!!o.big,shown:false};
  };
  const pre=mk.id==='fx'?1:2;
  for(let j=0;j<pre;j++)out.push(mkN(j===0&&mk.id!=='fx'&&r()<.5?CPI:pick(),0,{mag:.5+r()*.5}));
  const fixed=[];
  if(mk.id==='fx'){const n=mkN(CPI,16200,{mag:1.2+r()*.6,big:true,R:20});n.sched='20:30 美國 CPI 公布';out.push(n);fixed.push(16200);used.add('cpi')}
  if(opts.swan){
    // 黑天鵝：盤中隨機時間、事前不一定有預兆；分「急殺→恐慌續跌→（可能）反彈」三段，掛單同時變薄
    const i=1500+Math.floor(r()*(N-1500-4500)),d=r()<.72?-1:1,size=d*(opts.swan[0]+r()*(opts.swan[1]-opts.swan[0]));
    const tpl={k:'swan',cat:'突發',up:SWAN_T.up[Math.floor(r()*SWAN_T.up.length)],dn:SWAN_T.dn[Math.floor(r()*SWAN_T.dn.length)],eff:{mkt:-1},ccy:{}};
    const n=mkN(tpl,i,{sign:d,mag:1,R:90});n.eff.mkt=size*.6;n.big=true;n.swan={size,dir:d};
    n.legs=[{at:i+180+Math.floor(r()*300),j:size*.4,R:420+Math.floor(r()*480)}];
    if(r()<.7)n.legs.push({at:i+1800+Math.floor(r()*1500),j:-size*(.2+r()*.3),R:1200+Math.floor(r()*1200)});
    out.push(n);fixed.push(i);
    if(r()<.55){const ri=i-240-Math.floor(r()*900),rn=mkN(RUMOR,ri,{sign:d,mag:1,R:120});rn.eff.mkt=size*.06;out.push(rn);fixed.push(ri)}
  }
  const cnt=5+Math.floor(r()*3),times=[];
  for(let g=0;g<200&&times.length<cnt;g++){
    const t=300+Math.floor(r()*(N-1500));
    if([...times,...fixed].every(x=>Math.abs(x-t)>900))times.push(t);
  }
  times.sort((a,b)=>a-b).forEach(t=>out.push(mkN(pick(),t)));
  return out.sort((a,b)=>a.i-b.i);
}
function genInd(r,mins){
  const o={};
  for(const k in IND){const d=IND[k],base=d.lo+(d.hi-d.lo)*r();o[k]={base:k==='tw'?2:base,noise:rw(r,mins,d.nv)}}
  return o;
}
function indVal(k,t){
  const d=IND[k],I=S.ind[k],m=Math.min(I.noise.length-1,Math.floor(t/60));
  let v=d.type==='abs'?I.base+I.noise[m]:I.base*Math.exp(I.noise[m]);
  for(const n of S.news){if(n.i>t||!(k in n.ind))continue;v=d.type==='abs'?v+n.ind[k]:v*(1+n.ind[k]/100)}
  return v;
}

/* ---------- price path ---------- */
function genPath(seed,o){
  const r=mulberry32(seed),N=o.N,ext=o.ext;
  const px=new Float64Array(N+1),lock=new Int8Array(N+1),vol=new Float32Array(N+1),sp=new Float32Array(N+1).fill(1);
  const lu=o.up!=null?Math.log(o.up):Infinity,ld=o.dn!=null?Math.log(o.dn):-Infinity;
  const s=o.vol/Math.sqrt(N),ev=new Map((o.events||[]).map(e=>[e.i,e]));
  let x=Math.min(lu,Math.max(ld,Math.log(o.ref)+gauss(r)*(o.gap||0)+(ext?ext[0]:0)));
  let drift=0,nextReg=0,vm=1.4,lockLeft=0,lockSide=0,spLeft=0,spDur=1,spMul=1;
  for(let i=0;i<=N;i++){
    if(i>=nextReg){drift=gauss(r)*o.trend/2700;nextReg=i+600+Math.floor(r()*2400)}
    const sh=o.shape(i/N);
    vm+=(1-vm)*.0015;vm*=Math.exp(.025*gauss(r));vm=Math.min(4,Math.max(.35,vm));
    const e=ev.get(i),de=ext&&i>0?ext[i]-ext[i-1]:0;
    if(e){vm=Math.min(5,vm*(e.vm||2.5));if(e.spr){spMul=e.spr;spDur=spLeft=e.dur||60}}
    if(spLeft>0){sp[i]=1+(spMul-1)*(spLeft/spDur);spLeft--}
    let v;
    if(lockLeft>0&&Math.abs(de)<.002){
      lockLeft--;lock[i]=lockSide;x=lockSide>0?lu:ld;v=o.baseVol*.12*r();
      if(lockLeft===0){x-=lockSide*(.003+r()*.006);vm=Math.min(4,vm*2.2);v=o.baseVol*25*(.5+r())}
    }else{
      lockLeft=0;
      let dx=drift+s*sh*vm*gauss(r)+de;
      if(r()<o.jumps/N){dx+=gauss(r)*o.jumpSize;vm=Math.min(4,vm*1.8)}
      x+=dx;
      if(x>=lu){x=lu;if(r()<(o.lockProb||0)){lockSide=1;lockLeft=Math.max(60,Math.floor(-Math.log(1-r())*o.lockMean));lock[i]=1}else x=lu-.002-r()*.004}
      else if(x<=ld){x=ld;if(r()<(o.lockProb||0)){lockSide=-1;lockLeft=Math.max(60,Math.floor(-Math.log(1-r())*o.lockMean));lock[i]=-1}else x=ld+.002+r()*.004}
      v=o.baseVol*sh*vm*(.4+r()*1.2)*(1+Math.abs(dx)/s*.15);
      if(e)v*=8;
    }
    if(i===0)v*=o.openVol||1;if(i===N)v*=o.closeVol||1;
    let p=o.snap(Math.exp(x));if(o.up!=null)p=Math.min(o.up,Math.max(o.dn,p));
    px[i]=p;vol[i]=v;
  }
  return{px,lock,vol,sp};
}
function ladderBook(D,i,bq,up0,dn0,salt){
  const p=D.px[i],L=D.lock[i],r=mulberry32(((D.seed*31+i*7+salt)*2654435761)>>>0);
  const th=D.sp?D.sp[i]:1,g=Math.max(1,Math.round(th*.8));
  const up=x=>{for(let k=0;k<g;k++)x=up0(x);return x},dn=x=>{for(let k=0;k<g;k++)x=dn0(x);return x};
  const q=k=>Math.max(1,Math.round(bq*(.25+r()*1.5)*(1+k*.2)/th));
  const bids=[],asks=[];
  if(L===1){bids.push({p:D.up,q:Math.round(bq*(30+r()*60))});let b=D.up;for(let k=1;k<5;k++){b=dn(b);if(b<D.dn)break;bids.push({p:b,q:q(k)})}}
  else if(L===-1){asks.push({p:D.dn,q:Math.round(bq*(30+r()*60))});let a=D.dn;for(let k=1;k<5;k++){a=up(a);if(a>D.up)break;asks.push({p:a,q:q(k)})}}
  else{
    let b,a;
    if(p>=D.up){a=p;b=dn0(p)}else if(p<=D.dn||r()<.5){b=p;a=up0(p)}else{a=p;b=dn0(p)}
    for(let k=0;k<5;k++){if(b>=D.dn)bids.push({p:b,q:q(k)});b=dn(b)}
    for(let k=0;k<5;k++){if(a<=D.up)asks.push({p:a,q:q(k)});a=up(a)}
  }
  return{bids,asks,lock:L};
}
const fsnap=(p,K)=>+(Math.round(p/K.tick)*K.tick).toFixed(K.dig);
const evtsFor=(news,f)=>news.filter(n=>!n.pre&&Math.abs(f(n))>.004).map(n=>({i:n.i,vm:2.2}));

/* ---------- market definitions ---------- */
const MK={
stock:{
  id:'stock',tab:'股票',sub:'現股當沖',unit:'張',unitNote:'1 張 = 1,000 股',step:1,min:1,max:999,chips:[1,5,10,20,50],dq:1,
  start:9*3600,N:16200,auction:15900,tLabel:'股性',defType:'LMT',
  T:{steady:{label:'穩健',vol:.016,trend:.008,jumps:1,jumpSize:.006,lockProb:.15,lockMean:500,gap:.006,qmul:1.4,scale:.6},
     lively:{label:'活潑',vol:.032,trend:.018,jumps:3,jumpSize:.012,lockProb:.35,lockMean:1200,gap:.014,qmul:1,scale:1},
     wild:{label:'妖股',vol:.065,trend:.04,jumps:8,jumpSize:.022,lockProb:.6,lockMean:2400,gap:.03,qmul:.7,scale:1.6},
     random:{label:'隨機',random:true,w:{steady:.35,lively:.45,wild:.2}}},
  tDesc:'穩健：波動溫和；活潑：常見的熱門股；妖股：動不動就漲跌停；隨機：開盤前不告訴你是哪一種，收盤才揭曉。',
  gen(seed,c){
    const T=this.T[c.temper],r=mulberry32(seed^0x9e3779b9),N=this.N;
    const F={mkt:rw(r,N,T.vol*.4/Math.sqrt(N))};for(const s of SECTORS)F[s.k]=rw(r,N,T.vol*.32*s.vm/Math.sqrt(N));
    const news=genNews(this,r,T.scale);
    for(const n of news)for(const k in n.eff)if(F[k])addJump(F[k],n.i,n.eff[k],n.R);
    const series=[],inst=[],refs=stockRefs(r);
    STOCKS.forEach(([code,name,sk],j)=>{
      const SC=SECTORS.find(x=>x.k===sk),ref=refs[code],up=limUp(ref),dn=limDn(ref);
      const ext=new Float32Array(N+1);for(let i=0;i<=N;i++)ext[i]=SC.beta*F.mkt[i]+F[sk][i];
      const sd=(seed+j*7919)>>>0;
      const P=genPath(sd,{...T,vol:T.vol*SC.vm*.45,N,ref,up,dn,ext,events:evtsFor(news,n=>(n.eff[sk]||0)+SC.beta*(n.eff.mkt||0)),snap:sSnap,
        shape:u=>1+1.8*Math.exp(-u*14)+.6*Math.exp(-(1-u)*12),baseVol:T.qmul*Math.max(.12,Math.min(3,55/ref)),openVol:60,closeVol:50});
      const ser={...P,ref,up,dn,seed:sd,snap:sSnap};
      series.push(ser);inst.push({id:code,code,name,grp:SC.name,secK:sk,ser,qmul:T.qmul});
    });
    for(const n of news){n.chips=Object.entries(SECN).filter(([k])=>k!=='mkt').map(([k,nm])=>{const b=SECTORS.find(s=>s.k===k).beta;return[nm,(n.eff[k]||0)+b*(n.eff.mkt||0)]}).filter(x=>Math.abs(x[1])>.003).sort((a,b)=>Math.abs(b[1])-Math.abs(a[1])).slice(0,4)}
    return{series,inst,news};
  },
  defaultSel:()=>'SC11',
  fmt:(I,p)=>p.toFixed(sDec(p)),
  fmtAvg(I,p){const d=sDec(p);return Math.abs(p*10**d-Math.round(p*10**d))>1e-6?p.toFixed(Math.min(3,d+2)):p.toFixed(d)},
  tick:(I,p)=>tickOf(p),up:(I,p)=>upTick(p),dn:(I,p)=>dnTick(p),snap:(I,p)=>sSnap(p),
  book(I,t){return ladderBook(I.ser,t,Math.max(3,Math.round(Math.min(400,15000/I.ser.ref)*I.qmul)),upTick,dnTick,1)},
  uv:()=>1000,
  value:(I,p,q)=>Math.abs(q)*p*1000,
  pnl:(I,a,p,q)=>(p-a)*q*1000,
  costs(I,side,q,p){const amt=p*q*1000,c=S.cfg.stock;return{fee:Math.max(c.minFee,Math.floor(amt*FEE*c.disc)),tax:side==='S'?Math.floor(amt*DT_TAX):0}},
  req:()=>0,
  check(I,nq,p){const T=totals({id:I.id,q:nq,p}),Q=S.cfg.stock.quota;return T.ex>Q?`超過當沖額度：部位合計 ${money(T.ex)} 元，額度 ${money(Q)} 元，委託被退回`:null},
  thr:()=>0,
  tickValue:(I,p)=>tickOf(p)*1000,
  taxName:'證交稅',
},
fut:{
  id:'fut',tab:'期貨',sub:'台指期當沖',unit:'口',unitNote:'',step:1,min:1,max:200,chips:[1,2,3,5,10],dq:1,
  start:8*3600+45*60,N:18000,auction:null,tLabel:'盤勢',defType:'LMT',
  T:{calm:{label:'盤整',vol:.009,trend:.004,jumps:.5,jumpSize:.004,gap:.004,lockProb:.2,lockMean:600,scale:.6},
     trend:{label:'趨勢',vol:.016,trend:.012,jumps:1.5,jumpSize:.007,gap:.008,lockProb:.3,lockMean:900,scale:1},
     swan:{label:'黑天鵝',vol:.016,trend:.012,jumps:1.5,jumpSize:.007,gap:.008,lockProb:.5,lockMean:2400,scale:1,shock:[.05,.085]},
     random:{label:'隨機',random:true,w:{calm:.4,trend:.42,swan:.18}}},
  tDesc:'盤整：區間震盪；趨勢：單邊行情；黑天鵝：盤中某個時間點突然崩跌（或急漲），掛單瞬間消失、滑價變大，之後可能反彈；隨機：開盤前不告訴你是哪一種，收盤才揭曉，最接近真實。',
  gen(seed,c){
    const T=this.T[c.temper],r=mulberry32(seed^0x51ed270b),N=this.N;
    const F={mkt:rw(r,N,T.vol*.35/Math.sqrt(N))};for(const s of SECTORS)F[s.k]=rw(r,N,T.vol*.25*s.vm/Math.sqrt(N));
    const news=genNews(this,r,T.scale*.25,{swan:T.shock});
    for(const n of news){for(const k in n.eff)if(F[k])addJump(F[k],n.i,n.eff[k],n.R);for(const L of n.legs||[])addJump(F.mkt,L.at,L.j,L.R)}
    const swan=news.find(n=>n.swan);
    const sers={};let j=0;
    for(const [sk,SD] of Object.entries(FUT_SER)){
      const ref=Math.round(SD.lo+r()*(SD.hi-SD.lo)),K=Object.values(CONTRACTS).find(k=>k.ser===sk);
      const refS=fsnap(ref,K),up=fsnap(Math.floor(refS*1.1/K.tick)*K.tick,K),dn=fsnap(Math.ceil(refS*.9/K.tick)*K.tick,K);
      const ext=new Float32Array(N+1);for(let i=0;i<=N;i++){let v=0;for(const k in SD.w)v+=SD.w[k]*F[k][i];ext[i]=v}
      const sd=(seed+(++j)*104729)>>>0;
      const evs=evtsFor(news,n=>{let v=0;for(const k in SD.w)v+=SD.w[k]*(n.eff[k]||0);return v}).filter(e=>!swan||e.i!==swan.i);
      if(swan)evs.push({i:swan.i,vm:4.5,spr:6,dur:1500});
      const P=genPath(sd,{...T,trend:T.trend*.35,vol:T.vol*SD.idio,N,ref:refS,up,dn,ext,events:evs,
        snap:p=>fsnap(p,K),shape:u=>1+1.4*Math.exp(-u*12)+.5*Math.exp(-(1-u)*12),baseVol:SD.bv,openVol:30,closeVol:5});
      sers[sk]={...P,ref:refS,up,dn,seed:sd,snap:p=>fsnap(p,K),key:sk};
    }
    const inst=Object.entries(CONTRACTS).map(([id,K])=>({id,code:id,name:K.name,tag:K.short,grp:K.grp,K,ser:sers[K.ser]}));
    const eff=(n,sk)=>{let v=0;for(const k in FUT_SER[sk].w)v+=FUT_SER[sk].w[k]*(n.eff[k]||0);return v};
    for(const n of news)n.chips=[['台指',eff(n,'idx')],['電子期',eff(n,'te')],['金融期',eff(n,'tf')]].filter(x=>Math.abs(x[1])>.002);
    return{series:Object.values(sers),inst,news};
  },
  defaultSel:c=>c.contract,
  fmt:(I,p)=>p.toFixed(I.K.dig),
  fmtAvg:(I,p)=>{const v=p/I.K.tick;return Math.abs(v-Math.round(v))>1e-6?p.toFixed(I.K.dig+1):p.toFixed(I.K.dig)},
  tick:I=>I.K.tick,snap:(I,p)=>fsnap(p,I.K),up:(I,p)=>fsnap(p+I.K.tick,I.K),dn:(I,p)=>fsnap(p-I.K.tick,I.K),
  book(I,t){const K=I.K;return ladderBook(I.ser,t,K.bq,p=>fsnap(p+K.tick,K),p=>fsnap(p-K.tick,K),K.salt)},
  uv:I=>I.K.pv,
  value:(I,p,q)=>Math.abs(q)*p*I.K.pv,
  pnl:(I,a,p,q)=>(p-a)*q*I.K.pv,
  costs:(I,side,q,p)=>({fee:I.K.fee*q,tax:Math.max(1,Math.round(p*I.K.pv*q*FUT_TAX))}),
  req:(I,q)=>Math.abs(q)*I.K.im*(S.cfg.fut.dayTrade?.5:1),
  maint:(I,q)=>Math.abs(q)*I.K.mm*(S.cfg.fut.dayTrade?.5:1),
  check(I,nq,p){const T=totals({id:I.id,q:nq,p}),eq=equity();return eq<T.req?`保證金不足：所需 ${money(T.req)} 元，權益數只有 ${money(eq)} 元`:null},
  thr:T=>.25*T.req,
  tickValue:I=>I.K.tick*I.K.pv,
  taxName:'期交稅',
},
fx:{
  id:'fx',tab:'外匯',sub:'保證金交易',unit:'手',unitNote:'1 手 = 100,000 基礎貨幣',step:.01,min:.01,max:100,chips:[.1,.5,1,3,10],dq:1,
  start:16*3600,N:25200,auction:null,tLabel:'行情',defType:'MKT',
  T:{calm:{label:'平靜',vol:.0035,trend:.002,jumps:.5,jumpSize:.0008,spr:4,scale:.6},
     normal:{label:'一般',vol:.0055,trend:.003,jumps:1,jumpSize:.0012,spr:8,scale:1},
     data:{label:'數據行情',vol:.008,trend:.005,jumps:2,jumpSize:.002,spr:18,scale:1.6},
     random:{label:'隨機',random:true,w:{calm:.35,normal:.45,data:.2}}},
  tDesc:'平靜：小區間波動；一般：正常交易日；數據行情：CPI 等數據造成大幅跳動；隨機：開盤前不告訴你是哪一種，收盤才揭曉。',
  gen(seed,c){
    const T=this.T[c.temper],r=mulberry32(seed^0x7f4a7c15),N=this.N;
    const C={};for(const k in CCYV)C[k]=rw(r,N,T.vol*.22*CCYV[k]/Math.sqrt(N));
    const news=genNews(this,r,T.scale);
    for(const n of news)for(const k in n.ccy){n.ccy[k]*=.25;if(C[k])addJump(C[k],n.i,n.ccy[k],n.R)}
    const series=[],inst=[];let j=0;
    for(const [id,PR] of Object.entries(PAIRS)){
      const pt=PR.pip/10,sn=p=>+(Math.round(p/pt)*pt).toFixed(PR.dig),ref=sn(PR.lo+r()*(PR.hi-PR.lo));
      const ext=new Float32Array(N+1);const em=PR.extMul||1;for(let i=0;i<=N;i++)ext[i]=em*(C[PR.base][i]-C[PR.quote][i]);
      const pairEff=n=>em*((n.ccy[PR.base]||0)-(n.ccy[PR.quote]||0));
      const events=news.filter(n=>!n.pre&&(n.big||Math.abs(pairEff(n))>.0007)).map(n=>n.big?{i:n.i,vm:3.5,spr:T.spr,dur:90}:{i:n.i,vm:1.8});
      const sd=(seed+(++j)*15485863)>>>0;
      const P=genPath(sd,{...T,trend:T.trend*PR.volMul*.35,vol:T.vol*PR.volMul*.3,jumpSize:T.jumpSize*PR.volMul,N,ref,up:null,dn:null,gap:0,lockProb:0,ext,events,snap:sn,shape:u=>u<.643?.8+.2*u:1.35,baseVol:1});
      const ser={...P,ref,up:null,dn:null,seed:sd,snap:sn};
      series.push(ser);inst.push({id,code:PR.code,name:PR.name,grp:PR.grp,PR,pt,sn,ser});
    }
    for(const n of news)n.chips=Object.values(PAIRS).map(P=>[P.code,(P.extMul||1)*((n.ccy[P.base]||0)-(n.ccy[P.quote]||0))]).filter(x=>Math.abs(x[1])>.0005).sort((a,b)=>Math.abs(b[1])-Math.abs(a[1])).slice(0,4);
    return{series,inst,news};
  },
  defaultSel:c=>c.pair,
  fmt:(I,p)=>p.toFixed(I.PR.dig),
  fmtAvg:(I,p)=>p.toFixed(I.PR.dig),
  tick:I=>I.PR.pip,snap:(I,p)=>I.sn(p),up:(I,p)=>I.sn(p+I.PR.pip),dn:(I,p)=>I.sn(p-I.PR.pip),
  book(I,t){
    const PR=I.PR,pt=I.pt,D=I.ser,mid=D.px[t],r=mulberry32(((D.seed*31+t)*2654435761)>>>0);
    const spr=Math.max(1,Math.round(PR.spread*10*D.sp[t]*(.85+r()*.3)));
    const bid=I.sn(mid-spr*pt/2),ask=I.sn(bid+spr*pt);
    const thin=D.sp[t]>2?D.sp[t]/2:1,step=pt*Math.max(1,Math.round(D.sp[t]*.6));
    const bids=[],asks=[];
    for(let k=0;k<5;k++){bids.push({p:I.sn(bid-k*step),q:Math.max(.3,Math.round((3+r()*30)/thin*10)/10)});asks.push({p:I.sn(ask+k*step),q:Math.max(.3,Math.round((3+r()*30)/thin*10)/10)})}
    return{bids,asks,lock:0,spread:spr/10};
  },
  uv:(I,p)=>I.PR.quote==='USD'?LOT*USDTWD:I.PR.quote==='TWD'?LOT:LOT*USDTWD/p,
  value:(I,p,q)=>Math.abs(q)*LOT*(I.PR.base==='USD'?(I.PR.quote==='TWD'?p:USDTWD):p*USDTWD),
  pnl(I,a,p,q){return(p-a)*q*this.uv(I,p)},
  costs:()=>({fee:0,tax:0}),
  req(I,q,p){return this.value(I,p??mark(I),q)/S.cfg.fx.lev},
  check(I,nq,p){const T=totals({id:I.id,q:nq,p}),eq=equity();return eq<T.req?`可用保證金不足：部位合計需保證金 ${money(T.req)} 元，淨值 ${money(eq)} 元`:null},
  thr:T=>.5*T.req,
  tickValue(I,p){return I.PR.pip*this.uv(I,p)},
  taxName:'—',
}};
if(!PAIRS[store.cfg.fx.pair])store.cfg.fx.pair='EURUSD';
store.cfg.stock.quota=Math.min(10000000,store.cfg.stock.quota);
if(!CONTRACTS[store.cfg.fut.contract])store.cfg.fut.contract='MTX';

