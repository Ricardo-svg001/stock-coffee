/* 當沖模擬器｜共用工具：數字格式、價格檔位、亂數、存檔 */
'use strict';
const $=id=>document.getElementById(id);
const FEE=0.001425, DT_TAX=0.0015, FUT_TAX=0.00002, USDTWD=30, LOT=100000;

/* ---------- utils ---------- */
function mulberry32(a){return function(){a|=0;a=a+0x6D2B79F5|0;let t=Math.imul(a^a>>>15,1|a);t=t+Math.imul(t^t>>>7,61|t)^t;return((t^t>>>14)>>>0)/4294967296}}
function gauss(r){let u=0;while(!u)u=r();return Math.sqrt(-2*Math.log(u))*Math.cos(2*Math.PI*r())}
const r2=x=>Math.round(x*100)/100;
const rq=x=>Math.round(x*100)/100;
const tickOf=p=>p<10?.01:p<50?.05:p<100?.1:p<500?.5:p<1000?1:5;
const sSnap=p=>{const t=tickOf(p);return r2(Math.round(p/t)*t)};
const upTick=p=>r2(p+tickOf(p+1e-9));
const dnTick=p=>r2(p-tickOf(p-1e-9));
const limUp=ref=>{const v=ref*1.1,t=tickOf(v);return r2(Math.floor(v/t+1e-9)*t)};
const limDn=ref=>{const v=ref*0.9,t=tickOf(v);return r2(Math.ceil(v/t-1e-9)*t)};
const sDec=p=>p<50?2:p<500?1:0;
const nf=new Intl.NumberFormat('zh-TW');
const money=n=>nf.format(Math.round(n));
const sgn=n=>(Math.round(n)>0?'+':Math.round(n)<0?'−':'')+nf.format(Math.abs(Math.round(n)));
const cls=n=>n>0?'up':n<0?'down':'flat';
const pct=(n,d=1)=>`${n>=0?'+':'−'}${Math.abs(n).toFixed(d)}%`;
const arrow=n=>n>0?'▲':n<0?'▼':'';
function rw(r,n,s){const a=new Float32Array(n+1);let x=0;for(let i=1;i<=n;i++){x+=s*gauss(r);a[i]=x}return a}
function addJump(a,i,j,R){const n=a.length-1;for(let t=i;t<=n;t++)a[t]+=j*Math.min(1,(t-i+1)/R)}

/* ---------- storage ---------- */
const KEY='dtsim:v2';
const DEF={market:'stock',capital:1000000,carry:true,
  stock:{quota:5000000,disc:.6,minFee:20,temper:'lively',swing:0},
  fut:{contract:'MTX',dayTrade:true,temper:'random'},
  fx:{pair:'EURUSD',lev:100,temper:'normal'}};
function merge(d,s){const o={...d};for(const k in s){o[k]=(d[k]&&typeof d[k]==='object')?{...d[k],...s[k]}:s[k]}return o}
function load(){try{const s=JSON.parse(localStorage.getItem(KEY)||'null');if(s&&s.cfg)return{cfg:merge(DEF,s.cfg),history:s.history||[],equity:s.equity??null,fav:s.fav||[],hold:s.hold||{},px:s.px||{}}}catch(e){}return{cfg:merge(DEF,{}),history:[],equity:null,fav:[],hold:{},px:{}}}
function save(){try{localStorage.setItem(KEY,JSON.stringify(store))}catch(e){}}
const store=load();
function resetCarry(){store.equity=null;store.hold={};store.px={};store.swing=null;store.swingBase=null;store.swingDay=null}

