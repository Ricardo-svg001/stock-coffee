import * as THREE from 'three';
import * as CANNON from 'cannon-es';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';

const TEST = !!globalThis.__CLAW_TEST__;
const progress=(p,msg)=>{try{globalThis.__clawProgress&&globalThis.__clawProgress(p,msg);}catch(e){}};
const $ = id => document.getElementById(id);
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
const rand=(a,b)=>a+Math.random()*(b-a);
const approach=(v,t,d)=>v<t?Math.min(t,v+d):Math.max(t,v-d);
function gauss(){let u=0,v=0;while(!u)u=Math.random();while(!v)v=Math.random();return Math.sqrt(-2*Math.log(u))*Math.cos(2*Math.PI*v);}
function shuffle(a){for(let i=a.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[a[i],a[j]]=[a[j],a[i]];}return a;}

const FONT='"Noto Sans TC","PingFang TC","Heiti TC","Microsoft JhengHei",sans-serif';
const FONT_EN='Bungee,"Noto Sans TC",sans-serif';

/* =====================================================================
   DATA
   ===================================================================== */
const MACHINES={
  snack:{id:'snack',name:'零食場',en:'SNACK STATION',price:10,guaranteeBase:150,accent:'#FFB23F',accent2:'#FF6A3D',ink:'#1B1205',accentDark:'#9A5600',felt:'#EFCB74',prongs:3,clawScale:0.86,
    desc:'袋裝零食、筒裝餅乾和糖果盒堆滿整台。獎品輕、單價低，最適合練推和撥。',claw:'三爪・小型',prizes:'零食袋・餅乾罐・糖果盒',
    ports:[['lean','靠擋板'],['stack','疊疊樂'],['hang','半懸袋']]},
  select:{id:'select',name:'選物場',en:'PRIZE SELECT',price:20,guaranteeBase:500,accent:'#FF5FA2',accent2:'#B25CFF',ink:'#22061A',accentDark:'#B0205F',felt:'#E9AFC8',prongs:2,clawScale:1.0,
    desc:'原創娃娃和限定公仔盒。機台會標示保證取物金額，雙桿橋夾是招牌玩法。',claw:'二爪・寬掌',prizes:'娃娃・公仔盒',
    ports:[['bridge','雙桿橋夾'],['hangPlush','半懸娃娃'],['corner','直立靠板']]},
  redeem:{id:'redeem',name:'兌換場',en:'TICKET REDEEM',price:30,guaranteeBase:0,accent:'#3FD9E0',accent2:'#4F7BFF',ink:'#03191B',accentDark:'#0B7378',felt:'#8FD8DC',prongs:3,clawScale:0.92,
    desc:'夾扭蛋拿點數，集點到櫃檯換大獎。每顆都有點數，沒有空爪的獎品。',claw:'三爪・標準',prizes:'扭蛋 20／50／150 點・大獎券',
    ports:[['capsuleHill','扭蛋山'],['hangTicket','半懸大獎券']]},
};
const OWNERS={
  kind:{label:'佛心台主',lv:'EASY',note:'抓力足、上升後不太鬆爪，保夾門檻低，槍口懸得多。',pickup:85,hold:72,jerk:5,lucky:12,guardCm:3,overhang:42,rodGapCm:15.6,time:35,gMul:0.6},
  normal:{label:'一般難度',lv:'NORMAL',note:'抓得起來但常在途中滑落，要靠對位、勾標籤或推槍口。',pickup:60,hold:45,jerk:25,lucky:5,guardCm:9,overhang:30,rodGapCm:13.8,time:30,gMul:1},
  evil:{label:'黑心台主',lv:'HARD',note:'到頂就鬆爪還會晃，擋板高、槍口只露一點，幾乎只能等保夾。',pickup:42,hold:18,jerk:60,lucky:1,guardCm:16,overhang:16,rodGapCm:12.4,time:20,gMul:1.6},
};
const SLIDERS=[
  {k:'price',label:'每次價格',min:5,max:100,step:5,fmt:v=>'NT$'+v},
  {k:'pickup',label:'下爪抓力',min:10,max:100,step:1,fmt:v=>v+'%',help:'合爪、剛離地時的力道'},
  {k:'hold',label:'上升後力道',min:0,max:100,step:1,fmt:v=>v+'%',help:'升到頂、回程途中的維持力'},
  {k:'jerk',label:'到頂晃爪',min:0,max:100,step:1,fmt:v=>v+'%',help:'升到頂時爪子抖動的強度'},
  {k:'lucky',label:'隨機強爪機率',min:0,max:30,step:1,fmt:v=>v+'%'},
  {k:'guarantee',label:'保夾金額',min:0,max:2000,step:10,fmt:v=>v?'NT$'+v:'關閉',help:'累積投入達到後，下一爪變強爪'},
  {k:'guardCm',label:'擋板高度',min:0,max:20,step:1,fmt:v=>v+' cm'},
  {k:'overhang',label:'槍口懸空比例',min:5,max:50,step:1,fmt:v=>v+'%',help:'一鍵擺槍口時，獎品越過洞口邊緣的比例'},
  {k:'rodGapCm',label:'雙桿間距',min:11,max:17,step:0.1,fmt:v=>Number(v).toFixed(1)+' cm',only:'select',help:'公仔盒長 22 cm，桿距越寬越容易掉'},
  {k:'time',label:'操作秒數',min:10,max:60,step:1,fmt:v=>v+' 秒'},
];
function makeParams(mid,oid){
  const m=MACHINES[mid], o=OWNERS[oid];
  return {price:m.price,pickup:o.pickup,hold:o.hold,jerk:o.jerk,lucky:o.lucky,
    guarantee:m.guaranteeBase?Math.round(m.guaranteeBase*o.gMul/10)*10:0,
    guardCm:o.guardCm,overhang:o.overhang,rodGapCm:o.rodGapCm,time:o.time};
}

/* prize catalogue: weight = 抓力需求 (0–1), gripR = 抓取半徑 */
const DEF={
  bear:{group:'plush',name:'糰子熊',mass:0.45,weight:0.32,cost:120,gripR:0.72,tag:true},
  cat:{group:'plush',name:'麻糬貓',mass:0.40,weight:0.30,cost:110,gripR:0.74,tag:true},
  sheep:{group:'plush',name:'雲朵羊',mass:0.42,weight:0.31,cost:110,gripR:0.74,tag:true},
  goose:{group:'plush',name:'毛帽胖鵝',mass:0.44,weight:0.33,cost:120,gripR:0.66,tag:true},
  octo:{group:'plush',name:'章魚丸子',mass:0.42,weight:0.31,cost:110,gripR:0.68,tag:true},
  bag:{group:'bag',name:'零食袋',mass:0.16,weight:0.22,cost:20,gripR:0.62},
  can:{group:'can',name:'洋芋圈圈罐',mass:0.28,weight:0.28,cost:35,gripR:0.42},
  candy:{group:'candy',name:'牛奶糖盒',mass:0.20,weight:0.22,cost:25,gripR:0.55},
  figure:{group:'box',name:'星塵小隊公仔盒',mass:0.70,weight:0.45,cost:350,gripR:0.82},
  cap10:{group:'capsule',name:'白扭蛋',mass:0.10,weight:0.17,points:20,gripR:0.42},
  cap30:{group:'capsule',name:'藍扭蛋',mass:0.10,weight:0.17,points:50,gripR:0.42},
  cap100:{group:'capsule',name:'金扭蛋',mass:0.12,weight:0.20,points:150,gripR:0.42},
  ticket:{group:'ticket',name:'大獎券',mass:0.35,weight:0.34,points:300,gripR:0.70},
};
const SHAPE={
  3:{plush:1.0,bag:0.85,can:0.75,candy:0.8,box:0.55,capsule:0.9,ticket:0.7},
  2:{plush:0.88,bag:0.92,can:0.6,candy:0.85,box:0.75,capsule:0.62,ticket:0.85},
};
const INVENTORY={
  snack:[['bag',16],['can',5],['candy',6]],
  select:[['bear',2],['cat',2],['sheep',2],['goose',2],['octo',2],['figure',4]],
  redeem:[['cap10',18],['cap30',10],['cap100',4],['ticket',2]],
};
const EXCHANGE=[{name:'零食禮盒',pts:200},{name:'保溫杯',pts:500},{name:'大抱枕',pts:1000},{name:'巨無霸糰子熊',pts:2000}];
const POINT_COST=0.8;

/* grip model, shared by the live machine and the owner simulation */
const GRIP={
  hazard:m=>0.02+4*Math.exp(-m*12),
  reach:(d,r)=>clamp(1-Math.pow(d/r,2)*0.85,0,1),
};

/* =====================================================================
   WORLD CONSTANTS
   ===================================================================== */
const G=98, H_STEP=1/120;
const RAIL_Y=10.3, HUB_TOP=8.9;
const HOLE={x0:-4,x1:-1.0,z0:1.0,z1:4};
const XE=-1.0, ZE=1.0, HCX=-2.5, HCZ=2.5;
const HOME={x:HCX,z:HCZ};
const LIM=3.3;
const OPEN_A=0.55, CLOSED_A=-0.16, REST_A=0.06, TIP=1.36;
const MOVE_SPEED=3.0, DROP_SPEED=4.6, LIFT_SPEED=3.8, RET_SPEED=3.0;
const G_STATIC=1,G_PRIZE=2,G_HELD=4,G_CLAW=8;
const UP=new THREE.Vector3(0,1,0);

/* =====================================================================
   STATE
   ===================================================================== */
const S={
  machineId:'snack', ownerId:'normal', P:null, mc:null, built:false, ready:false,
  phase:'menu', phaseT:0, timer:0,
  car:{x:HOME.x,z:HOME.z,vx:0,vz:0}, carAcc:{x:0,z:0}, swing:{x:0,z:0,vx:0,vz:0},
  hubY:HUB_TOP, ang:[], stop:[], input:{x:0,z:0}, keys:{x:0,z:0}, joy:{x:0,z:0},
  held:null, constraint:null, candidate:null, grip:null, strong:false, strongReason:'',
  dropMin:1, touchT:0, jerkT:0, report:null, lastReport:null, releasedPrize:null, playWins:[],
  stats:{spent:0,plays:0,wins:0,prizeCost:0,sinceWin:0,points:0,log:[]},
  view:'front', viewReturn:null, viewReturnT:0, portId:null, presetPrizes:[], presetStart:null,
  celebrateT:0, flapT:0, sound:true, skill:'new', panelOpen:true,
};
S.P=makeParams(S.machineId,S.ownerId);
try{const sv=JSON.parse(localStorage.getItem('clawsim.v1')||'null');if(sv&&MACHINES[sv.machineId]&&OWNERS[sv.ownerId]){S.machineId=sv.machineId;S.ownerId=sv.ownerId;S.P=Object.assign(makeParams(sv.machineId,sv.ownerId),sv.P||{});}}catch(e){}
function saveSettings(){try{localStorage.setItem('clawsim.v1',JSON.stringify({machineId:S.machineId,ownerId:S.ownerId,P:S.P}));}catch(e){}}
const D=()=>({guard:S.P.guardCm/10, rodGap:S.P.rodGapCm/10, ov:S.P.overhang/100});

/* =====================================================================
   RENDERER
   ===================================================================== */
const canvas=$('stage');
let renderer, composer, bloom, controls, quality='high', qualityAuto=true;
const isLight=()=>!!(document.documentElement.classList&&document.documentElement.classList.contains('sc-light'));
const scene=new THREE.Scene();
scene.background=new THREE.Color(0x07080f);
scene.fog=new THREE.FogExp2(0x07080f,0.02);
const camera=new THREE.PerspectiveCamera(46,1,0.1,220);
camera.position.set(14,9,24);
const camLook=new THREE.Vector3(0,3,0);
/* 低階顯示卡（內顯、軟體繪圖）或記憶體少的電腦，一開始就用低畫質 */
function gpuName(gl){
  try{const ext=gl.getExtension('WEBGL_debug_renderer_info');return String((ext?gl.getParameter(ext.UNMASKED_RENDERER_WEBGL):gl.getParameter(gl.RENDERER))||'');}catch(e){return '';}
}
function looksLowEnd(gpu){
  if(/swiftshader|llvmpipe|software|microsoft basic|mesa offscreen/i.test(gpu))return true;
  if(/intel\(r\)? (hd|uhd) graphics( \d{3})?\b/i.test(gpu)&&!/iris/i.test(gpu))return true;
  if(/mali-[gt]?[0-7]\d\b|adreno \(tm\) [3-5]\d\d/i.test(gpu))return true;
  const mem=navigator.deviceMemory,cores=navigator.hardwareConcurrency||8;
  return (mem&&mem<=4)||cores<=2;
}
function canvasSize(){const w=canvas.clientWidth||innerWidth,h=canvas.clientHeight||innerHeight;return [Math.max(0,Math.round(w)),Math.max(0,Math.round(h))];}
const store={get(k){try{return localStorage.getItem(k);}catch(e){return null;}},set(k,v){try{v==null?localStorage.removeItem(k):localStorage.setItem(k,v);}catch(e){}}};
/* 上次 3D 中途當掉（顯示卡重置）就用安全模式：低畫質、不要求高效能顯示卡、不抗鋸齒 */
let safeMode=store.get('claw.gpuCrash')==='1';
const WEBGL_HELP='這台電腦的瀏覽器目前無法建立 3D 畫面（WebGL）。請試試：① 完全關閉瀏覽器（所有視窗）再重新開啟；② Chrome／Edge：設定 → 系統 → 開啟「使用圖形加速功能（可用時）」，再重新啟動瀏覽器；③ 更新瀏覽器與顯示卡驅動程式；④ 換用 Chrome、Edge 或 Safari 的最新版。';
function createRenderer(){
  const tries=safeMode
    ?[{antialias:false,powerPreference:'default'},{antialias:false,powerPreference:'low-power'}]
    :[{antialias:quality==='high',powerPreference:'high-performance'},{antialias:false,powerPreference:'default'},{antialias:false,powerPreference:'low-power'}];
  let last;
  for(const opt of tries){
    try{return new THREE.WebGLRenderer(Object.assign({canvas,failIfMajorPerformanceCaveat:false},opt));}
    catch(e){last=e;console.warn('[claw] WebGL 建立失敗，改用較低設定重試',opt,e&&e.message);}
  }
  throw last||new Error('WebGL unavailable');
}
if(!TEST){
  try{const q=localStorage.getItem('claw.quality');if(q==='high'||q==='low'){quality=q;qualityAuto=false;}}catch(e){}
  if(safeMode)quality='low';
  try{renderer=createRenderer();}
  catch(e){const err=new Error(WEBGL_HELP);err.friendly=true;progress(-1,WEBGL_HELP);throw err;}
  const gpu=gpuName(renderer.getContext());S.gpu=gpu;
  if(qualityAuto&&looksLowEnd(gpu))quality='low';
  renderer.outputColorSpace=THREE.SRGBColorSpace;
  renderer.toneMapping=THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure=1.05;
  renderer.shadowMap.enabled=true;
  renderer.shadowMap.type=quality==='high'?THREE.PCFSoftShadowMap:THREE.PCFShadowMap;
  composer=new EffectComposer(renderer);
  composer.addPass(new RenderPass(scene,camera));
  bloom=new UnrealBloomPass(new THREE.Vector2(256,256),0.55,0.5,0.86);
  composer.addPass(bloom);
  composer.addPass(new OutputPass());
  controls=new OrbitControls(camera,canvas);
  controls.enabled=false; controls.enableDamping=true; controls.target.set(0,3,0);
  controls.minDistance=6; controls.maxDistance=45; controls.maxPolarAngle=Math.PI*0.53;
  scene.environment=makeEnv();
  renderer.setPixelRatio(pixelRatioFor());composer.setPixelRatio(pixelRatioFor());bloom.enabled=quality==='high';
  /* 顯示卡重置（內顯或驅動不穩時常見）：記下來，下次自動用安全模式，並嘗試就地恢復 */
  let lostT=null;
  canvas.addEventListener('webglcontextlost',e=>{
    e.preventDefault();store.set('claw.gpuCrash','1');S.gpuLost=true;
    toast('顯示卡暫時中斷 3D 畫面，正在恢復…');
    lostT=setTimeout(()=>{progress(-1,'3D 畫面被瀏覽器中斷。已改用省電的安全模式，請按「重新整理」。若一直發生，'+WEBGL_HELP.slice(WEBGL_HELP.indexOf('請試試')));$('menu').hidden=false;$('hud').hidden=true;$('load').hidden=false;},4000);
  });
  canvas.addEventListener('webglcontextrestored',()=>{clearTimeout(lostT);S.gpuLost=false;setQuality('low',true);toast('3D 畫面已恢復，改用低畫質');});
  /* 成功運作 20 秒就清掉安全模式記號 */
  setTimeout(()=>{if(!S.gpuLost)store.set('claw.gpuCrash',null);},20000);
}
function pixelRatioFor(){const coarse=matchMedia('(pointer:coarse)').matches;return quality==='high'?Math.min(devicePixelRatio||1,coarse?1.6:2):Math.min(devicePixelRatio||1,1);}
function applyQuality(){
  if(TEST)return;
  renderer.setPixelRatio(pixelRatioFor());composer.setPixelRatio(pixelRatioFor());
  bloom.enabled=quality==='high';
  if(spot){const n=quality==='high'?2048:1024;if(spot.shadow.mapSize.x!==n){spot.shadow.mapSize.set(n,n);if(spot.shadow.map){spot.shadow.map.dispose();spot.shadow.map=null;}}}
  onResize();
  const b=$('btnQuality');if(b)b.textContent='畫質：'+(quality==='high'?'高':'低')+(qualityAuto?'（自動）':'');
}
function setQuality(q,auto=false){quality=q;qualityAuto=auto;if(!auto){try{localStorage.setItem('claw.quality',q);}catch(e){}}applyQuality();}
function makeEnv(){
  const es=new THREE.Scene();
  es.add(new THREE.Mesh(new THREE.BoxGeometry(40,20,40),new THREE.MeshBasicMaterial({color:0x0e1020,side:THREE.BackSide})));
  const panels=[[0xffffff,[0,9.6,0],[14,0.2,14],1.8],[0xff5fa2,[-19.5,4,0],[0.2,5,26],2.6],[0x3fd9e0,[19.5,4,0],[0.2,5,26],2.6],[0xffb23f,[0,4,-19.5],[26,4,0.2],2.2],[0xdde4ff,[0,5,19.5],[22,6,0.2],0.9]];
  for(const [c,p,s,i] of panels){const m=new THREE.Mesh(new THREE.BoxGeometry(...s),new THREE.MeshBasicMaterial({color:new THREE.Color(c).multiplyScalar(i)}));m.position.set(...p);es.add(m);}
  const pm=new THREE.PMREMGenerator(renderer);const tex=pm.fromScene(es,0.03).texture;pm.dispose();return tex;
}

/* =====================================================================
   SHARED GEOMETRY / MATERIALS / TEXTURE HELPERS
   ===================================================================== */
const SG=new THREE.SphereGeometry(1,32,22);
const HEMI=new THREE.SphereGeometry(1,32,14,0,Math.PI*2,0,Math.PI/2);
const CYL=new THREE.CylinderGeometry(1,1,1,28);
const M={
  chrome:new THREE.MeshStandardMaterial({color:0xe3e6ee,metalness:1,roughness:0.16}),
  steel:new THREE.MeshStandardMaterial({color:0xaeb4c2,metalness:0.9,roughness:0.32}),
  darkMetal:new THREE.MeshStandardMaterial({color:0x1d1f28,metalness:0.7,roughness:0.42}),
  black:new THREE.MeshStandardMaterial({color:0x0c0d12,roughness:0.55}),
  rubber:new THREE.MeshStandardMaterial({color:0x17171c,roughness:0.9}),
  eye:new THREE.MeshStandardMaterial({color:0x121014,roughness:0.12,metalness:0.1}),
  white:new THREE.MeshBasicMaterial({color:0xffffff}),
  nose:new THREE.MeshStandardMaterial({color:0x2a1c1c,roughness:0.3}),
  blush:new THREE.MeshStandardMaterial({color:0xff8fa8,roughness:0.9,transparent:true,opacity:0.8}),
  glass:new THREE.MeshPhysicalMaterial({color:0xffffff,roughness:0.03,metalness:0,transparent:true,opacity:0.08,depthWrite:false,envMapIntensity:1.6,clearcoat:1,clearcoatRoughness:0.02}),
  acrylic:new THREE.MeshPhysicalMaterial({color:0xd8f4ff,roughness:0.05,transparent:true,opacity:0.22,depthWrite:false,envMapIntensity:1.4,clearcoat:1}),
  chute:new THREE.MeshStandardMaterial({color:0x0b0b12,roughness:0.85}),
  orange:new THREE.MeshStandardMaterial({color:0xff9a2e,roughness:0.5}),
};
function mesh(geo,mat,o={}){
  const m=new THREE.Mesh(geo,mat);
  if(o.pos)m.position.set(...o.pos);
  if(o.rot)m.rotation.set(...o.rot);
  if(o.scale!=null){typeof o.scale==='number'?m.scale.setScalar(o.scale):m.scale.set(...o.scale);}
  m.castShadow=o.cast!==false; m.receiveShadow=o.recv!==false;
  return m;
}
function fabric(hex,sheen='#ffffff'){return new THREE.MeshPhysicalMaterial({color:hex,roughness:0.93,sheen:1,sheenRoughness:0.45,sheenColor:new THREE.Color(sheen)});}
function hdr(hex,k){return new THREE.Color(hex).multiplyScalar(k);}
const texCache=new Map();
function ctex(key,w,h,draw,opt={}){
  if(key&&texCache.has(key))return texCache.get(key);
  const c=document.createElement('canvas');c.width=w;c.height=h;
  const g=c.getContext('2d');draw(g,w,h);
  const t=new THREE.CanvasTexture(c);t.colorSpace=THREE.SRGBColorSpace;t.anisotropy=8;
  if(opt.repeat){t.wrapS=t.wrapT=THREE.RepeatWrapping;t.repeat.set(...opt.repeat);}
  t.userData.canvas=c;t.userData.g=g;
  if(key)texCache.set(key,t);
  return t;
}
function rr(g,x,y,w,h,r){g.beginPath();g.moveTo(x+r,y);g.arcTo(x+w,y,x+w,y+h,r);g.arcTo(x+w,y+h,x,y+h,r);g.arcTo(x,y+h,x,y,r);g.arcTo(x,y,x+w,y,r);g.closePath();}
function fitFont(g,text,maxW,size,weight,fam=FONT){let s=size;for(;s>10;s-=2){g.font=`${weight} ${s}px ${fam}`;if(g.measureText(text).width<=maxW)break;}return s;}
function star(g,x,y,r,n=5){g.beginPath();for(let i=0;i<n*2;i++){const a=i*Math.PI/n-Math.PI/2,rr2=i%2?r*0.45:r;g.lineTo(x+Math.cos(a)*rr2,y+Math.sin(a)*rr2);}g.closePath();}
function seeded(s){return()=>{s=(s*16807)%2147483647;return(s-1)/2147483646;};}

/* =====================================================================
   PRIZE TEXTURES (all brands invented for this simulator)
   ===================================================================== */
const BAGS=[
  {name:'脆脆薯條',sub:'海鹽口味',bg:'#E2412C',bg2:'#FFB13B',fg:'#FFF6E0'},
  {name:'海苔米香',sub:'香脆米菓',bg:'#1E6A49',bg2:'#8BD17C',fg:'#F4FFE9'},
  {name:'章魚燒球',sub:'醬燒風味',bg:'#6B2FA6',bg2:'#FF7FB5',fg:'#FFF0FA'},
  {name:'黑糖麻花',sub:'古早味',bg:'#5A341E',bg2:'#D99A4E',fg:'#FFF1DD'},
  {name:'玉米濃湯脆',sub:'濃郁奶香',bg:'#F0BE2C',bg2:'#FF8A3D',fg:'#3B2405'},
  {name:'檸檬蝦餅',sub:'清爽檸檬',bg:'#2C7DD4',bg2:'#9FE7FF',fg:'#F2FBFF'},
];
function bagTex(v){return ctex('bag-'+v.name,512,704,(g,w,h)=>{
  const gr=g.createLinearGradient(0,0,w*0.4,h);gr.addColorStop(0,v.bg2);gr.addColorStop(0.5,v.bg);gr.addColorStop(1,v.bg);g.fillStyle=gr;g.fillRect(0,0,w,h);
  g.save();g.translate(w/2,h*0.62);g.fillStyle='rgba(255,255,255,0.13)';for(let i=0;i<14;i++){g.rotate(Math.PI*2/14);g.beginPath();g.moveTo(0,0);g.lineTo(-44,-560);g.lineTo(44,-560);g.fill();}g.restore();
  for(const y0 of [0,h-56]){g.fillStyle='rgba(0,0,0,0.24)';g.fillRect(0,y0,w,56);for(let x=0;x<w;x+=14){g.fillStyle='rgba(255,255,255,0.3)';g.fillRect(x,y0,5,56);}}
  g.textAlign='center';g.textBaseline='middle';
  g.fillStyle='rgba(255,255,255,0.93)';rr(g,w/2-112,84,224,54,27);g.fill();
  g.fillStyle=v.bg;g.font=`700 30px ${FONT}`;g.fillText('脆口工坊',w/2,112);
  const n=v.name,lines=n.length>3?[n.slice(0,Math.ceil(n.length/2)),n.slice(Math.ceil(n.length/2))]:[n];
  g.lineJoin='round';
  lines.forEach((ln,i)=>{const s=fitFont(g,ln,w-70,126,900);const y=236+i*(s+6);g.lineWidth=18;g.strokeStyle='rgba(0,0,0,0.33)';g.strokeText(ln,w/2,y);g.fillStyle=v.fg;g.fillText(ln,w/2,y);});
  const cy=h*0.71;
  for(let i=0;i<7;i++){g.save();g.translate(w/2+(i-3)*48,cy+Math.sin(i*1.7)*24);g.rotate(i*0.7);g.fillStyle=i%2?'#F7D27A':'#EDBE55';g.beginPath();g.ellipse(0,0,46,30,0,0,Math.PI*2);g.fill();g.strokeStyle='rgba(120,70,10,0.35)';g.lineWidth=3;g.stroke();g.restore();}
  g.fillStyle=v.fg;g.font=`700 36px ${FONT}`;g.fillText(v.sub,w/2,h*0.855);
  g.globalAlpha=0.8;g.font=`500 21px ${FONT}`;g.fillText('淨重 60 公克',w/2,h*0.855+42);g.globalAlpha=1;
});}
const CANS=[{name:'洋芋圈圈',bg:'#C8232C',fg:'#FFF4D6'},{name:'起司圈圈',bg:'#F2A900',fg:'#2B1A00'}];
function canTex(v){return ctex('can-'+v.name,1024,384,(g,w,h)=>{
  g.fillStyle=v.bg;g.fillRect(0,0,w,h);
  g.fillStyle='rgba(255,255,255,0.12)';for(let x=-h;x<w;x+=70){g.beginPath();g.moveTo(x,h);g.lineTo(x+h,0);g.lineTo(x+h+30,0);g.lineTo(x+30,h);g.fill();}
  g.fillStyle='rgba(0,0,0,0.25)';g.fillRect(0,0,w,34);g.fillRect(0,h-34,w,34);
  g.textAlign='center';g.textBaseline='middle';
  for(const cx of [w*0.25,w*0.75]){
    g.fillStyle='rgba(255,255,255,0.9)';g.beginPath();g.arc(cx,h*0.47,130,0,Math.PI*2);g.fill();
    g.fillStyle=v.bg;g.font=`900 64px ${FONT}`;g.fillText(v.name.slice(0,2),cx,h*0.4);g.fillText(v.name.slice(2),cx,h*0.58);
  }
  g.fillStyle=v.fg;g.font=`700 30px ${FONT}`;g.fillText('分享筒・110 公克',w*0.5,h*0.86);
});}
function candyTex(){return ctex('candy',512,320,(g,w,h)=>{
  g.fillStyle='#FFF8EC';g.fillRect(0,0,w,h);
  const r=seeded(7);g.fillStyle='#2b2626';for(let i=0;i<9;i++){g.beginPath();g.ellipse(r()*w,r()*h,30+r()*40,20+r()*28,r()*3,0,Math.PI*2);g.fill();}
  g.fillStyle='#3D7BD9';rr(g,40,90,w-80,140,26);g.fill();
  g.textAlign='center';g.textBaseline='middle';g.fillStyle='#fff';g.font=`900 84px ${FONT}`;g.fillText('牛奶糖',w/2,160);
  g.fillStyle='#3D7BD9';g.font=`700 26px ${FONT}`;g.fillText('北海牧場風味',w/2,272);
});}
function figureTex(face){return ctex('fig-'+face,512,384,(g,w,h)=>{
  const gr=g.createLinearGradient(0,0,0,h);gr.addColorStop(0,'#3A1D6E');gr.addColorStop(1,'#120A2A');g.fillStyle=gr;g.fillRect(0,0,w,h);
  const r=seeded(face==='front'?11:23);g.fillStyle='rgba(255,255,255,0.8)';for(let i=0;i<40;i++){g.globalAlpha=r()*0.8;g.fillRect(r()*w,r()*h,2,2);}g.globalAlpha=1;
  g.textAlign='center';g.textBaseline='middle';
  if(face==='front'){
    g.fillStyle='#0B0718';rr(g,110,40,292,280,20);g.fill();g.strokeStyle='#FFD86B';g.lineWidth=6;rr(g,110,40,292,280,20);g.stroke();
    const cx=256,cy=200;
    g.fillStyle='#F4F1FF';g.beginPath();g.ellipse(cx-34,cy-95,16,46,-0.15,0,Math.PI*2);g.fill();g.beginPath();g.ellipse(cx+34,cy-95,16,46,0.15,0,Math.PI*2);g.fill();
    g.fillStyle='#E9E6FF';g.beginPath();g.arc(cx,cy-30,58,0,Math.PI*2);g.fill();
    g.fillStyle='#7CD3FF';g.globalAlpha=0.65;g.beginPath();g.ellipse(cx,cy-28,42,32,0,0,Math.PI*2);g.fill();g.globalAlpha=1;
    g.fillStyle='#1A1430';g.beginPath();g.arc(cx-14,cy-30,6,0,Math.PI*2);g.arc(cx+14,cy-30,6,0,Math.PI*2);g.fill();
    g.fillStyle='#E9E6FF';rr(g,cx-50,cy+20,100,90,30);g.fill();g.fillStyle='#FF6FA8';g.fillRect(cx-50,cy+52,100,14);
    g.fillStyle='#FFD86B';star(g,cx+40,cy+80,14);g.fill();
    g.fillStyle='#FFD86B';g.font=`900 36px ${FONT}`;g.fillText('星塵小隊',w/2,350);
    g.fillStyle='#FF6FA8';rr(g,8,10,96,40,8);g.fill();g.fillStyle='#fff';g.font=`900 22px ${FONT}`;g.fillText('限定版',56,31);
  }else{
    g.fillStyle='#FFD86B';g.font=`900 54px ${FONT}`;g.fillText('星塵小隊',w/2,h*0.42);
    g.fillStyle='#fff';g.font=`400 30px ${FONT_EN}`;g.fillText('MOONSUGAR',w/2,h*0.62);
    g.font=`500 22px ${FONT}`;g.fillStyle='rgba(255,255,255,0.7)';g.fillText('月糖玩具・盒玩系列',w/2,h*0.78);
  }
});}
function ticketTex(){return ctex('ticket',512,256,(g,w,h)=>{
  const gr=g.createLinearGradient(0,0,w,h);gr.addColorStop(0,'#FFE78A');gr.addColorStop(0.5,'#E2A51F');gr.addColorStop(1,'#FFF0B0');g.fillStyle=gr;g.fillRect(0,0,w,h);
  g.strokeStyle='#8A4B00';g.lineWidth=8;g.setLineDash([16,10]);rr(g,18,18,w-36,h-36,20);g.stroke();g.setLineDash([]);
  g.textAlign='center';g.textBaseline='middle';g.fillStyle='#6A2E00';g.font=`900 64px ${FONT}`;g.fillText('大獎券',w/2,h*0.34);
  g.font=`400 92px ${FONT_EN}`;g.fillText('300',w/2,h*0.66);g.font=`900 30px ${FONT}`;g.fillText('點',w/2+120,h*0.7);
});}

/* =====================================================================
   PRIZE MODELS
   ===================================================================== */
function eye(g,x,y,z,s=0.07){g.add(mesh(SG,M.eye,{pos:[x,y,z],scale:[s,s*1.15,s*0.7],cast:false}));g.add(mesh(SG,M.white,{pos:[x+s*0.3,y+s*0.45,z+s*0.55],scale:s*0.3,cast:false}));}
function blush(g,x,y,z,sx){const b=mesh(SG,M.blush,{pos:[x,y,z],scale:[0.09,0.055,0.03],cast:false});b.rotation.y=sx*0.55;g.add(b);}
function addTag(g,pos,color){
  const ring=mesh(new THREE.TorusGeometry(0.1,0.022,8,20),M.steel,{pos});ring.rotation.y=Math.PI/2;g.add(ring);
  const card=new THREE.Mesh(new THREE.BoxGeometry(0.03,0.2,0.15),new THREE.MeshStandardMaterial({color,roughness:0.6}));card.position.set(pos[0],pos[1]-0.17,pos[2]+0.07);card.rotation.z=0.25;card.castShadow=true;g.add(card);
  return new THREE.Vector3(...pos);
}
const PLUSH_COLORS={
  bear:[{main:'#C98B5B',belly:'#F3DCC0',tag:'#E8412C'},{main:'#9DB6EA',belly:'#EEF3FF',tag:'#2C6FD8'},{main:'#F3B5C8',belly:'#FFF0F4',tag:'#D8306A'}],
  cat:[{main:'#F4E6D2',ear:'#F7A9B8',st:'#E2B98C',tag:'#2C6FD8'},{main:'#6B6B78',ear:'#F2A3B3',st:'#4C4C57',tag:'#E8412C'}],
  sheep:[{wool:'#F7F4EE',face:'#3D3340',tag:'#E8A41E'},{wool:'#FFE2EE',face:'#5A3B4A',tag:'#7A4CE0'}],
  goose:[{main:'#FAFAF6',hat:'#E8412C',tag:'#2C6FD8'},{main:'#FAFAF6',hat:'#3C7BE8',tag:'#E8412C'}],
  octo:[{main:'#FF7A6B',spot:'#FFC2B8',tag:'#2C6FD8'},{main:'#B48CFF',spot:'#E3D4FF',tag:'#E8A41E'}],
};
function buildBear(c){
  const g=new THREE.Group(),fur=fabric(c.main,'#fff2e2'),cream=fabric(c.belly);
  g.add(mesh(SG,fur,{pos:[0,-0.28,0],scale:[0.66,0.6,0.6]}));
  g.add(mesh(SG,fur,{pos:[0,0.46,0],scale:[0.6,0.54,0.56]}));
  for(const sx of [-1,1]){
    g.add(mesh(SG,fur,{pos:[sx*0.4,0.88,-0.02],scale:[0.2,0.2,0.13]}));
    g.add(mesh(SG,cream,{pos:[sx*0.4,0.88,0.07],scale:[0.11,0.11,0.06],cast:false}));
    g.add(mesh(SG,fur,{pos:[sx*0.57,-0.12,0.22],scale:[0.2,0.25,0.2]}));
    g.add(mesh(SG,fur,{pos:[sx*0.32,-0.8,0.24],scale:[0.24,0.17,0.28]}));
    g.add(mesh(SG,cream,{pos:[sx*0.32,-0.82,0.48],scale:[0.13,0.1,0.05],cast:false}));
    eye(g,sx*0.2,0.56,0.5);blush(g,sx*0.37,0.38,0.44,sx);
  }
  g.add(mesh(SG,cream,{pos:[0,0.35,0.47],scale:[0.22,0.16,0.14]}));
  g.add(mesh(SG,M.nose,{pos:[0,0.42,0.6],scale:[0.075,0.05,0.04],cast:false}));
  g.add(mesh(SG,cream,{pos:[0,-0.24,0.4],scale:[0.38,0.38,0.24],cast:false}));
  const tag=addTag(g,[0,1.02,0],c.tag);
  return {group:g,shapes:[[new CANNON.Sphere(0.62),[0,-0.28,0]],[new CANNON.Sphere(0.55),[0,0.46,0]]],tag};
}
function buildCat(c){
  const g=new THREE.Group(),fur=fabric(c.main),inner=fabric(c.ear),st=fabric(c.st);
  g.add(mesh(SG,fur,{pos:[0,0,0],scale:[0.78,0.62,0.68]}));
  const cone=new THREE.ConeGeometry(0.2,0.34,24);
  for(const sx of [-1,1]){
    g.add(mesh(cone,fur,{pos:[sx*0.42,0.58,0],rot:[0,0,-sx*0.38]}));
    g.add(mesh(cone,inner,{pos:[sx*0.41,0.56,0.07],rot:[0,0,-sx*0.38],scale:[0.6,0.7,0.4],cast:false}));
    const arc=mesh(new THREE.TorusGeometry(0.075,0.018,8,16,Math.PI),M.eye,{pos:[sx*0.24,0.1,0.62],cast:false});g.add(arc);
    blush(g,sx*0.42,-0.02,0.54,sx);
    for(const k of [-1,1]){const w=mesh(CYL,M.eye,{pos:[sx*0.62,-0.02+k*0.05,0.4],scale:[0.008,0.26,0.008],cast:false});w.rotation.z=Math.PI/2+k*0.15*sx;w.rotation.y=-sx*0.5;g.add(w);}
    g.add(mesh(SG,fabric('#ffffff'),{pos:[sx*0.18,-0.5,0.42],scale:[0.15,0.1,0.12]}));
  }
  for(let i=-1;i<=1;i++)g.add(mesh(SG,st,{pos:[i*0.13,0.5,0.32],scale:[0.05,0.13,0.05],rot:[0.6,0,0],cast:false}));
  g.add(mesh(SG,M.blush,{pos:[0,0.02,0.67],scale:[0.04,0.03,0.03],cast:false}));
  for(const sx of [-1,1]){const m=mesh(new THREE.TorusGeometry(0.045,0.013,8,12,Math.PI),M.eye,{pos:[sx*0.045,-0.05,0.665],rot:[0,0,Math.PI],cast:false});g.add(m);}
  const tail=mesh(new THREE.TorusGeometry(0.3,0.08,10,24,Math.PI*0.9),fur,{pos:[0.3,-0.15,-0.55],rot:[0,0.4,0.6]});g.add(tail);
  const tag=addTag(g,[0.45,0.78,0],c.tag);
  return {group:g,shapes:[[new CANNON.Sphere(0.64),[0,0,0]]],tag};
}
function buildSheep(c){
  const g=new THREE.Group(),wool=fabric(c.wool),face=fabric(c.face);
  const n=18;for(let i=0;i<n;i++){const y=1-(i/(n-1))*2,r=Math.sqrt(1-y*y),a=i*2.399;const p=[Math.cos(a)*r*0.5,y*0.46,Math.sin(a)*r*0.5];if(p[2]>0.3&&Math.abs(p[1])<0.25&&Math.abs(p[0])<0.25)continue;g.add(mesh(SG,wool,{pos:p,scale:0.27+((i*37)%5)*0.012}));}
  g.add(mesh(SG,wool,{pos:[0,0,0],scale:[0.56,0.52,0.54]}));
  g.add(mesh(SG,face,{pos:[0,0.06,0.5],scale:[0.28,0.33,0.2]}));
  for(const sx of [-1,1]){
    g.add(mesh(SG,face,{pos:[sx*0.36,0.18,0.42],scale:[0.16,0.06,0.08],rot:[0,0,sx*0.5]}));
    g.add(mesh(SG,M.white,{pos:[sx*0.11,0.13,0.67],scale:[0.055,0.06,0.03],cast:false}));
    g.add(mesh(SG,M.eye,{pos:[sx*0.11,0.12,0.69],scale:[0.03,0.035,0.02],cast:false}));
    for(const sz of [-1,1])g.add(mesh(CYL,face,{pos:[sx*0.24,-0.56,sz*0.2],scale:[0.09,0.26,0.09]}));
  }
  for(let i=0;i<3;i++)g.add(mesh(SG,wool,{pos:[(i-1)*0.12,0.42,0.38],scale:0.11}));
  const tag=addTag(g,[0,0.78,0],c.tag);
  return {group:g,shapes:[[new CANNON.Sphere(0.7),[0,0,0]]],tag};
}
function buildGoose(c){
  const g=new THREE.Group(),body=fabric(c.main),hat=fabric(c.hat);
  g.add(mesh(SG,body,{pos:[0,-0.05,0],scale:[0.6,0.74,0.58]}));
  g.add(mesh(new THREE.ConeGeometry(0.11,0.26,20),M.orange,{pos:[0,0.24,0.66],rot:[Math.PI/2,0,0]}));
  for(const sx of [-1,1]){
    eye(g,sx*0.18,0.42,0.48,0.06);blush(g,sx*0.32,0.24,0.47,sx);
    g.add(mesh(SG,body,{pos:[sx*0.58,-0.06,0],scale:[0.12,0.34,0.26],rot:[0,0,sx*0.22]}));
    g.add(mesh(SG,M.orange,{pos:[sx*0.2,-0.78,0.2],scale:[0.16,0.05,0.22]}));
  }
  g.add(mesh(HEMI,hat,{pos:[0,0.56,0],scale:[0.44,0.4,0.44]}));
  g.add(mesh(new THREE.TorusGeometry(0.42,0.07,10,32),fabric('#ffffff'),{pos:[0,0.58,0],rot:[Math.PI/2,0,0]}));
  g.add(mesh(SG,fabric('#ffffff'),{pos:[0,1.02,0],scale:0.13}));
  const tag=addTag(g,[0,1.14,0],c.tag);
  return {group:g,shapes:[[new CANNON.Sphere(0.58),[0,-0.2,0]],[new CANNON.Sphere(0.48),[0,0.35,0]]],tag};
}
function buildOcto(c){
  const g=new THREE.Group(),skin=fabric(c.main),spot=fabric(c.spot);
  g.add(mesh(SG,skin,{pos:[0,0.15,0],scale:[0.62,0.58,0.6]}));
  for(let k=0;k<6;k++){const a=k/6*Math.PI*2+0.3;g.add(mesh(SG,skin,{pos:[Math.cos(a)*0.42,-0.42,Math.sin(a)*0.42],scale:[0.17,0.25,0.17]}));g.add(mesh(SG,spot,{pos:[Math.cos(a)*0.52,-0.62,Math.sin(a)*0.52],scale:0.09,cast:false}));}
  for(let k=0;k<4;k++)g.add(mesh(SG,spot,{pos:[Math.cos(k*1.4+2)*0.4,0.38+k*0.05,Math.sin(k*1.4+2)*0.4-0.1],scale:[0.08,0.07,0.04],cast:false}));
  g.add(mesh(new THREE.TorusGeometry(0.585,0.07,10,32),fabric('#ffffff'),{pos:[0,0.36,0],rot:[Math.PI/2,0,0]}));
  g.add(mesh(SG,fabric('#E8412C'),{pos:[0.42,0.4,-0.38],scale:0.1}));
  for(const sx of [-1,1]){g.add(mesh(SG,M.white,{pos:[sx*0.2,0.16,0.52],scale:[0.12,0.13,0.06],cast:false}));g.add(mesh(SG,M.eye,{pos:[sx*0.2,0.15,0.57],scale:[0.065,0.075,0.03],cast:false}));blush(g,sx*0.36,0.0,0.47,sx);}
  g.add(mesh(new THREE.TorusGeometry(0.05,0.022,8,16),fabric('#D8432F'),{pos:[0,0.0,0.6],cast:false}));
  const tag=addTag(g,[0.5,0.52,-0.42],c.tag);
  return {group:g,shapes:[[new CANNON.Sphere(0.6),[0,0.12,0]],[new CANNON.Sphere(0.46),[0,-0.32,0]]],tag};
}
const BAG_W=1.25,BAG_H=1.75,BAG_T=0.44;
let bagGeoCache=null;
function bagGeometry(){
  if(bagGeoCache)return bagGeoCache;
  const w=BAG_W,h=BAG_H,t=BAG_T,geo=new THREE.BoxGeometry(w,h,t,16,20,2),p=geo.attributes.position;
  for(let i=0;i<p.count;i++){
    let x=p.getX(i),y=p.getY(i),z=p.getZ(i);const nx=x/(w/2),ny=y/(h/2);
    const seal=Math.abs(ny)>0.87;
    const puff=Math.sqrt(Math.max(0,1-Math.pow(Math.abs(nx),3.2)))*Math.sqrt(Math.max(0,1-Math.pow(Math.abs(ny)/0.87,6)));
    z*=seal?0.05:(0.1+0.9*puff);
    if(seal){y+=(Math.round((nx+1)*9)%2?0.012:-0.012)*Math.sign(y);}
    else{x*=1-0.04*Math.pow(Math.abs(ny),2);}
    p.setXYZ(i,x,y,z);
  }
  geo.computeVertexNormals();bagGeoCache=geo;return geo;
}
function buildBag(v){
  const g=new THREE.Group();
  g.add(mesh(bagGeometry(),new THREE.MeshStandardMaterial({map:bagTex(v),metalness:0.45,roughness:0.34,envMapIntensity:1.3})));
  return {group:g,shapes:[[new CANNON.Box(new CANNON.Vec3(0.6,0.85,0.19)),[0,0,0]]],label:v.name};
}
function buildCan(v){
  const g=new THREE.Group(),lab=new THREE.MeshStandardMaterial({map:canTex(v),roughness:0.45,metalness:0.2});
  g.add(mesh(new THREE.CylinderGeometry(0.36,0.36,1.5,40,1,true),lab,{pos:[0,0,0]}));
  g.add(mesh(new THREE.CylinderGeometry(0.37,0.37,0.06,40),M.chrome,{pos:[0,0.77,0]}));
  g.add(mesh(new THREE.CylinderGeometry(0.37,0.37,0.06,40),M.chrome,{pos:[0,-0.77,0]}));
  g.add(mesh(new THREE.TorusGeometry(0.34,0.03,8,40),M.chrome,{pos:[0,0.8,0],rot:[Math.PI/2,0,0]}));
  return {group:g,shapes:[[new CANNON.Cylinder(0.37,0.37,1.6,14),[0,0,0]]],label:v.name+'罐'};
}
function buildCandy(){
  const g=new THREE.Group(),front=new THREE.MeshStandardMaterial({map:candyTex(),roughness:0.5}),side=new THREE.MeshStandardMaterial({color:'#3D7BD9',roughness:0.5});
  g.add(mesh(new THREE.BoxGeometry(1.2,0.5,0.8),[side,side,front,side,front,front]));
  return {group:g,shapes:[[new CANNON.Box(new CANNON.Vec3(0.6,0.25,0.4)),[0,0,0]]]};
}
function buildFigure(){
  const g=new THREE.Group();
  const fr=new THREE.MeshStandardMaterial({map:figureTex('front'),roughness:0.35,metalness:0.1}),sd=new THREE.MeshStandardMaterial({map:figureTex('side'),roughness:0.35}),tp=new THREE.MeshStandardMaterial({color:'#2A1556',roughness:0.4});
  g.add(mesh(new THREE.BoxGeometry(2.2,1.3,1.1),[sd,sd,tp,tp,fr,fr]));
  const win=new THREE.Mesh(new THREE.PlaneGeometry(1.25,0.95),M.acrylic);win.position.set(0,0.09,0.556);g.add(win);
  const win2=win.clone();win2.position.z=-0.556;win2.rotation.y=Math.PI;g.add(win2);
  const tab=mesh(new THREE.BoxGeometry(0.6,0.28,0.02),tp,{pos:[0,0.79,0]});g.add(tab);
  return {group:g,shapes:[[new CANNON.Box(new CANNON.Vec3(1.1,0.65,0.55)),[0,0,0]]]};
}
const CAP_COLORS={cap10:{c:'#F2F4FF',band:'#B9BFD6'},cap30:{c:'#3E8BFF',band:'#1F4DA8'},cap100:{c:'#FFC93C',band:'#B47800'}};
function buildCapsule(kind){
  const g=new THREE.Group(),cc=CAP_COLORS[kind];
  const top=new THREE.MeshPhysicalMaterial({color:cc.c,roughness:0.08,transparent:true,opacity:kind==='cap10'?0.45:0.78,clearcoat:1,metalness:kind==='cap100'?0.6:0});
  const egg=new THREE.Group();g.add(egg);egg.scale.set(1,1.3,1);
  egg.add(mesh(HEMI,top,{scale:0.42}));
  egg.add(mesh(new THREE.SphereGeometry(0.42,32,14,0,Math.PI*2,Math.PI/2,Math.PI/2),new THREE.MeshPhysicalMaterial({color:'#FBFBFF',roughness:0.25,clearcoat:0.8})));
  egg.add(mesh(new THREE.TorusGeometry(0.422,0.028,8,40),new THREE.MeshStandardMaterial({color:cc.band,roughness:0.4}),{rot:[Math.PI/2,0,0],cast:false}));
  g.add(mesh(SG,fabric(['#FF7A6B','#7CC6FF','#FFD86B','#B48CFF'][Math.floor(Math.random()*4)]),{pos:[0,0.1,0],scale:0.2,cast:false}));
  return {group:g,shapes:[[new CANNON.Sphere(0.4),[0,0.14,0]],[new CANNON.Sphere(0.4),[0,-0.14,0]]]};
}
function buildTicket(){
  const g=new THREE.Group(),f=new THREE.MeshStandardMaterial({map:ticketTex(),metalness:0.55,roughness:0.3}),s=new THREE.MeshStandardMaterial({color:'#D4961A',metalness:0.7,roughness:0.3});
  g.add(mesh(new THREE.BoxGeometry(2.0,0.4,1.0),[s,s,f,s,s,s]));
  return {group:g,shapes:[[new CANNON.Box(new CANNON.Vec3(1.0,0.2,0.5)),[0,0,0]]]};
}
function buildPrizeModel(kind){
  switch(kind){
    case 'bear':return buildBear(PLUSH_COLORS.bear[Math.floor(Math.random()*3)]);
    case 'cat':return buildCat(PLUSH_COLORS.cat[Math.floor(Math.random()*2)]);
    case 'sheep':return buildSheep(PLUSH_COLORS.sheep[Math.floor(Math.random()*2)]);
    case 'goose':return buildGoose(PLUSH_COLORS.goose[Math.floor(Math.random()*2)]);
    case 'octo':return buildOcto(PLUSH_COLORS.octo[Math.floor(Math.random()*2)]);
    case 'bag':return buildBag(BAGS[Math.floor(Math.random()*BAGS.length)]);
    case 'can':return buildCan(CANS[Math.floor(Math.random()*CANS.length)]);
    case 'candy':return buildCandy();
    case 'figure':return buildFigure();
    case 'cap10':case 'cap30':case 'cap100':return buildCapsule(kind);
    case 'ticket':return buildTicket();
  }
}

/* =====================================================================
   CABINET TEXTURES
   ===================================================================== */
function drawSign(g,w,h,mc,P){
  g.clearRect(0,0,w,h);
  const gr=g.createLinearGradient(0,0,0,h);gr.addColorStop(0,'#1c1236');gr.addColorStop(1,'#08060f');g.fillStyle=gr;g.fillRect(0,0,w,h);
  g.fillStyle=mc.accent;g.globalAlpha=0.12;for(let x=-h;x<w;x+=46){g.beginPath();g.moveTo(x,h);g.lineTo(x+h,0);g.lineTo(x+h+16,0);g.lineTo(x+16,h);g.fill();}g.globalAlpha=1;
  g.strokeStyle=mc.accent;g.lineWidth=10;rr(g,16,16,w-32,h-32,28);g.stroke();
  g.strokeStyle=mc.accent2;g.lineWidth=3;rr(g,34,34,w-68,h-68,18);g.stroke();
  g.textBaseline='middle';g.textAlign='left';
  g.shadowColor=mc.accent;g.shadowBlur=30;g.fillStyle='#fff';g.font=`900 150px ${FONT}`;g.fillText(mc.name,70,h*0.46);g.shadowBlur=0;
  g.fillStyle=mc.accent;g.font=`400 38px ${FONT_EN}`;g.fillText(mc.en,76,h*0.8);
  g.textAlign='right';g.shadowColor=mc.accent;g.shadowBlur=24;g.font=`400 96px ${FONT_EN}`;g.fillText('$'+P.price,w-70,h*0.38);g.shadowBlur=0;
  g.fillStyle='#fff';g.font=`700 34px ${FONT}`;g.fillText('每次 NT$'+P.price,w-72,h*0.64);
  g.font=`700 30px ${FONT}`;g.fillStyle=mc.accent;
  if(P.guarantee>0)g.fillText('保證取物 NT$'+P.guarantee,w-72,h*0.81);
  else if(mc.id==='redeem')g.fillText('集點兌換大獎',w-72,h*0.81);
  else g.fillText('未設保證取物',w-72,h*0.81);
}
function frontDecoTex(mc){return ctex('front-'+mc.id,1024,896,(g,w,h)=>{
  const gr=g.createLinearGradient(0,0,0,h);gr.addColorStop(0,mc.accent);gr.addColorStop(1,mc.accent2);g.fillStyle=gr;g.fillRect(0,0,w,h);
  g.fillStyle='rgba(0,0,0,0.28)';g.fillRect(0,0,w,h);
  const r=seeded(mc.id.length*13);
  for(let i=0;i<70;i++){g.fillStyle=`rgba(255,255,255,${0.06+r()*0.14})`;const x=r()*w,y=r()*h;if(r()<0.5){star(g,x,y,6+r()*16);g.fill();}else{g.beginPath();g.arc(x,y,3+r()*8,0,Math.PI*2);g.fill();}}
  g.fillStyle='rgba(0,0,0,0.35)';g.fillRect(0,h*0.06,w,90);
  g.fillStyle='#fff';g.font=`400 54px ${FONT_EN}`;g.textAlign='center';g.textBaseline='middle';g.fillText(mc.en,w/2,h*0.06+46);
  const dx0=(-3.8+4.8)/9.6*w,dx1=(-1.8+4.8)/9.6*w,dy0=(1-(-4.6+8.4)/8.4)*h,dy1=(1-(-6.8+8.4)/8.4)*h;
  g.fillStyle='#0b0a12';rr(g,dx0-14,dy0-70,dx1-dx0+28,dy1-dy0+84,18);g.fill();
  g.fillStyle=mc.accent;g.font=`900 40px ${FONT}`;g.fillText('取物口',(dx0+dx1)/2,dy0-36);
  g.clearRect(dx0,dy0,dx1-dx0,dy1-dy0);
  g.fillStyle='#fff';g.font=`900 170px ${FONT}`;g.textAlign='left';g.fillText(mc.name,w*0.42,h*0.42);
  g.font=`500 30px ${FONT}`;g.fillStyle='rgba(255,255,255,0.85)';g.fillText('投幣後請在時間內操作搖桿',w*0.43,h*0.58);
  for(const sx of [0.52,0.72]){const cx=w*sx,cy=h*0.78;g.fillStyle='#14121c';g.beginPath();g.arc(cx,cy,62,0,Math.PI*2);g.fill();g.fillStyle='#2b2838';for(let a=0;a<6;a++)for(let k=1;k<=4;k++){const ang=a/6*Math.PI*2+k;g.beginPath();g.arc(cx+Math.cos(ang)*k*12,cy+Math.sin(ang)*k*12,4,0,Math.PI*2);g.fill();}}
  g.fillStyle='#FFE45C';rr(g,w*0.84,h*0.86,140,72,10);g.fill();g.fillStyle='#2a1b00';g.font=`900 22px ${FONT}`;g.textAlign='center';g.fillText('請勿拍打',w*0.84+70,h*0.86+24);g.fillText('搖晃機台',w*0.84+70,h*0.86+52);
});}
function sideDecoTex(mc){return ctex('side-'+mc.id,1024,896,(g,w,h)=>{
  g.fillStyle='#14111f';g.fillRect(0,0,w,h);
  for(let i=-6;i<14;i++){g.fillStyle=i%2?mc.accent:mc.accent2;g.globalAlpha=0.85;g.beginPath();g.moveTo(i*120,h);g.lineTo(i*120+h*0.7,0);g.lineTo(i*120+h*0.7+46,0);g.lineTo(i*120+46,h);g.fill();}g.globalAlpha=1;
  g.fillStyle='rgba(10,8,20,0.55)';g.fillRect(0,h*0.32,w,h*0.36);
  g.textAlign='center';g.textBaseline='middle';g.lineWidth=6;g.strokeStyle='#fff';g.font=`400 120px ${FONT_EN}`;g.strokeText('CLAW',w/2,h*0.5);
});}
function backdropTex(mc){return ctex('back-'+mc.id,1024,1408,(g,w,h)=>{
  const gr=g.createLinearGradient(0,0,0,h);gr.addColorStop(0,mc.accent2);gr.addColorStop(1,mc.accent);g.fillStyle=gr;g.fillRect(0,0,w,h);
  const r=seeded(mc.id.length*31);
  if(mc.id==='snack'){for(let y=0;y<h;y+=90)for(let x=(y/90)%2*45;x<w;x+=90){g.fillStyle='rgba(255,255,255,0.18)';g.beginPath();g.arc(x,y,16,0,Math.PI*2);g.fill();}}
  else if(mc.id==='select'){for(let i=0;i<60;i++){g.fillStyle=`rgba(255,255,255,${0.1+r()*0.25})`;star(g,r()*w,r()*h,8+r()*26,4);g.fill();}}
  else{for(let i=0;i<26;i++){g.save();g.translate(r()*w,r()*h);g.rotate(r()*Math.PI);g.fillStyle='rgba(255,255,255,0.16)';rr(g,-60,-30,120,60,10);g.fill();g.restore();}}
  g.textAlign='center';g.textBaseline='middle';g.fillStyle='rgba(255,255,255,0.95)';
  const lines={snack:['零食','大放送'],select:['精選','好物'],redeem:['集點','換大獎']}[mc.id];
  g.font=`900 210px ${FONT}`;g.shadowColor='rgba(0,0,0,0.25)';g.shadowBlur=20;g.fillText(lines[0],w/2,h*0.3);g.fillText(lines[1],w/2,h*0.48);g.shadowBlur=0;
  g.font=`400 64px ${FONT_EN}`;g.fillStyle='rgba(0,0,0,0.25)';g.fillText(mc.en,w/2,h*0.62);
});}
function feltTex(mc){return ctex('felt-'+mc.id,512,512,(g,w,h)=>{
  g.fillStyle=mc.felt;g.fillRect(0,0,w,h);const r=seeded(5);
  for(let i=0;i<5000;i++){g.fillStyle=`rgba(${r()<0.5?'0,0,0':'255,255,255'},${r()*0.07})`;g.fillRect(r()*w,r()*h,2,2);}
},{repeat:[2,2]});}
function carpetTex(){return ctex('carpet',512,512,(g,w,h)=>{
  g.fillStyle='#14102a';g.fillRect(0,0,w,h);const r=seeded(99);const cols=['#ff5fa2','#3fd9e0','#ffb23f','#8b6cff'];
  for(let i=0;i<46;i++){g.strokeStyle=cols[i%4];g.fillStyle=cols[i%4];g.lineWidth=6;g.globalAlpha=0.55;const x=r()*w,y=r()*h,t=r();
    if(t<0.3){g.beginPath();g.arc(x,y,10+r()*14,0,Math.PI*2);g.stroke();}
    else if(t<0.6){g.beginPath();g.moveTo(x,y);for(let k=1;k<5;k++)g.lineTo(x+k*14,y+(k%2?-14:0));g.stroke();}
    else if(t<0.8){g.beginPath();g.moveTo(x,y-14);g.lineTo(x+14,y+12);g.lineTo(x-14,y+12);g.closePath();g.fill();}
    else{star(g,x,y,12);g.fill();}}
  g.globalAlpha=1;
},{repeat:[9,9]});}
function carpetLightTex(){return ctex('carpet-light',512,512,(g,w,h)=>{
  g.fillStyle='#E6DCCB';g.fillRect(0,0,w,h);const r=seeded(99);const cols=['#D98AA0','#6FBFB8','#E3A85B','#9C8BD0'];
  for(let i=0;i<46;i++){g.strokeStyle=cols[i%4];g.fillStyle=cols[i%4];g.lineWidth=6;g.globalAlpha=0.45;const x=r()*w,y=r()*h,t=r();
    if(t<0.3){g.beginPath();g.arc(x,y,10+r()*14,0,Math.PI*2);g.stroke();}
    else if(t<0.6){g.beginPath();g.moveTo(x,y);for(let k=1;k<5;k++)g.lineTo(x+k*14,y+(k%2?-14:0));g.stroke();}
    else if(t<0.8){g.beginPath();g.moveTo(x,y-14);g.lineTo(x+14,y+12);g.lineTo(x-14,y+12);g.closePath();g.fill();}
    else{star(g,x,y,12);g.fill();}}
  g.globalAlpha=1;
},{repeat:[9,9]});}
function panelTopTex(mc){return ctex('panel-'+mc.id,1024,200,(g,w,h)=>{
  g.fillStyle='#16131f';g.fillRect(0,0,w,h);
  g.strokeStyle=mc.accent;g.lineWidth=4;rr(g,8,8,w-16,h-16,22);g.stroke();
  const jx=(-1.8+4.65)/9.3*w,bx=(1.9+4.65)/9.3*w;
  g.strokeStyle='rgba(255,255,255,0.35)';g.lineWidth=3;g.beginPath();g.arc(jx,h/2,70,0,Math.PI*2);g.stroke();
  g.fillStyle=mc.accent;for(const [dx,dy,a] of [[0,-82,0],[82,0,Math.PI/2],[0,82,Math.PI],[-82,0,-Math.PI/2]]){g.save();g.translate(jx+dx,h/2+dy);g.rotate(a);g.beginPath();g.moveTo(0,-10);g.lineTo(9,6);g.lineTo(-9,6);g.closePath();g.fill();g.restore();}
  g.fillStyle='#fff';g.font=`900 30px ${FONT}`;g.textAlign='center';g.textBaseline='middle';g.fillText('下爪',bx+120,h/2);g.fillText('移動',jx-140,h/2);
  g.fillStyle='rgba(255,255,255,0.5)';g.font=`500 20px ${FONT}`;g.fillText('剩餘時間',w*0.5,30);
});}
function coinTex(price){return ctex('coin-'+price,256,160,(g,w,h)=>{
  g.fillStyle='#0f0e15';rr(g,0,0,w,h,16);g.fill();g.fillStyle='#FFE45C';g.textAlign='center';g.textBaseline='middle';g.font=`400 46px ${FONT_EN}`;g.fillText('NT$'+price,w/2,62);g.fillStyle='#ddd';g.font=`500 24px ${FONT}`;g.fillText('限用 10 元硬幣',w/2,120);
});}
function crownTex(mc){return ctex('crown-'+mc.id,512,512,(g,w,h)=>{
  const gr=g.createRadialGradient(w/2,h/2,10,w/2,h/2,w/2);gr.addColorStop(0,'#fff');gr.addColorStop(0.35,mc.accent);gr.addColorStop(1,mc.accent2);g.fillStyle=gr;g.fillRect(0,0,w,h);
  g.fillStyle='rgba(0,0,0,0.25)';for(let a=0;a<16;a++){g.save();g.translate(w/2,h/2);g.rotate(a*Math.PI/8);g.fillRect(-6,0,12,w);g.restore();}
  g.strokeStyle='#1b1205';g.lineWidth=16;g.lineCap='round';const cx=w/2,cy=h*0.32;
  g.beginPath();g.moveTo(cx,cy-60);g.lineTo(cx,cy);g.stroke();
  g.beginPath();g.moveTo(cx-10,cy);g.quadraticCurveTo(cx-70,cy+30,cx-40,cy+100);g.stroke();
  g.beginPath();g.moveTo(cx+10,cy);g.quadraticCurveTo(cx+70,cy+30,cx+40,cy+100);g.stroke();
  g.fillStyle='#1b1205';g.beginPath();g.arc(cx,cy,26,0,Math.PI*2);g.fill();
});}
function roomSignTex(){return ctex('roomsign',1024,256,(g,w,h)=>{
  g.clearRect(0,0,w,h);g.textAlign='center';g.textBaseline='middle';
  g.lineWidth=10;g.strokeStyle='#ff5fa2';g.shadowColor='#ff5fa2';g.shadowBlur=30;g.font=`900 150px ${FONT}`;g.strokeText('夾夾樂園',w*0.4,h/2);
  g.strokeStyle='#3fd9e0';g.shadowColor='#3fd9e0';g.lineWidth=6;g.font=`400 64px ${FONT_EN}`;g.strokeText('CLAW',w*0.86,h*0.36);g.strokeText('PARK',w*0.86,h*0.68);
});}

/* =====================================================================
   CABINET BUILD
   ===================================================================== */
function buildCabinet(mc,P,interactive){
  const grp=new THREE.Group();
  const paint=new THREE.MeshPhysicalMaterial({color:new THREE.Color(mc.accent).multiplyScalar(0.62),roughness:0.32,metalness:0.25,clearcoat:0.9,clearcoatRoughness:0.18});
  const paintDark=new THREE.MeshPhysicalMaterial({color:new THREE.Color(mc.accent2).multiplyScalar(0.35),roughness:0.35,metalness:0.3,clearcoat:0.8});
  const dark=new THREE.MeshStandardMaterial({color:0x14121d,roughness:0.6,metalness:0.2});
  const ledMat=new THREE.MeshBasicMaterial({color:hdr(mc.accent,2.4)});
  const ledMat2=new THREE.MeshBasicMaterial({color:hdr(mc.accent2,2.0)});
  // ---- base
  grp.add(mesh(new THREE.BoxGeometry(9.6,4.8,8.8),dark,{pos:[0,-6.0,-0.4]}));
  grp.add(mesh(new THREE.BoxGeometry(9.6,3.6,5.8),dark,{pos:[0,-1.8,-1.9]}));
  grp.add(mesh(new THREE.BoxGeometry(5.8,3.6,3.0),dark,{pos:[1.9,-1.8,2.5]}));
  grp.add(mesh(new THREE.BoxGeometry(0.8,3.6,3.0),dark,{pos:[-4.4,-1.8,2.5]}));
  for(const [w,h,x,y] of [[1.0,8.4,-4.3,-4.2],[6.6,8.4,1.5,-4.2],[2.0,4.6,-2.8,-2.3],[2.0,1.6,-2.8,-7.6]])grp.add(mesh(new THREE.BoxGeometry(w,h,0.8),paint,{pos:[x,y,4.4]}));
  const deco=new THREE.Mesh(new THREE.PlaneGeometry(9.6,8.4),new THREE.MeshStandardMaterial({map:frontDecoTex(mc),transparent:true,alphaTest:0.5,roughness:0.38,metalness:0.1}));
  deco.position.set(0,-4.2,4.806);deco.receiveShadow=true;grp.add(deco);
  for(const sx of [-1,1]){const sd=new THREE.Mesh(new THREE.PlaneGeometry(9.6,8.4),new THREE.MeshStandardMaterial({map:sideDecoTex(mc),roughness:0.4}));sd.position.set(sx*4.806,-4.2,0);sd.rotation.y=sx*Math.PI/2;grp.add(sd);}
  grp.add(mesh(new THREE.BoxGeometry(2.0,0.12,0.8),M.rubber,{pos:[-2.8,-6.74,4.4]}));
  grp.add(mesh(new THREE.BoxGeometry(1.9,0.05,0.05),new THREE.MeshBasicMaterial({color:hdr('#fff3d6',2.2)}),{pos:[-2.8,-4.64,4.6],cast:false}));
  const flapPivot=new THREE.Group();flapPivot.position.set(-2.8,-4.6,4.82);
  const flap=new THREE.Mesh(new THREE.PlaneGeometry(2.0,2.2),new THREE.MeshPhysicalMaterial({color:0x2a2440,roughness:0.1,transparent:true,opacity:0.35,depthWrite:false,clearcoat:1}));flap.position.y=-1.1;flapPivot.add(flap);
  flapPivot.add(mesh(new THREE.BoxGeometry(2.0,0.08,0.06),M.chrome,{pos:[0,-2.18,0]}));
  grp.add(flapPivot);
  grp.add(mesh(new THREE.BoxGeometry(9.8,0.6,9.8),M.darkMetal,{pos:[0,-8.7,0]}));
  grp.add(mesh(new THREE.BoxGeometry(9.7,0.06,0.06),ledMat,{pos:[0,-8.38,4.9],cast:false}));
  // rim + deck plates around the glass
  for(const [w,d,x,z] of [[9.6,0.8,0,4.4],[9.6,0.8,0,-4.4],[0.8,8.0,-4.4,0],[0.8,8.0,4.4,0]])grp.add(mesh(new THREE.BoxGeometry(w,0.12,d),M.steel,{pos:[x,-0.05,z]}));
  // ---- interior floor & chute
  const floorMat=new THREE.MeshStandardMaterial({map:feltTex(mc),roughness:0.95});
  const fA=mesh(new THREE.PlaneGeometry(8,5.0),floorMat,{pos:[0,0.004,-1.5],rot:[-Math.PI/2,0,0],cast:false});grp.add(fA);
  const fB=mesh(new THREE.PlaneGeometry(5.0,3.0),floorMat,{pos:[1.5,0.004,2.5],rot:[-Math.PI/2,0,0],cast:false});grp.add(fB);
  for(const [x,z,ry] of [[XE,HCZ,-Math.PI/2],[-4,HCZ,Math.PI/2],[HCX,ZE,0],[HCX,4,Math.PI]]){const w=mesh(new THREE.PlaneGeometry(3.0,3.4),M.chute,{pos:[x,-1.7,z],rot:[0,ry,0],cast:false});grp.add(w);}
  grp.add(mesh(new THREE.PlaneGeometry(3.0,3.0),M.chute,{pos:[HCX,-3.4,HCZ],rot:[-Math.PI/2,0,0],cast:false}));
  grp.add(mesh(new THREE.BoxGeometry(0.06,0.04,3.0),ledMat,{pos:[XE-0.03,-0.2,HCZ],cast:false}));
  grp.add(mesh(new THREE.BoxGeometry(3.0,0.04,0.06),ledMat,{pos:[HCX,-0.2,ZE+0.03],cast:false}));
  grp.add(mesh(new THREE.BoxGeometry(0.1,0.05,3.05),M.chrome,{pos:[XE,0.02,HCZ]}));
  grp.add(mesh(new THREE.BoxGeometry(3.05,0.05,0.1),M.chrome,{pos:[HCX,0.02,ZE]}));
  // ---- posts, glass, backdrop
  const postGeo=new RoundedBoxGeometry(0.55,11.2,0.55,2,0.08);
  for(const sx of [-1,1])for(const sz of [-1,1]){grp.add(mesh(postGeo,paint,{pos:[sx*4.42,5.6,sz*4.42]}));grp.add(mesh(new THREE.BoxGeometry(0.05,10.8,0.05),ledMat,{pos:[sx*4.12,5.5,sz*4.12],cast:false}));}
  const gl=new THREE.PlaneGeometry(8.3,11);
  const gf=new THREE.Mesh(gl,M.glass);gf.position.set(0,5.5,4.12);gf.renderOrder=5;grp.add(gf);
  for(const sx of [-1,1]){const gs=new THREE.Mesh(gl,M.glass);gs.position.set(sx*4.12,5.5,0);gs.rotation.y=sx*Math.PI/2;gs.renderOrder=5;grp.add(gs);}
  const back=new THREE.Mesh(new THREE.PlaneGeometry(8.2,11),new THREE.MeshStandardMaterial({map:backdropTex(mc),roughness:0.7,emissive:0xffffff,emissiveMap:backdropTex(mc),emissiveIntensity:0.22}));
  back.position.set(0,5.5,-4.06);back.receiveShadow=true;grp.add(back);
  for(const sz of [-1,1])grp.add(mesh(new THREE.BoxGeometry(8.5,0.14,0.14),M.chrome,{pos:[0,0.14,sz*4.14]}));
  // ---- ceiling + light box
  grp.add(mesh(new THREE.BoxGeometry(9.6,0.28,9.6),dark,{pos:[0,11.14,0]}));
  const lightPanel=mesh(new THREE.PlaneGeometry(7.6,7.6),new THREE.MeshBasicMaterial({color:hdr('#fff4e2',1.05)}),{pos:[0,10.99,0],rot:[Math.PI/2,0,0],cast:false,recv:false});
  grp.add(lightPanel);
  // ---- header
  const header=new THREE.Group();grp.add(header);
  header.add(mesh(new RoundedBoxGeometry(9.9,3.0,9.9,3,0.18),paintDark,{pos:[0,12.75,0]}));
  const signCanvas=document.createElement('canvas');signCanvas.width=1024;signCanvas.height=300;
  const signTex=new THREE.CanvasTexture(signCanvas);signTex.colorSpace=THREE.SRGBColorSpace;signTex.anisotropy=8;
  drawSign(signCanvas.getContext('2d'),1024,300,mc,P);
  const signMat=new THREE.MeshBasicMaterial({map:signTex,color:new THREE.Color(1.3,1.3,1.3)});
  const sign=new THREE.Mesh(new THREE.PlaneGeometry(9.2,2.7),signMat);sign.position.set(0,12.75,4.965);header.add(sign);
  for(const sx of [-1,1]){const s2=new THREE.Mesh(new THREE.PlaneGeometry(9.2,2.7),signMat);s2.position.set(sx*4.965,12.75,0);s2.rotation.y=sx*Math.PI/2;header.add(s2);}
  const crown=mesh(new THREE.CylinderGeometry(2.3,2.3,0.5,48,1,false,Math.PI/2,Math.PI),paint,{pos:[0,14.22,3.8],rot:[Math.PI/2,0,0]});header.add(crown);
  const crownFace=new THREE.Mesh(new THREE.CircleGeometry(2.0,48,0,Math.PI),new THREE.MeshBasicMaterial({map:crownTex(mc),color:new THREE.Color(1.35,1.35,1.35)}));crownFace.position.set(0,14.25,4.06);header.add(crownFace);
  // bulbs
  const bulbPos=[];
  for(let i=0;i<24;i++){const x=-4.6+i*(9.2/23);bulbPos.push([x,14.17,5.0],[x,11.33,5.0]);}
  for(let i=1;i<6;i++){const y=11.33+i*(2.84/6);bulbPos.push([-4.72,y,5.0],[4.72,y,5.0]);}
  for(let i=0;i<=14;i++){const a=Math.PI*i/14;bulbPos.push([Math.cos(a)*2.15,14.25+Math.sin(a)*2.15,4.1]);}
  const bulbs=new THREE.InstancedMesh(new THREE.SphereGeometry(0.085,10,8),new THREE.MeshBasicMaterial({color:0xffffff}),bulbPos.length);
  const mtx=new THREE.Matrix4();bulbPos.forEach((p,i)=>{mtx.makeTranslation(...p);bulbs.setMatrixAt(i,mtx);bulbs.setColorAt(i,new THREE.Color(1,1,1));});
  header.add(bulbs);
  // ---- control panel
  const panel=new THREE.Group();panel.position.set(0,-0.42,5.45);panel.rotation.x=0.2;grp.add(panel);
  panel.add(mesh(new RoundedBoxGeometry(9.6,0.55,2.0,3,0.14),paint));
  panel.add(mesh(new THREE.PlaneGeometry(9.3,1.8),new THREE.MeshStandardMaterial({map:panelTopTex(mc),roughness:0.5}),{pos:[0,0.281,0],rot:[-Math.PI/2,0,0],cast:false}));
  panel.add(mesh(new THREE.BoxGeometry(9.6,0.05,0.05),ledMat2,{pos:[0,-0.28,1.0],cast:false}));
  const joy=new THREE.Group();joy.position.set(-1.8,0.28,0.05);panel.add(joy);
  joy.add(mesh(CYL,M.chrome,{scale:[0.55,0.04,0.55]}));
  joy.add(mesh(HEMI,M.rubber,{scale:[0.36,0.2,0.36]}));
  const stick=new THREE.Group();joy.add(stick);
  stick.add(mesh(CYL,M.chrome,{pos:[0,0.45,0],scale:[0.06,0.9,0.06]}));
  stick.add(mesh(SG,new THREE.MeshPhysicalMaterial({color:0xd72638,roughness:0.15,clearcoat:1}),{pos:[0,0.98,0],scale:0.28}));
  const btnG=new THREE.Group();btnG.position.set(1.9,0.28,0.05);panel.add(btnG);
  btnG.add(mesh(new THREE.TorusGeometry(0.5,0.08,12,40),M.chrome,{rot:[Math.PI/2,0,0]}));
  const btnMat=new THREE.MeshStandardMaterial({color:mc.accent,emissive:mc.accent,emissiveIntensity:1.4,roughness:0.2});
  const dome=mesh(HEMI,btnMat,{scale:[0.44,0.24,0.44]});btnG.add(dome);
  const lcdCanvas=document.createElement('canvas');lcdCanvas.width=256;lcdCanvas.height=112;
  const lcdTex=new THREE.CanvasTexture(lcdCanvas);lcdTex.colorSpace=THREE.SRGBColorSpace;
  panel.add(mesh(new THREE.BoxGeometry(1.9,0.08,0.95),M.black,{pos:[0.15,0.29,-0.2]}));
  const lcd=new THREE.Mesh(new THREE.PlaneGeometry(1.75,0.78),new THREE.MeshBasicMaterial({map:lcdTex,color:new THREE.Color(1.6,1.6,1.6)}));lcd.rotation.x=-Math.PI/2;lcd.position.set(0.15,0.336,-0.2);panel.add(lcd);
  // coin + bill acceptor
  grp.add(mesh(new THREE.BoxGeometry(1.1,1.8,0.1),M.chrome,{pos:[3.0,-2.2,4.84]}));
  grp.add(mesh(new THREE.BoxGeometry(0.09,0.5,0.06),M.black,{pos:[3.0,-1.75,4.9]}));
  grp.add(mesh(CYL,new THREE.MeshStandardMaterial({color:0xd72638,roughness:0.3}),{pos:[3.0,-2.35,4.9],rot:[Math.PI/2,0,0],scale:[0.12,0.08,0.12]}));
  grp.add(mesh(new THREE.PlaneGeometry(0.95,0.6),new THREE.MeshBasicMaterial({map:coinTex(P.price)}),{pos:[3.0,-2.78,4.896],cast:false}));
  grp.add(mesh(new THREE.BoxGeometry(1.3,1.1,0.4),M.black,{pos:[3.0,-4.2,4.98]}));
  grp.add(mesh(new THREE.BoxGeometry(0.9,0.06,0.05),new THREE.MeshBasicMaterial({color:hdr('#5dff9a',2)}),{pos:[3.0,-3.9,5.2],cast:false}));
  return {group:grp,header,lightPanel,bulbs,bulbCount:bulbPos.length,signCanvas,signTex,stick,dome,lcdCanvas,lcdTex,flapPivot,mc};
}
function updateSign(cab){drawSign(cab.signCanvas.getContext('2d'),1024,300,cab.mc,S.P);cab.signTex.needsUpdate=true;}

/* =====================================================================
   CLAW RIG
   ===================================================================== */
function buildClaw(mc){
  const root=new THREE.Group(),s=mc.clawScale,two=mc.prongs===2;
  const shell=new THREE.MeshPhysicalMaterial({color:mc.accent,roughness:0.28,clearcoat:0.8,metalness:0.1});
  root.add(mesh(CYL,M.chrome,{pos:[0,0.44,0],scale:[0.18,0.22,0.18]}));
  root.add(mesh(new THREE.CylinderGeometry(0.4,0.43,0.56,32),shell,{pos:[0,0.1,0]}));
  for(const y of [0.37,-0.17])root.add(mesh(new THREE.TorusGeometry(0.41,0.03,8,32),M.chrome,{pos:[0,y,0],rot:[Math.PI/2,0,0]}));
  root.add(mesh(new THREE.CylinderGeometry(0.36,0.3,0.14,32),M.chrome,{pos:[0,-0.24,0]}));
  for(let i=0;i<6;i++){const a=i/6*Math.PI*2;root.add(mesh(SG,M.steel,{pos:[Math.cos(a)*0.3,0.39,Math.sin(a)*0.3],scale:0.035,cast:false}));}
  const pts=[[0,0,0],[0.22,-0.38,0],[0.3,-0.8,0],[0.2,-1.12,0],[0.02,-1.28,0]].map(p=>new THREE.Vector3(...p));
  const curve=new THREE.CatmullRomCurve3(pts);
  const tube=new THREE.TubeGeometry(curve,28,two?0.045:0.058,10);
  const arms=[];const n=mc.prongs;
  for(let i=0;i<n;i++){
    const phi=i/n*Math.PI*2+(two?0:Math.PI/2);
    const pivot=new THREE.Group();pivot.position.set(Math.cos(phi)*0.27,-0.3,Math.sin(phi)*0.27);pivot.rotation.y=-phi;root.add(pivot);
    pivot.add(mesh(CYL,M.chrome,{rot:[Math.PI/2,0,0],scale:[0.065,two?0.5:0.18,0.065]}));
    const arm=new THREE.Group();pivot.add(arm);
    const samples=[];
    const offs=two?[-0.2,0.2]:[0];
    for(const oz of offs){
      const t=mesh(tube,M.chrome,{pos:[0,0,oz]});arm.add(t);
      for(const [x,y] of [[0.22,-0.42],[0.3,-0.82],[0.2,-1.12],[0.03,-1.28]])samples.push({p:new THREE.Vector3(x,y,oz)});
    }
    if(two){
      for(const y of [-0.55,-0.95])arm.add(mesh(new THREE.BoxGeometry(0.05,0.05,0.42),M.chrome,{pos:[pts[0].x+(y<-0.7?0.29:0.26),y,0]}));
      const pad=mesh(new RoundedBoxGeometry(0.12,0.28,0.5,2,0.04),M.rubber,{pos:[0.08,-1.22,0],rot:[0,0,0.9]});arm.add(pad);
      samples.push({p:new THREE.Vector3(0.1,-1.24,0)});
    }else{
      arm.add(mesh(SG,M.rubber,{pos:[0.03,-1.28,0],scale:[0.09,0.06,0.09]}));
    }
    arms.push({pivot,arm,samples,tipIdx:two?3:samples.length-1});
  }
  root.scale.setScalar(s);
  return {root,arms};
}
function buildRig(mc){
  const grp=new THREE.Group();
  for(const sx of [-1,1])grp.add(mesh(new THREE.BoxGeometry(0.22,0.22,8.2),M.chrome,{pos:[sx*3.95,RAIL_Y+0.38,0]}));
  const beam=new THREE.Group();grp.add(beam);
  beam.add(mesh(new THREE.BoxGeometry(8.1,0.2,0.34),M.steel,{pos:[0,RAIL_Y+0.22,0]}));
  for(const sx of [-1,1])beam.add(mesh(new THREE.BoxGeometry(0.4,0.3,0.6),M.darkMetal,{pos:[sx*3.95,RAIL_Y+0.38,0]}));
  const carriage=new THREE.Group();grp.add(carriage);
  carriage.add(mesh(new RoundedBoxGeometry(0.95,0.42,0.95,2,0.06),M.darkMetal,{pos:[0,0,0]}));
  carriage.add(mesh(new THREE.BoxGeometry(0.97,0.08,0.97),new THREE.MeshBasicMaterial({color:hdr(mc.accent,1.6)}),{pos:[0,0.05,0],cast:false}));
  carriage.add(mesh(CYL,M.steel,{pos:[0.3,0.3,0],rot:[0,0,Math.PI/2],scale:[0.16,0.36,0.16]}));
  carriage.add(mesh(new THREE.TorusGeometry(0.16,0.04,8,20),M.chrome,{pos:[0,-0.26,0],rot:[0,Math.PI/2,0]}));
  const cable=mesh(new THREE.CylinderGeometry(0.028,0.028,1,8),M.steel,{cast:true});grp.add(cable);
  const claw=buildClaw(mc);grp.add(claw.root);
  return {group:grp,beam,carriage,cable,claw};
}

/* =====================================================================
   ROOM
   ===================================================================== */
let roomBuilt=false;
const ROOM={};
function buildRoom(){
  if(roomBuilt)return;roomBuilt=true;
  ROOM.floor=new THREE.MeshStandardMaterial({map:carpetTex(),roughness:0.95});
  scene.add(mesh(new THREE.PlaneGeometry(120,120),ROOM.floor,{pos:[0,-9,0],rot:[-Math.PI/2,0,0],cast:false}));
  ROOM.wall=new THREE.MeshStandardMaterial({color:0x100d1e,roughness:0.9});
  scene.add(mesh(new THREE.PlaneGeometry(120,40),ROOM.wall,{pos:[0,11,-13],cast:false}));
  ROOM.sign=new THREE.MeshBasicMaterial({map:roomSignTex(),transparent:true,color:new THREE.Color(1.8,1.8,1.8)});
  const sign=new THREE.Mesh(new THREE.PlaneGeometry(16,4),ROOM.sign);sign.position.set(0,19,-12.9);scene.add(sign);
  for(const [x,c] of [[-26,'#ff5fa2'],[26,'#3fd9e0']]){const tube=mesh(new THREE.BoxGeometry(0.18,22,0.18),new THREE.MeshBasicMaterial({color:hdr(c,2.2)}),{pos:[x,4,-12.8],cast:false});scene.add(tube);}
  ROOM.hemi=new THREE.HemisphereLight(0x8a90ff,0x1a1020,0.4);scene.add(ROOM.hemi);
  ROOM.lights=[];
  for(const [x,c] of [[-17,'#ff5fa2'],[0,'#ffd7a0'],[17,'#3fd9e0']]){const l=new THREE.PointLight(c,90,45,1.6);l.position.set(x,20,6);scene.add(l);ROOM.lights.push(l);}
  applyTheme3D();
}
/* 深色＝夜間遊樂場；米色＝白天的明亮店面（配色沿用股市大富翁的米色主題） */
function applyTheme3D(){
  const light=isLight();
  const bg=new THREE.Color(light?0xEDE6DA:0x07080f);
  scene.background=bg;scene.fog.color.copy(bg);scene.fog.density=light?0.007:0.02;
  if(ROOM.floor){
    ROOM.floor.map=light?carpetLightTex():carpetTex();ROOM.floor.needsUpdate=true;
    ROOM.wall.color.set(light?0xE4DACA:0x100d1e);
    ROOM.sign.color.setScalar(light?0.9:1.8);
    ROOM.hemi.color.set(light?0xFFF6E6:0x8a90ff);ROOM.hemi.groundColor.set(light?0xB9A98F:0x1a1020);ROOM.hemi.intensity=light?1.15:0.4;
    ROOM.lights.forEach(l=>l.intensity=light?150:90);
  }
  if(!TEST){bloom.strength=light?0.28:0.55;bloom.threshold=light?0.95:0.86;renderer.toneMappingExposure=light?1.12:1.05;}
}
let neighborRoot=null;
function buildNeighbors(){
  if(neighborRoot)scene.remove(neighborRoot);
  neighborRoot=new THREE.Group();scene.add(neighborRoot);
  const others=Object.keys(MACHINES).filter(k=>k!==S.machineId);
  others.forEach((k,i)=>{
    const mc=MACHINES[k],P=makeParams(k,'normal');
    const cab=buildCabinet(mc,P,false);const x=i===0?-17:17;cab.group.position.x=x;neighborRoot.add(cab.group);
    cab.group.traverse(o=>{if(o.isMesh)o.castShadow=false;});
    const claw=buildClaw(mc);claw.root.position.set(x+HOME.x,HUB_TOP,HOME.z);claw.arms.forEach(a=>a.arm.rotation.z=REST_A);neighborRoot.add(claw.root);
    const cab2=mesh(new THREE.CylinderGeometry(0.028,0.028,RAIL_Y-HUB_TOP,6),M.steel,{pos:[x+HOME.x,(RAIL_Y+HUB_TOP)/2+0.3,HOME.z]});neighborRoot.add(cab2);
    const lt=new THREE.PointLight('#fff1dc',30,12,2);lt.position.set(x,9.5,1);neighborRoot.add(lt);
    const inv=INVENTORY[k].flatMap(([kind,n])=>Array(Math.min(n,4)).fill(kind));shuffle(inv);
    inv.slice(0,10).forEach((kind,j)=>{const b=buildPrizeModel(kind);const gx=-2.6+(j%4)*1.7+rand(-0.2,0.2),gz=-2.8+Math.floor(j/4)*1.7;b.group.position.set(x+gx,0.62,gz);b.group.rotation.y=rand(0,6.28);b.group.traverse(o=>{if(o.isMesh)o.castShadow=false;});neighborRoot.add(b.group);});
    cab.static=true;neighborCabs.push(cab);
  });
}
let neighborCabs=[];

/* =====================================================================
   PHYSICS
   ===================================================================== */
const world=new CANNON.World({gravity:new CANNON.Vec3(0,-G,0)});
world.broadphase=new CANNON.SAPBroadphase(world);
world.allowSleep=true;
world.solver.iterations=14;
const matStatic=new CANNON.Material('static'),matPrize=new CANNON.Material('prize'),matClaw=new CANNON.Material('claw'),matRod=new CANNON.Material('rod');
world.addContactMaterial(new CANNON.ContactMaterial(matStatic,matPrize,{friction:0.45,restitution:0.04}));
world.addContactMaterial(new CANNON.ContactMaterial(matPrize,matPrize,{friction:0.5,restitution:0.03}));
world.addContactMaterial(new CANNON.ContactMaterial(matClaw,matPrize,{friction:0.7,restitution:0,contactEquationStiffness:5e6,contactEquationRelaxation:4}));
world.addContactMaterial(new CANNON.ContactMaterial(matRod,matPrize,{friction:0.16,restitution:0.02}));
let staticBodies=[],guardBodies=[],rodBodies=[],clawBodies=[],hubBody=null,prongBodies=[];
let prizes=[];
let machineRoot=null,cab=null,rig=null,prizeRoot=null,guardGroup=null,rodGroup=null,trayGroup=null,spot=null;

function addStatic(half,pos,mat=matStatic,quat=null,shape=null){
  const b=new CANNON.Body({mass:0,type:CANNON.Body.STATIC,material:mat,collisionFilterGroup:G_STATIC,collisionFilterMask:G_PRIZE|G_HELD});
  b.addShape(shape||new CANNON.Box(new CANNON.Vec3(...half)));b.position.set(...pos);if(quat)b.quaternion.set(quat.x,quat.y,quat.z,quat.w);
  world.addBody(b);return b;
}
function buildStatics(){
  staticBodies.forEach(b=>world.removeBody(b));staticBodies=[];
  const add=(h,p)=>staticBodies.push(addStatic(h,p));
  add([4,0.5,2.5],[0,-0.5,-1.5]);
  add([2.5,0.5,1.5],[1.5,-0.5,2.5]);
  add([0.5,6.5,4.6],[-4.5,5,0]);add([0.5,6.5,4.6],[4.5,5,0]);
  add([4.6,6.5,0.5],[0,5,-4.5]);add([4.6,6.5,0.5],[0,5,4.5]);
  add([4.6,0.5,4.6],[0,11.6,0]);
}
function setGuard(h){
  guardBodies.forEach(b=>world.removeBody(b));guardBodies=[];
  guardGroup.clear();
  if(h<0.05)return;
  guardBodies.push(addStatic([0.04,h/2,1.5],[XE,h/2,HCZ]));
  guardBodies.push(addStatic([1.5,h/2,0.04],[HCX,h/2,ZE]));
  const a=mesh(new THREE.BoxGeometry(0.08,h,3.0),M.acrylic,{pos:[XE,h/2,HCZ],cast:false});
  const b=mesh(new THREE.BoxGeometry(3.0,h,0.08),M.acrylic,{pos:[HCX,h/2,ZE],cast:false});
  guardGroup.add(a,b);
  guardGroup.add(mesh(new THREE.BoxGeometry(0.1,0.05,3.02),M.chrome,{pos:[XE,h,HCZ]}));
  guardGroup.add(mesh(new THREE.BoxGeometry(3.02,0.05,0.1),M.chrome,{pos:[HCX,h,ZE]}));
  prizes.forEach(p=>!p.won&&p.body.wakeUp());
}
function setRods(cfg){
  rodBodies.forEach(b=>world.removeBody(b));rodBodies=[];rodGroup.clear();
  HOME.z=cfg?3.28:HCZ;
  if(!cfg)return;
  const q=new CANNON.Quaternion();q.setFromEuler(Math.PI/2,0,0);
  for(const sx of [-1,1]){
    const x=HCX+sx*cfg.gap/2;
    rodBodies.push(addStatic(null,[x,cfg.y,1.8],matRod,q,new CANNON.Cylinder(0.11,0.11,1.6,12)));
    rodGroup.add(mesh(new THREE.CylinderGeometry(0.11,0.11,1.6,20),M.chrome,{pos:[x,cfg.y,1.8],rot:[Math.PI/2,0,0]}));
    rodGroup.add(mesh(SG,M.chrome,{pos:[x,cfg.y,2.6],scale:0.13}));
    for(const z of [1.04])rodGroup.add(mesh(new THREE.BoxGeometry(0.26,cfg.y+0.12,0.12),M.darkMetal,{pos:[x,(cfg.y+0.12)/2-0.06,z]}));
  }
}
function buildClawBodies(){
  clawBodies.forEach(b=>world.removeBody(b));clawBodies=[];
  const s=S.mc.clawScale;
  const mk=r=>{const b=new CANNON.Body({mass:0,type:CANNON.Body.KINEMATIC,material:matClaw,collisionFilterGroup:G_CLAW,collisionFilterMask:G_PRIZE});b.addShape(new CANNON.Sphere(r));b.isClaw=true;b.allowSleep=false;world.addBody(b);clawBodies.push(b);return b;};
  hubBody=mk(0.42*s);
  prongBodies=rig.claw.arms.map(a=>a.samples.map(()=>mk(0.11*s)));
  S.ang=rig.claw.arms.map(()=>REST_A);S.stop=S.ang.map(()=>false);
  positionRig();syncClawPhysics(H_STEP,true);
}
const _v=new THREE.Vector3(),_v2=new THREE.Vector3();
function setK(b,x,y,z,h,tp){if(tp){b.position.set(x,y,z);b.velocity.set(0,0,0);}else b.velocity.set((x-b.position.x)/h,(y-b.position.y)/h,(z-b.position.z)/h);}
function syncClawPhysics(h,tp=false){
  const hp=rig.claw.root.position;setK(hubBody,hp.x,hp.y,hp.z,h,tp);
  rig.claw.arms.forEach((a,i)=>a.samples.forEach((s,j)=>{_v.copy(s.p).applyMatrix4(a.arm.matrixWorld);setK(prongBodies[i][j],_v.x,_v.y,_v.z,h,tp);}));
}
function tipWorld(a,out){return out.copy(a.samples[a.tipIdx].p).applyMatrix4(a.arm.matrixWorld);}
function zeroClawVel(){clawBodies.forEach(b=>b.velocity.set(0,0,0));}

/* ---------- prizes ---------- */
let prizeId=0;
const DAMP={plush:[0.18,0.88],capsule:[0.12,0.7],bag:[0.12,0.45]};
function createPrize(kind,pos,quat){
  const def=DEF[kind],built=buildPrizeModel(kind);
  const damp=DAMP[def.group]||[0.08,0.25];
  const body=new CANNON.Body({mass:def.mass,material:matPrize,collisionFilterGroup:G_PRIZE,collisionFilterMask:G_STATIC|G_PRIZE|G_HELD|G_CLAW,linearDamping:damp[0],angularDamping:damp[1],allowSleep:true,sleepSpeedLimit:0.25,sleepTimeLimit:0.5});
  body.baseDamp=damp;
  for(const [sh,off] of built.shapes)body.addShape(sh,new CANNON.Vec3(...off));
  body.position.set(...pos);if(quat)body.quaternion.set(quat.x,quat.y,quat.z,quat.w);
  world.addBody(body);prizeRoot.add(built.group);
  const p={id:++prizeId,kind,def,group:built.group,body,tagLocal:built.tag||null,label:built.label||def.name,won:false,preset:false,slipped:false};
  const shared=new Set(Object.values(M));p.mats=[];
  built.group.traverse(o=>{if(o.isMesh)(Array.isArray(o.material)?o.material:[o.material]).forEach(m=>{if(!shared.has(m)&&m.emissive&&!p.mats.includes(m))p.mats.push(m);});});
  body.prize=p;prizes.push(p);syncPrize(p);return p;
}
function syncPrize(p){p.group.position.copy(p.body.position);p.group.quaternion.copy(p.body.quaternion);}
function removeAllPrizes(){
  if(S.constraint){world.removeConstraint(S.constraint);S.constraint=null;S.held=null;}
  prizes.forEach(p=>{if(!p.won)world.removeBody(p.body);p.group.parent&&p.group.parent.remove(p.group);});prizes=[];
}
function spawnSlots(n){
  const slots=[];
  for(let layer=0;slots.length<n;layer++){
    const row=[];for(let x=-3.25;x<=3.3;x+=1.3)for(let z=-3.25;z<=3.3;z+=1.3){if(x<-0.4&&z>0.4)continue;row.push([x+rand(-0.12,0.12),1.1+layer*1.5,z+rand(-0.12,0.12)]);}
    slots.push(...shuffle(row));
  }
  return slots.slice(0,n);
}
function settle(sec){zeroClawVel();const h=1/90,it=world.solver.iterations;world.solver.iterations=9;const n=Math.round(sec/h);for(let i=0;i<n;i++)world.step(h);world.solver.iterations=it;zeroClawVel();}
function resetPrizes(){
  removeAllPrizes();
  const list=shuffle(INVENTORY[S.machineId].flatMap(([k,n])=>Array(n).fill(k)));
  const slots=spawnSlots(list.length);
  list.forEach((k,i)=>{const q=new THREE.Quaternion().setFromEuler(new THREE.Euler(rand(-0.4,0.4),rand(0,6.28),rand(-0.4,0.4)));if(k==='bag'||k==='figure'||k==='ticket'||k==='candy')q.multiply(new THREE.Quaternion().setFromEuler(new THREE.Euler(Math.PI/2*(Math.random()<0.6?1:0),0,0)));createPrize(k,slots[i],q);});
  settle(1.6);
  prizes.forEach(p=>{if(p.body.position.y<-0.5||inHoleXZ(p.body.position,0.2)){p.body.position.set(rand(-2,3),3,rand(-3,-1));p.body.velocity.set(0,0,0);}});
  settle(0.5);
  prizes.forEach(syncPrize);
  clearTray();
}
function inHoleXZ(p,m=0){return p.x<XE+m&&p.z>ZE-m&&p.x>HOLE.x0-1&&p.z<HOLE.z1+1;}

/* =====================================================================
   MACHINE BUILD
   ===================================================================== */
function buildMachine(id,opt={}){
  S.machineId=id;S.mc=MACHINES[id];
  if(machineRoot)scene.remove(machineRoot);
  removeAllPrizes();
  machineRoot=new THREE.Group();scene.add(machineRoot);
  cab=buildCabinet(S.mc,S.P,true);machineRoot.add(cab.group);
  rig=buildRig(S.mc);machineRoot.add(rig.group);
  prizeRoot=new THREE.Group();guardGroup=new THREE.Group();rodGroup=new THREE.Group();trayGroup=new THREE.Group();
  machineRoot.add(prizeRoot,guardGroup,rodGroup,trayGroup);
  spot=new THREE.SpotLight(0xfff1dc,300,0,0.95,0.6,2);spot.position.set(0,10.85,0.6);spot.target.position.set(0,0,0.3);
  spot.castShadow=true;{const n=quality==='high'?2048:1024;spot.shadow.mapSize.set(n,n);}spot.shadow.bias=-0.0004;spot.shadow.normalBias=0.03;spot.shadow.camera.near=1;spot.shadow.camera.far=16;
  machineRoot.add(spot,spot.target);
  const fill=new THREE.PointLight(new THREE.Color(S.mc.accent).lerp(new THREE.Color('#ffffff'),0.6),26,14,1.8);fill.position.set(0,5,3.6);machineRoot.add(fill);
  S.car={x:HOME.x,z:HOME.z,vx:0,vz:0};S.swing={x:0,z:0,vx:0,vz:0};S.hubY=HUB_TOP;
  S.stats={spent:0,plays:0,wins:0,prizeCost:0,sinceWin:0,points:0,log:[]};S.lastReport=null;S.presetPrizes=[];
  buildStatics();setRods(null);setGuard(D().guard);
  buildClawBodies();
  if(opt.neighbors!==false){neighborCabs=[];buildNeighbors();}
  resetPrizes();
  S.portId=S.mc.ports[0][0];
  applyGunPort(S.portId,{silent:true});
  S.built=true;S.phase='idle';
  renderPorts();updateHUD();
}

/* =====================================================================
   GUN PORTS (一鍵擺好槍口)
   ===================================================================== */
const qE=(x,y,z)=>new THREE.Quaternion().setFromEuler(new THREE.Euler(x,y,z));
const qAx=(ax,ay,az,a)=>new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(ax,ay,az).normalize(),a);
const Q_FLAT_X=()=>qAx(0,1,0,Math.PI/2).multiply(qAx(1,0,0,-Math.PI/2));
const GUNPORTS={
  lean(d,ov){const tilt=(0.16+ov*1.05)*clamp(d.guard/0.5,0.35,1);const q=qAx(0,0,1,tilt).multiply(qAx(0,1,0,Math.PI/2));const b=Math.max(0.32,d.guard*Math.tan(tilt)+0.28);const cx=XE+b-(BAG_H/2)*Math.sin(tilt),cy=(BAG_H/2)*Math.cos(tilt)+0.08;
    return {items:[{want:['bag'],pos:[cx,cy,1.75],q},{want:['bag'],pos:[cx,cy,3.25],q},{want:['can'],pos:[XE+1.45,0.84,2.5],q:qE(0,0,0)}]};},
  stack(d,ov){const top=Math.max(1.6,d.guard+0.05);const cx=XE+BAG_H*(0.5-ov);
    return {items:[{want:['can'],pos:[XE+0.55,0.82,1.95],q:qE(0,0,0)},{want:['can'],pos:[XE+0.55,0.82,3.1],q:qE(0,0,0)},{want:['bag'],pos:[cx,top+0.3,2.52],q:Q_FLAT_X()}]};},
  hang(d,ov){const a=leanFlat(BAG_H,0.36,d.guard,ov),q=qAx(0,0,1,-a.ang).multiply(Q_FLAT_X());
    return {items:[{want:['bag'],pos:[a.x,a.y,3.2],q},{want:['bag'],pos:[a.x,a.y+0.05,1.8],q}]};},
  bridge(d,ov){const ry=Math.max(d.guard,0.3)+0.2;const yaw=0.04+ov*0.5;
    return {rods:{gap:d.rodGap,y:ry},items:[{want:['figure'],pos:[HCX+(ov-0.3)*0.35,ry+0.11+0.67,1.7],q:qAx(0,1,0,yaw)}]};},
  hangPlush(d,ov){const t=(0.22+ov*0.95)*clamp(d.guard/0.8,0.3,1),b=Math.max(0.68,d.guard*Math.tan(t)+0.68),off=b-0.75*Math.sin(t),y=0.85*Math.cos(t)+0.1;
    return {items:[{want:['bear','goose'],pos:[XE+off,y,2.6],q:qAx(0,0,1,t)},{want:['bear','goose'],pos:[HCX,y,ZE-off],q:qAx(1,0,0,t)}]};},
  corner(d,ov){const t=0.06+ov*0.62;const q=qAx(0,0,1,t).multiply(qAx(0,0,1,Math.PI/2));const b=Math.max(0.12,d.guard*Math.tan(t)+0.1);
    return {items:[{want:['figure'],pos:[XE+b+0.65*Math.cos(t)-1.1*Math.sin(t),1.1*Math.cos(t)+0.65*Math.sin(t)+0.06,2.5],q}]};},
  capsuleHill(d,ov){const items=[],lay=qAx(0,0,1,Math.PI/2),Z=[1.65,2.5,3.35];
    items.push({want:['cap10'],pos:[XE+0.6,0.42,Z[0]],q:lay},{want:['cap100'],pos:[XE+0.58-ov*0.9,Math.max(0.42,d.guard-0.05),Z[1]],q:lay},{want:['cap10'],pos:[XE+0.6,0.42,Z[2]],q:lay});
    for(const z of Z)items.push({want:['cap10'],pos:[XE+1.72,0.42,z],q:lay});
    for(const z of [2.07,2.93])items.push({want:['cap30'],pos:[XE+1.15,1.2,z],q:lay});
    return {items};},
  hangTicket(d,ov){const a=leanFlat(2.0,0.4,d.guard,ov);return {items:[{want:['ticket'],pos:[a.x,a.y,2.3],q:qAx(0,0,1,-a.ang)},{want:['cap30'],pos:[XE+0.5,0.56,3.5],q:qE(0,0,0)}]};},
};
/* a flat prize resting with one end on the floor and its middle on the guard's top edge */
function leanFlat(L,t,guard,ov){
  const Lf=L*(1-ov);let ang=guard<Lf*0.92?Math.asin(guard/Lf)+0.03:1.15;if(guard<0.05)ang=0;
  const xf=XE+Lf*Math.cos(ang);
  return {x:xf-(L/2)*Math.cos(ang),y:(L/2)*Math.sin(ang)+t/2+0.06,ang};
}
function choosePrizes(items){
  const used=new Set(),out=[];
  for(const it of items){
    const c=prizes.filter(p=>!p.won&&!used.has(p)&&p!==S.held&&(it.want.includes(p.kind)||it.want.includes(p.def.group)));
    if(!c.length)return null;
    c.sort((a,b)=>Math.hypot(a.body.position.x-HOME.x,a.body.position.z-HOME.z)-Math.hypot(b.body.position.x-HOME.x,b.body.position.z-HOME.z));
    used.add(c[0]);out.push(c[0]);
  }
  return out;
}
function clearZone(chosen){
  const set=new Set(chosen);let k=0;
  for(const p of prizes){
    if(p.won||set.has(p))continue;const b=p.body.position;
    if((b.x<1.3&&b.z>-0.4)||inHoleXZ(b,0.4)||b.y<-0.2){
      b.set(rand(-3.1,3.1),2.2+Math.floor(k/6)*1.3,rand(-3.2,-1.2));p.body.velocity.set(0,0,0);p.body.angularVelocity.set(0,0,0);p.body.wakeUp();k++;
    }
  }
}
function applyGunPort(id,opt={}){
  if(!['idle','menu'].includes(S.phase)&&!opt.silent){toast('等這一爪結束再擺台');return false;}
  const gp=GUNPORTS[id];if(!gp)return false;
  const d=D();let ov=d.ov,ok=false,chosen=null,layout=null;
  prizes.forEach(p=>p.preset=false);
  for(let attempt=0;attempt<5;attempt++){
    layout=gp(d,ov);
    setRods(layout.rods||null);
    chosen=choosePrizes(layout.items);
    if(!chosen){if(!opt.silent)toast('機台裡這類獎品不夠，先到「台主」補貨');setRods(null);return false;}
    clearZone(chosen);
    chosen.forEach((p,i)=>{const it=layout.items[i];p.body.position.set(...it.pos);p.body.quaternion.set(it.q.x,it.q.y,it.q.z,it.q.w);p.body.velocity.set(0,0,0);p.body.angularVelocity.set(0,0,0);p.body.wakeUp();});
    settle(0.9);
    const fell=chosen.some(p=>p.body.position.y<-0.25||(inHoleXZ(p.body.position)&&p.body.position.y<Math.max(d.guard,0.3)));
    if(!fell){ok=true;break;}
    ov=Math.max(0,ov-0.08);
  }
  prizes.forEach(p=>{if(!p.won&&p.body.position.y<-0.25){p.body.position.set(rand(-2,3),3,rand(-3,-1.2));p.body.velocity.set(0,0,0);p.body.wakeUp();}});
  if(!ok)settle(0.6);
  prizes.forEach(syncPrize);
  chosen.forEach(p=>p.preset=true);
  S.presetPrizes=chosen;S.portId=id;S.portOv=ov;S.highlightT=2.2;
  if(!opt.silent){
    const name=S.mc.ports.find(p=>p[0]===id)[1];
    toast(`已擺好槍口：${name}`+(id==='bridge'?`（桿距 ${S.P.rodGapCm.toFixed(1)} cm）`:`（懸空 ${Math.round(ov*100)}%）`)+(ov<d.ov-0.01?'，原設定太懸會直接掉，已自動收回一點':''));
    setView('gun',true);AU.place();
  }
  renderPorts();
  return true;
}

/* =====================================================================
   GAME LOGIC
   ===================================================================== */
function moveCar(tvx,tvz,h){
  const c=S.car,k=Math.min(1,h*9);
  const nvx=c.vx+(tvx-c.vx)*k,nvz=c.vz+(tvz-c.vz)*k;
  S.carAcc.x=(nvx-c.vx)/h;S.carAcc.z=(nvz-c.vz)/h;
  c.vx=nvx;c.vz=nvz;c.x+=c.vx*h;c.z+=c.vz*h;
  if(c.x<-LIM||c.x>LIM){c.x=clamp(c.x,-LIM,LIM);c.vx=0;}
  if(c.z<-LIM||c.z>LIM){c.z=clamp(c.z,-LIM,LIM);c.vz=0;}
}
function updateSwing(h){
  const L=Math.max(0.8,RAIL_Y-0.3-S.hubY),w2=G/L*0.22;
  const c=S.phase==='grab'?9:(S.phase==='drop'?1.0:1.5);
  const sw=S.swing;
  for(const ax of ['x','z']){const v='v'+ax;const a=-w2*sw[ax]-c*sw[v]-S.carAcc[ax]*0.75;sw[v]+=a*h;sw[ax]+=sw[v]*h;if(Math.abs(sw[ax])>0.7){sw[ax]=Math.sign(sw[ax])*0.7;sw[v]*=-0.3;}}
}
function positionRig(){
  const c=S.car,sw=S.swing,s=S.mc.clawScale;
  rig.beam.position.z=c.z;rig.carriage.position.set(c.x,RAIL_Y,c.z);
  let jx=0,jz=0;if(S.jerkT>0){jx=Math.sin(S.jerkT*90)*0.06*S.P.jerk/100;jz=Math.cos(S.jerkT*77)*0.06*S.P.jerk/100;}
  const hx=clamp(c.x+sw.x+jx,-3.62,3.62),hz=clamp(c.z+sw.z+jz,-3.62,3.62);
  rig.claw.root.position.set(hx,S.hubY,hz);
  const top=_v.set(c.x,RAIL_Y-0.22,c.z),hubTop=_v2.set(hx,S.hubY+0.5*s,hz);
  const dir=top.sub(hubTop);const len=dir.length();dir.normalize();
  rig.cable.position.copy(hubTop).addScaledVector(dir,len/2);rig.cable.scale.set(1,len,1);rig.cable.quaternion.setFromUnitVectors(UP,dir);
  rig.claw.root.quaternion.copy(rig.cable.quaternion);
  rig.claw.arms.forEach((a,i)=>a.arm.rotation.z=S.ang[i]);
  rig.claw.root.updateMatrixWorld(true);
}
function insertCoin(){
  if(S.phase!=='idle')return;
  AU.init();
  const st=S.stats;st.spent+=S.P.price;st.plays++;st.sinceWin+=S.P.price;
  S.strong=false;S.strongReason='';
  if(S.P.guarantee>0&&st.sinceWin>=S.P.guarantee){S.strong=true;S.strongReason='保夾';}
  else if(Math.random()<S.P.lucky/100){S.strong=true;S.strongReason='隨機強爪';}
  S.phase='move';S.timer=S.P.time;S.phaseT=0;
  S.report={n:st.plays,target:null,d:null,hooked:false,strong:S.strongReason,slip:null,released:false,mPick:null,mHold:null};
  S.playWins=[];S.releasedPrize=null;
  S.presetStart=S.presetPrizes.filter(p=>!p.won).map(p=>({p,d:distToHole(p.body.position)}));
  AU.coin();
  if(S.strong)toast(S.strongReason==='保夾'?`已達保夾 NT$${S.P.guarantee}，這一爪是強爪`:'隨機強爪！這一爪抓力全開');
  updateHUD();
}
function distToHole(b){const dx=Math.max(0,b.x-XE),dz=Math.max(0,ZE-b.z);return Math.hypot(dx,dz);}
function startDrop(){
  if(S.phase!=='move')return;
  S.phase='drop';S.phaseT=0;S.touchT=0;S.prongT=0;AU.drop();
  const hp=rig.claw.root.position;const res=new CANNON.RaycastResult();
  world.raycastClosest(new CANNON.Vec3(hp.x,HUB_TOP-0.6,hp.z),new CANNON.Vec3(hp.x,-3,hp.z),{collisionFilterMask:G_STATIC,skipBackfaces:true},res);
  const base=res.hasHit?res.hitPointWorld.y:0;
  S.dropMin=Math.max(base,0)+TIP*S.mc.clawScale*0.98;
  cab.pressT=0.25;
  updateHUD();
}
function findCandidate(){
  const hub=rig.claw.root.position,s=S.mc.clawScale;let best=null,bs=0;
  for(const p of prizes){
    if(p.won)continue;const b=p.body.position;const d=Math.hypot(b.x-hub.x,b.z-hub.z);
    const R=p.def.gripR*1.3+0.2;if(d>R)continue;
    if(b.y>hub.y+0.3)continue;
    const top=b.y+p.body.boundingRadius*0.8;const tipY=hub.y-TIP*s*1.05;
    if(top<tipY-0.15)continue;
    const reach=GRIP.reach(d,p.def.gripR*1.3);const vf=clamp((b.y-tipY)/0.7+0.6,0.35,1);
    const sc=reach*vf;if(sc>bs){bs=sc;best={p,d};}
  }
  return best;
}
function startGrab(){
  S.phase='grab';S.phaseT=0;S.stop=S.ang.map(()=>false);S.candidate=findCandidate();AU.grab();
  if(S.candidate){const b=S.candidate.p.body;b.collisionFilterGroup=G_HELD;b.collisionFilterMask=G_STATIC|G_PRIZE;}
}
function unghost(p){if(p&&p!==S.held&&!(p.ghostT>0)){p.body.collisionFilterGroup=G_PRIZE;p.body.collisionFilterMask=G_STATIC|G_PRIZE|G_HELD|G_CLAW;}}
function decideGrip(){
  const c=S.candidate;const r=S.report;
  if(!c){S.grip=null;return;}
  unghost(c.p);
  const p=c.p,def=p.def,hub=rig.claw.root.position,s=S.mc.clawScale;
  const d=Math.hypot(p.body.position.x-hub.x,p.body.position.z-hub.z);
  const reach=GRIP.reach(d,def.gripR),tipY=hub.y-TIP*s,vf=clamp((p.body.position.y-tipY)/0.7+0.6,0.35,1);
  let hooked=false;
  if(def.tag&&p.tagLocal){
    p.group.position.copy(p.body.position);p.group.quaternion.copy(p.body.quaternion);p.group.updateMatrixWorld(true);
    const tw=p.group.localToWorld(p.tagLocal.clone());const off=Math.hypot(tw.x-hub.x,tw.z-hub.z);
    if(off>0.2*s)for(const a of rig.claw.arms)for(const sm of a.samples){_v.copy(sm.p).applyMatrix4(a.arm.matrixWorld);if(_v.distanceTo(tw)<0.3*s){hooked=Math.random()<0.85;break;}}
  }
  const shape=SHAPE[S.mc.prongs][def.group],strong=S.strong,mul=(hooked?1.7:1)*(strong?1.5:1);
  const pick=(strong?1:S.P.pickup/100)*shape*reach*vf*mul,hold=(strong?1:S.P.hold/100)*shape*reach*vf*mul;
  S.grip={p,mPick:pick-def.weight,mHold:hold-def.weight,hooked,forceSlipAt:null};
  Object.assign(r,{target:p,d,reach,vf,hooked,mPick:pick-def.weight,mHold:hold-def.weight});
  if(reach*vf<0.12){S.grip=null;r.weak=true;return;}
  attach(p);
  if(S.grip.mPick<-0.12)S.grip.forceSlipAt=S.hubY+rand(0.15,0.8);
}
function attach(p){
  const s=S.mc.clawScale,hp=hubBody.position;
  const pw=new CANNON.Vec3(hp.x,hp.y-0.5*s,hp.z);const pb=p.body.pointToLocalFrame(pw);
  const c=new CANNON.PointToPointConstraint(hubBody,new CANNON.Vec3(0,-0.5*s,0),p.body,pb);
  world.addConstraint(c);
  p.body.collisionFilterGroup=G_HELD;p.body.collisionFilterMask=G_STATIC|G_PRIZE;
  p.body.angularDamping=0.85;p.body.linearDamping=0.25;p.body.allowSleep=false;p.body.wakeUp();
  S.held=p;S.constraint=c;p.slipped=false;
}
function detach(){
  if(!S.held)return null;
  world.removeConstraint(S.constraint);const p=S.held;
  p.ghostT=0.7;
  p.body.linearDamping=p.body.baseDamp[0];p.body.angularDamping=p.body.baseDamp[1];p.body.allowSleep=true;
  S.held=null;S.constraint=null;return p;
}
function slip(stage){
  const p=detach();if(!p)return;
  p.slipped=true;p.body.velocity.x+=hubBody.velocity.x+rand(-0.4,0.4);p.body.velocity.z+=hubBody.velocity.z+rand(-0.4,0.4);
  p.body.angularVelocity.set(rand(-2,2),rand(-2,2),rand(-2,2));
  S.report.slip=stage;AU.slip();
}
function slipCheck(m,h,stage){
  if(!S.held||!S.grip)return;
  if(S.grip.forceSlipAt!=null&&S.hubY>=S.grip.forceSlipAt){slip(stage);return;}
  const lam=GRIP.hazard(m)*(S.grip.hooked?0.5:1);
  if(Math.random()<1-Math.exp(-lam*h))slip(stage);
}
function topJerk(){
  const j=S.P.jerk/100;if(j<=0)return;
  S.swing.vx+=rand(-1,1)*j*2.4;S.swing.vz+=rand(-1,1)*j*2.4;S.jerkT=0.35;
  if(S.held&&!S.strong&&S.grip){const pr=j*clamp(1-S.grip.mHold*4,0,1)*0.9;if(Math.random()<pr)slip('top');}
}
function updateGame(h){
  if(S.jerkT>0)S.jerkT=Math.max(0,S.jerkT-h);
  const n=S.ang.length;
  switch(S.phase){
    case 'move':{
      S.timer-=h;let ix=S.input.x,iz=S.input.z;const m=Math.hypot(ix,iz);if(m>1){ix/=m;iz/=m;}
      moveCar(ix*MOVE_SPEED,iz*MOVE_SPEED,h);
      for(let i=0;i<n;i++)S.ang[i]=approach(S.ang[i],REST_A,h*1.2);
      if(S.timer<=0){S.timer=0;startDrop();}
      break;}
    case 'drop':{
      moveCar(0,0,h);
      for(let i=0;i<n;i++)S.ang[i]=approach(S.ang[i],OPEN_A,h*2.2);
      S.hubY-=DROP_SPEED*h;
      if(S.hubY<=S.dropMin){S.hubY=S.dropMin;startGrab();}
      break;}
    case 'grab':{
      S.phaseT+=h;moveCar(0,0,h);
      if(S.phaseT>0.15){
        const c=S.candidate;
        for(let i=0;i<n;i++){if(S.stop[i])continue;S.ang[i]=approach(S.ang[i],CLOSED_A,h*1.3);
          if(c){tipWorld(rig.claw.arms[i],_v);if(Math.hypot(_v.x-c.p.body.position.x,_v.z-c.p.body.position.z)<c.p.def.gripR*0.72&&_v.y<c.p.body.position.y+0.4)S.stop[i]=true;}}
      }
      if(S.phaseT>1.0||(S.phaseT>0.55&&S.stop.every(Boolean))){decideGrip();S.phase='lift';S.phaseT=0;}
      break;}
    case 'lift':{
      S.phaseT+=h;moveCar(0,0,h);
      const sp=LIFT_SPEED*Math.min(1,0.25+S.phaseT*2);S.hubY=Math.min(HUB_TOP,S.hubY+sp*h);
      if(S.held)slipCheck(S.grip.mPick,h,'lift');
      if(S.hubY>=HUB_TOP){S.phase='top';S.phaseT=0;topJerk();}
      break;}
    case 'top':{S.phaseT+=h;moveCar(0,0,h);if(S.held)slipCheck(S.grip.mHold,h,'top');if(S.phaseT>0.4){S.phase='return';S.phaseT=0;}break;}
    case 'return':{
      S.phaseT+=h;const dx=HOME.x-S.car.x,dz=HOME.z-S.car.z,d=Math.hypot(dx,dz);
      const sp=Math.min(RET_SPEED,d*2.6);moveCar(d>1e-4?dx/d*sp:0,d>1e-4?dz/d*sp:0,h);
      if(S.held)slipCheck(S.grip.mHold,h,'carry');
      if((d<0.05&&Math.hypot(S.car.vx,S.car.vz)<0.2)||S.phaseT>8){S.phase='release';S.phaseT=0;}
      break;}
    case 'release':{
      S.phaseT+=h;moveCar(0,0,h);
      for(let i=0;i<n;i++)S.ang[i]=approach(S.ang[i],OPEN_A,h*2.5);
      if(S.held&&S.phaseT>0.12){S.releasedPrize=detach();S.report.released=true;}
      if(S.phaseT>1.0){S.phase='settle';S.phaseT=0;}
      break;}
    case 'settle':{
      S.phaseT+=h;moveCar(0,0,h);for(let i=0;i<n;i++)S.ang[i]=approach(S.ang[i],REST_A,h*1.2);
      if(S.phaseT>1.3)endPlay();
      break;}
    default:{moveCar(0,0,h);for(let i=0;i<n;i++)S.ang[i]=approach(S.ang[i],REST_A,h*1.2);}
  }
}
function postStep(h){
  if(S.phase==='drop'){
    let hubT=false,prongT=false;
    for(const c of world.contacts){const a=c.bi,b=c.bj;const o=a.isClaw?b:(b.isClaw?a:null);if(!o||o.type!==CANNON.Body.DYNAMIC)continue;if(a===hubBody||b===hubBody)hubT=true;else prongT=true;}
    if(hubT){S.touchT+=h;if(S.touchT>0.04)startGrab();}else if(prongT){
    S.prongT=(S.prongT||0)+h;if(S.prongT>0.32)startGrab();}
  }
  for(const p of prizes){
    if(p.won)continue;const b=p.body.position;
    if(p.ghostT>0){p.ghostT-=h;if(p.ghostT<=0&&p!==S.held){p.body.collisionFilterGroup=G_PRIZE;p.body.collisionFilterMask=G_STATIC|G_PRIZE|G_HELD|G_CLAW;}}
    if(b.y<-1.2){if(inHoleXZ(b,0.1))win(p);else respawn(p);}
    else if(Math.abs(b.x)>4.6||Math.abs(b.z)>4.6||b.y>12)respawn(p);
  }
}
function respawn(p){if(S.held===p)detach();p.body.position.set(rand(-2,3),3.5,rand(-3,-1));p.body.velocity.set(0,0,0);p.body.angularVelocity.set(0,0,0);p.body.wakeUp();}
function win(p){
  if(S.phase==='menu'){respawn(p);return;}
  if(S.held===p)detach();
  p.won=true;world.removeBody(p.body);
  const route=p===S.releasedPrize?'夾回洞口':(p.slipped?'滑落時掉進洞':'推進洞口');
  if(['move','drop','grab','lift','top','return','release','settle'].includes(S.phase))S.playWins.push({p,route});
  const st=S.stats;st.wins++;st.sinceWin=0;
  if(p.def.points){st.points+=p.def.points;st.prizeCost+=p.def.points*POINT_COST;}else st.prizeCost+=p.def.cost;
  st.log.unshift({n:st.plays,name:p.label,route,pts:p.def.points||0});st.log=st.log.slice(0,12);
  showBanner(p.def.points?`${p.label}　+${p.def.points} 點`:p.label,route);
  S.celebrateT=3.2;S.flapT=1;AU.win();
  moveToTray(p);
  S.presetPrizes=S.presetPrizes.filter(x=>x!==p);
  updateHUD();renderExchange();
}
const trayItems=[];
function moveToTray(p){
  p.group.parent&&p.group.parent.remove(p.group);
  p.group.scale.setScalar(0.48);p.group.rotation.set(0,rand(-0.4,0.4),0);p.group.quaternion.setFromEuler(p.group.rotation);
  trayGroup.add(p.group);trayItems.push(p.group);
  while(trayItems.length>3){const o=trayItems.shift();trayGroup.remove(o);}
  trayItems.forEach((g,i)=>{g.position.set(-3.3+i*0.5+(3-trayItems.length)*0.25,-6.68+0.4,4.42);});
}
function clearTray(){trayItems.length=0;trayGroup&&trayGroup.clear();}
function endPlay(){
  const r=S.report;r.wins=S.playWins.slice();
  if(S.presetStart){r.pushed=S.presetStart.filter(x=>!x.p.won).map(x=>({p:x.p,dd:x.d-distToHole(x.p.body.position)})).filter(x=>x.dd>0.12);}
  S.lastReport=r;S.phase='idle';S.strong=false;S.grip=null;S.candidate=null;
  renderReport();updateHUD();
}
function stepSim(h){
  if(S.built){updateGame(h);updateSwing(h);positionRig();syncClawPhysics(h);}
  world.step(h);
  if(S.built)postStep(h);
}

/* =====================================================================
   OWNER SIMULATION (Monte Carlo, same grip constants)
   ===================================================================== */
function gunPortProb(P,mid,skill){
  const d={guard:P.guardCm/10,ov:P.overhang/100,gap:P.rodGapCm/10};
  let p=(skill==='pro'?0.24:0.07)*Math.pow(d.ov/0.3,1.3)*clamp(1-d.guard/2.6,0.2,1);
  if(mid==='select')p*=clamp((d.gap-1.15)/0.45,0.08,1.25);
  return clamp(p,0,0.6);
}
function simAttempt(P,mid,skill,strong){
  const mc=MACHINES[mid];
  const kind=mid==='snack'?'bag':mid==='select'?'bear':(Math.random()<0.55?'cap10':Math.random()<0.75?'cap30':'cap100');
  const def=DEF[kind];const sig=skill==='pro'?0.2:0.45;
  const dd=Math.hypot(gauss()*sig,gauss()*sig);const reach=GRIP.reach(dd,def.gripR);const vf=0.72+Math.random()*0.28;
  const hooked=!!def.tag&&Math.random()<(skill==='pro'?0.08:0.02);
  const shape=SHAPE[mc.prongs][def.group],mul=(hooked?1.7:1)*(strong?1.5:1);
  const mPick=(strong?1:P.pickup/100)*shape*reach*vf*mul-def.weight,mHold=(strong?1:P.hold/100)*shape*reach*vf*mul-def.weight;
  const gp=gunPortProb(P,mid,skill);
  let pDirect=0;
  if(mPick>=-0.12){const hk=hooked?0.5:1;
    const surv=Math.exp(-GRIP.hazard(mPick)*hk*1.4)*(strong?1:1-(P.jerk/100)*clamp(1-mHold*4,0,1)*0.9)*Math.exp(-GRIP.hazard(mHold)*hk*2.2);
    pDirect=surv*0.93+(1-surv)*0.05;}
  return {win:Math.random()<Math.max(pDirect,gp),def};
}
function simulateOwner(skill,N=1000){
  const P=S.P,mid=S.machineId;const plays=[];let totalCost=0;
  for(let i=0;i<N;i++){
    let k=0,since=0,won=false,cost=0;
    while(k<400&&!won){k++;since+=P.price;const strong=(P.guarantee>0&&since>=P.guarantee)||Math.random()<P.lucky/100;const r=simAttempt(P,mid,skill,strong);if(r.win){won=true;cost=r.def.points?r.def.points*POINT_COST:r.def.cost;}}
    plays.push(k);totalCost+=cost;
  }
  const avg=plays.reduce((a,b)=>a+b,0)/N;const revenue=avg*P.price;const prizeCost=totalCost/N;
  const bins=[[1,1],[2,5],[6,10],[11,20],[21,40],[41,9999]];
  const hist=bins.map(([a,b])=>plays.filter(x=>x>=a&&x<=b).length/N);
  return {avg,revenue,prizeCost,margin:1-prizeCost/revenue,p10:plays.filter(x=>x<=10).length/N,median:plays.slice().sort((a,b)=>a-b)[Math.floor(N/2)],hist,labels:['1','2–5','6–10','11–20','21–40','41+']};
}

/* =====================================================================
   AUDIO (synthesised)
   ===================================================================== */
const AU={ctx:null,
  init(){if(this.ctx||TEST)return;try{this.ctx=new (window.AudioContext||window.webkitAudioContext)();}catch(e){}},
  tone(f,d,type='square',vol=0.05,slide=0,delay=0){if(!S.sound||!this.ctx)return;const t=this.ctx.currentTime+delay,o=this.ctx.createOscillator(),g=this.ctx.createGain();o.type=type;o.frequency.setValueAtTime(f,t);if(slide)o.frequency.linearRampToValueAtTime(Math.max(40,f+slide),t+d);g.gain.setValueAtTime(vol,t);g.gain.exponentialRampToValueAtTime(0.0001,t+d);o.connect(g).connect(this.ctx.destination);o.start(t);o.stop(t+d+0.02);},
  coin(){this.tone(988,0.08,'square',0.05);this.tone(1319,0.22,'square',0.05,0,0.08);},
  drop(){this.tone(320,0.6,'sawtooth',0.025,-180);},
  grab(){this.tone(160,0.12,'square',0.05);this.tone(120,0.12,'square',0.05,0,0.1);},
  slip(){this.tone(520,0.3,'triangle',0.06,-320);},
  place(){this.tone(660,0.07,'triangle',0.05);this.tone(880,0.12,'triangle',0.05,0,0.07);},
  win(){[523,659,784,1047,1319].forEach((f,i)=>this.tone(f,0.18,'square',0.05,0,i*0.09));this.tone(1568,0.5,'triangle',0.05,0,0.5);},
};

/* =====================================================================
   CAMERA
   ===================================================================== */
const VIEWS={
  front:{pos:[0,6.4,20.5],look:[0,3.3,0]},
  side:{pos:[11.6,5.6,0.6],look:[0,2.6,0.2]},
  top:{pos:[0.01,23.5,4.8],look:[0,0,0.5]},
  gun:{pos:[3.6,6.2,12.4],look:[-2.2,0.9,2.2]},
  free:null,
};
const camTargetPos=new THREE.Vector3(),camTargetLook=new THREE.Vector3();
function setView(v,temp=false){
  if(temp&&S.view!=='gun'){S.viewReturn=S.view;S.viewReturnT=2.8;}else if(!temp){S.viewReturn=null;}
  S.view=v;
  if(controls)controls.enabled=v==='free';
  if(v==='free'&&controls){controls.target.copy(camLook);}
  document.querySelectorAll('#viewSeg button').forEach(b=>b.classList.toggle('on',b.dataset.view===v));
  if(cab){cab.header.visible=v!=='top';cab.lightPanel.visible=v!=='top';}
}
function updateCamera(dt,t){
  if(S.phase==='menu'){
    const a=t*0.12,wide=camera.aspect>1.2;camTargetPos.set(Math.sin(a)*12+(wide?-2:0),7.5,Math.cos(a)*5+22);camTargetLook.set(wide?-7.5:0,3.5,0);
  }else if(S.view==='free'){controls&&controls.update();camLook.copy(controls?controls.target:camLook);return;}
  else{
    const v=VIEWS[S.view];const asp=camera.aspect;const k=asp<1?clamp(0.66/asp,1,2):1;
    camTargetLook.set(...v.look);if(asp<1&&S.view!=='top')camTargetLook.y-=1.2;camTargetPos.set(...v.pos).sub(camTargetLook).multiplyScalar(k).add(camTargetLook);
  }
  const f=1-Math.exp(-dt*(S.phase==='menu'?1.2:4));
  camera.position.lerp(camTargetPos,f);camLook.lerp(camTargetLook,f);camera.lookAt(camLook);
}

/* =====================================================================
   VISUAL SYNC
   ===================================================================== */
const bulbOn=new THREE.Color(),bulbOff=new THREE.Color();
function animateCab(c,t,celebrate){
  if(!c)return;
  const accOn=hdr(c.mc.accent,2.6),acc2=hdr(c.mc.accent2,2.2),dim=hdr(c.mc.accent,0.18),gold=hdr('#ffe45c',3);
  const step=Math.floor(t*(celebrate?14:7));
  for(let i=0;i<c.bulbCount;i++){
    let col;
    if(celebrate)col=(i+step)%2?gold:acc2;
    else col=((i+step)%5<2)?accOn:((i%2)?acc2.clone().multiplyScalar(0.25):dim);
    c.bulbs.setColorAt(i,col);
  }
  c.bulbs.instanceColor.needsUpdate=true;
}
let lcdTimer=0;
function drawLCD(){
  if(!cab)return;const g=cab.lcdCanvas.getContext('2d'),w=256,h=112;
  g.fillStyle='#061412';g.fillRect(0,0,w,h);g.fillStyle='#0f2a26';for(let y=0;y<h;y+=4)g.fillRect(0,y,w,1);
  g.fillStyle='#7dffd9';g.textAlign='center';g.textBaseline='middle';
  if(S.phase==='move'){g.font=`400 70px ${FONT_EN}`;g.fillText(String(Math.ceil(S.timer)).padStart(2,'0'),w/2,h/2+4);}
  else if(S.phase==='idle'||S.phase==='menu'){g.font=`400 26px ${FONT_EN}`;g.fillText('INSERT',w/2,h*0.34);g.fillText('NT$'+S.P.price,w/2,h*0.72);}
  else{g.font=`400 34px ${FONT_EN}`;g.fillText({drop:'DROP',grab:'GRAB',lift:'LIFT',top:'LIFT',return:'HOME',release:'OPEN',settle:'WAIT'}[S.phase]||'',w/2,h/2);}
  cab.lcdTex.needsUpdate=true;
}
function syncVisuals(dt,t){
  for(const p of prizes)if(!p.won)syncPrize(p);
  if(cab){
    const ix=S.phase==='move'?S.input.x:0,iz=S.phase==='move'?S.input.z:0;
    cab.stick.rotation.z=approach(cab.stick.rotation.z,-ix*0.35,dt*4);cab.stick.rotation.x=approach(cab.stick.rotation.x,iz*0.35,dt*4);
    if(cab.pressT>0){cab.pressT-=dt;cab.dome.scale.y=0.12;}else cab.dome.scale.y=0.24;
    cab.dome.material.emissiveIntensity=S.phase==='move'?1.4+Math.sin(t*8)*0.6:(S.phase==='idle'?0.9:0.3);
    if(S.flapT>0){S.flapT=Math.max(0,S.flapT-dt*0.6);cab.flapPivot.rotation.x=-Math.sin(S.flapT*Math.PI)*0.6;}
    lcdTimer-=dt;if(lcdTimer<=0){lcdTimer=0.2;drawLCD();}
  }
  const cel=S.celebrateT>0;if(cel)S.celebrateT-=dt;
  animateCab(cab,t,cel);neighborCabs.forEach((c,i)=>animateCab(c,t+i*0.37,false));
  if(spot)spot.intensity=cel?300+Math.sin(t*20)*120:300;
  if(S.highlightT>0){S.highlightT-=dt;const k=S.highlightT>0?Math.max(0,Math.sin(t*10))*Math.min(1,S.highlightT)*0.5:0;
    for(const p of S.presetPrizes)for(const m of p.mats)m.emissive.setRGB(k,k*0.85,k*0.3);}
  if(S.viewReturn&&S.viewReturnT>0){S.viewReturnT-=dt;if(S.viewReturnT<=0){setView(S.viewReturn);}}
}

/* =====================================================================
   UI
   ===================================================================== */
const OUTCOME={win:'出貨',lift:'剛離地就滑落',top:'到頂鬆爪',carry:'回程途中滑落',miss:'沒抓到東西',weak:'只碰到邊',bounce:'放爪後沒進洞',push:'推動了槍口'};
function fmtCm(u){return (u*10).toFixed(1)+' cm';}
function renderReport(){
  const el=$('repBody');const r=S.lastReport;
  if(!r){el.innerHTML='<p class="empty">投幣下爪之後，這裡會列出這一爪的落點偏差、抓力判定和下一爪的建議。</p>'+logHTML();return;}
  let key,pill='bad',title;
  if(r.wins.length){key='win';pill='win';title=r.wins.map(w=>w.p.label).join('、');}
  else if(r.slip){key=r.slip;title=r.target?r.target.label:'';}
  else if(r.released){key='bounce';title=r.target?r.target.label:'';}
  else if(r.pushed&&r.pushed.length){key='push';pill='ok';title=r.pushed.map(x=>x.p.label).join('、');}
  else if(r.weak){key='weak';title=r.target?r.target.label:'';}
  else {key=r.target?'lift':'miss';title=r.target?r.target.label:'';}
  const tips=[];
  if(r.d!=null&&r.d>0.25)tips.push(`爪心離獎品重心 ${fmtCm(r.d)}，抓力只剩 ${Math.round((r.reach||0)*100)}%。先在正面對左右，再按 2 從側面對前後。`);
  if(!r.target)tips.push('落爪處沒有可以抓的獎品。可以改瞄槍口獎品的外側邊緣，用爪子把它往洞口推。');
  if(r.slip==='top')tips.push('升到頂就掉，代表台主的上升後力道很低或有晃爪。直接夾回洞口不太可能，改推槍口或勾標籤。');
  if(r.slip==='carry')tips.push('回程途中滑落。回程會晃，若獎品掉在洞口邊，下一爪可以順勢推進去。');
  if(r.slip==='lift')tips.push('剛離地就鬆。這種抓力下，爪子落點要正、最好讓爪子穿過吊牌圈。');
  if(r.hooked)tips.push('這一爪勾到吊牌圈，維持力加成，滑落機率降一半。');
  if(r.strong)tips.push(`這一爪是${r.strong}，抓力全開。`);
  if(key==='push')tips.push('槍口獎品被推近洞口了，下一爪繼續推同一邊。');
  if(!tips.length&&key==='win')tips.push('漂亮！可以按「一鍵擺好槍口」再擺一組。');
  const m=(v)=>v==null?'—':(v>=0?'+':'')+Math.round(v*100);
  const bar=(v,c)=>v==null?'':`<div class="meter"><i style="width:${clamp((v+0.3)/0.8,0,1)*100}%;background:${c}"></i></div>`;
  el.innerHTML=`<div class="outcome"><span class="pill ${pill}">第 ${r.n} 爪・${OUTCOME[key]}</span></div>
  <div class="otitle">${title||'—'}</div>
  <dl class="kv" style="margin-top:10px">
    <dt>爪心偏差</dt><dd>${r.d==null?'—':fmtCm(r.d)}</dd>
    <dt>對位抓力</dt><dd>${r.reach==null?'—':Math.round(r.reach*r.vf*100)+'%'}</dd>
    <dt>勾到吊牌</dt><dd>${r.hooked?'是':'否'}</dd>
    <dt>強爪</dt><dd>${r.strong||'無'}</dd>
    <dt>離地餘裕</dt><dd>${m(r.mPick)}${bar(r.mPick,'var(--ok)')}</dd>
    <dt>上升後餘裕</dt><dd>${m(r.mHold)}${bar(r.mHold,'var(--accent)')}</dd>
  </dl>
  ${tips.map(t=>`<div class="tip">${t}</div>`).join('')}${logHTML()}`;
}
function logHTML(){const l=S.stats.log;if(!l.length)return '';return '<h3 style="margin-top:16px">出貨紀錄</h3><ul class="log">'+l.map(x=>`<li><span>第 ${x.n} 爪　<b>${x.name}</b></span><span>${x.route}${x.pts?'・+'+x.pts:''}</span></li>`).join('')+'</ul>';}
function updateHUD(){
  if(!S.mc)return;const st=S.stats,P=S.P;
  $('hMachine').textContent=S.mc.name;$('hPrice').textContent='NT$'+P.price;$('hOwner').textContent=OWNERS[S.ownerId]?OWNERS[S.ownerId].label+(S.custom?'・自訂':''):'自訂';
  $('sSpent').textContent='$'+st.spent;$('sPlays').textContent=st.plays;$('sWins').textContent=st.wins;
  $('sAvg').textContent=st.wins?'$'+Math.round(st.spent/st.wins):'—';
  $('gWrap').hidden=!(P.guarantee>0);
  if(P.guarantee>0){$('gText').textContent=`NT$${Math.min(st.sinceWin,P.guarantee)} / NT$${P.guarantee}`;$('gFill').style.width=Math.min(100,st.sinceWin/P.guarantee*100)+'%';}
  $('ptsWrap').hidden=S.machineId!=='redeem';$('sPts').textContent=st.points;
  $('tabEx').hidden=S.machineId!=='redeem';
  const busy=!['idle','move'].includes(S.phase);
  $('hud').classList.toggle('playing',S.phase!=='idle'&&S.phase!=='menu');
  $('actLabel').textContent=S.phase==='move'?'下爪':'投幣';$('actSub').textContent=S.phase==='move'?'SPACE':'NT$'+P.price;
  $('btnAct').disabled=busy;$('btnGun').disabled=S.phase!=='idle';$('btnMenu').disabled=S.phase!=='idle';
  const ph={idle:'投幣開始',move:'移動爪子',drop:'下爪中',grab:'合爪',lift:'上升',top:'到頂',return:'回洞口',release:'放爪',settle:'等待落定',menu:''}[S.phase];
  $('stPhase').textContent=ph+(S.phase==='move'&&S.strong?'・'+S.strongReason:'');
  const d=D();$('gunOv').textContent=S.portId==='bridge'?`桿距 ${S.P.rodGapCm.toFixed(1)} cm`:`懸空 ${Math.round(d.ov*100)}%`;
}
function renderPorts(){
  if(!S.mc)return;const seg=$('portSeg');
  seg.innerHTML=S.mc.ports.map(([id,n])=>`<button data-port="${id}" class="${id===S.portId?'on':''}">${n}</button>`).join('');
  seg.querySelectorAll('button').forEach(b=>b.onclick=()=>{S.portId=b.dataset.port;renderPorts();updateHUD();});
}
function renderExchange(){
  if(S.machineId!=='redeem')return;
  $('exList').innerHTML=EXCHANGE.map((e,i)=>`<li><span>${e.name}<br><small style="color:var(--muted)">${e.pts} 點</small></span><button class="btn2 ${S.stats.points>=e.pts?'primary':''}" data-ex="${i}" ${S.stats.points>=e.pts?'':'disabled'}>兌換</button></li>`).join('');
  $('exList').querySelectorAll('button').forEach(b=>b.onclick=()=>{const e=EXCHANGE[+b.dataset.ex];if(S.stats.points<e.pts)return;S.stats.points-=e.pts;toast(`已兌換：${e.name}`);AU.place();updateHUD();renderExchange();});
}
let toastT=null;
function toast(msg){const t=$('toast');t.textContent=msg;t.hidden=false;clearTimeout(toastT);toastT=setTimeout(()=>t.hidden=true,3200);}
let bannerT=null;
function showBanner(name,route){const b=$('banner');$('bannerSub').textContent=`${name}・${route}`;b.hidden=true;void b.offsetWidth;b.hidden=false;clearTimeout(bannerT);bannerT=setTimeout(()=>b.hidden=true,2600);}

function renderSliders(container,prefix){
  const el=$(container);
  el.innerHTML=SLIDERS.filter(s=>!s.only||s.only===S.machineId).map(s=>`<div class="srow"><label for="${prefix}-${s.k}"><span>${s.label}</span><output id="${prefix}-${s.k}-o">${s.fmt(S.P[s.k])}</output></label><input type="range" id="${prefix}-${s.k}" min="${s.min}" max="${s.max}" step="${s.step}" value="${S.P[s.k]}">${s.help?`<small>${s.help}</small>`:''}</div>`).join('');
  SLIDERS.forEach(s=>{const inp=$(`${prefix}-${s.k}`);if(!inp)return;inp.oninput=()=>{S.P[s.k]=Number(inp.value);$(`${prefix}-${s.k}-o`).textContent=s.fmt(S.P[s.k]);S.custom=true;onParamChange(s.k);};});
}
let guardDeb=null;
function onParamChange(k){
  saveSettings();
  if(!S.built)return;
  if(k==='guardCm'){clearTimeout(guardDeb);guardDeb=setTimeout(()=>{setGuard(D().guard);if(S.portId==='bridge'&&rodBodies.length){applyGunPort('bridge',{silent:true});}},150);}
  if(k==='price'||k==='guarantee'){updateSign(cab);}
  if(k==='rodGapCm'&&S.portId==='bridge'&&S.phase==='idle'){clearTimeout(guardDeb);guardDeb=setTimeout(()=>applyGunPort('bridge',{silent:true}),200);}
  updateHUD();
}
function renderMenu(){
  $('mCards').innerHTML=Object.values(MACHINES).map(m=>`<button class="mcard ${m.id===S.machineId?'on':''}" data-m="${m.id}" style="--c:${m.accent};--cd:${m.accentDark}"><span class="n">${m.name}</span><span class="p">$${m.price}<small>每次</small></span><span class="d">${m.desc}</span><span class="tags"><span>${m.claw}</span><span>${m.prizes}</span><span>${m.guaranteeBase?'保夾約 NT$'+m.guaranteeBase:'無保夾・點數制'}</span></span></button>`).join('');
  $('oCards').innerHTML=Object.entries(OWNERS).map(([k,o])=>`<button class="ocard ${k===S.ownerId&&!S.custom?'on':''}" data-o="${k}"><span class="lv">${o.lv}</span><b>${o.label}</b><span>${o.note}</span></button>`).join('');
  document.querySelectorAll('.mcard').forEach(b=>b.onclick=()=>{S.machineId=b.dataset.m;S.P=makeParams(S.machineId,S.ownerId);S.custom=false;applyAccent(MACHINES[S.machineId]);renderMenu();saveSettings();
    if(S.built&&S.mc.id!==S.machineId){$('btnStart').disabled=true;$('bootMsg').textContent='換機台中…';setTimeout(()=>{buildMachine(S.machineId);S.phase='menu';$('btnStart').disabled=false;$('bootMsg').textContent='';},40);}});
  document.querySelectorAll('.ocard').forEach(b=>b.onclick=()=>{S.ownerId=b.dataset.o;S.P=makeParams(S.machineId,S.ownerId);S.custom=false;renderMenu();saveSettings();});
  renderSliders('menuSliders','m');
}
function renderOwnerQuick(){
  $('ownerQuick').innerHTML=Object.entries(OWNERS).map(([k,o])=>`<button class="btn2 ${k===S.ownerId&&!S.custom?'primary':''}" data-oq="${k}">${o.label}</button>`).join('');
  $('ownerQuick').querySelectorAll('button').forEach(b=>b.onclick=()=>{S.ownerId=b.dataset.oq;S.P=makeParams(S.machineId,S.ownerId);S.custom=false;renderOwnerQuick();renderSliders('ownerSliders','o');setGuard(D().guard);updateSign(cab);updateHUD();saveSettings();toast(`已套用：${OWNERS[S.ownerId].label}`);});
}
function applyAccent(mc){const r=document.documentElement.style;r.setProperty('--accent',mc.accent);r.setProperty('--accent-ink',mc.ink);r.setProperty('--accent-tx',isLight()?mc.accentDark:mc.accent);}
function renderSim(res){
  const max=Math.max(...res.hist,0.01);
  $('simOut').innerHTML=`<div class="mc">
    <div><small>平均幾爪出貨</small><b>${res.avg.toFixed(1)}</b></div>
    <div><small>中位數</small><b>${res.median} 爪</b></div>
    <div><small>玩家平均花費</small><b>NT$${Math.round(res.revenue)}</b></div>
    <div><small>台主毛利率</small><b style="color:${res.margin>0.5?'var(--bad)':res.margin<0.15?'var(--ok)':'var(--fg)'}">${Math.round(res.margin*100)}%</b></div>
    <div><small>10 爪內出貨</small><b>${Math.round(res.p10*100)}%</b></div>
    <div><small>每件獎品成本</small><b>NT$${Math.round(res.prizeCost)}</b></div>
  </div>
  <div class="hist">${res.hist.map((v,i)=>`<div><i style="height:${v/max*100}%"></i><span>${res.labels[i]}</span></div>`).join('')}</div>
  <p class="note" style="margin-top:8px">橫軸是出貨需要的爪數。估算用本模擬器的抓力公式，實機會因獎品擺位和玩家手感有落差。</p>`;
}

/* ---------- input ---------- */
const keyMap={ArrowLeft:['x',-1],KeyA:['x',-1],ArrowRight:['x',1],KeyD:['x',1],ArrowUp:['z',-1],KeyW:['z',-1],ArrowDown:['z',1],KeyS:['z',1]};
const held=new Set();
function recomputeInput(){let x=0,z=0;for(const c of held){const m=keyMap[c];if(m){if(m[0]==='x')x+=m[1];else z+=m[1];}}S.keys={x,z};S.input.x=clamp(x+S.joy.x,-1,1);S.input.z=clamp(z+S.joy.z,-1,1);}
function mainAction(){if(S.phase==='idle'&&isCompact()&&S.panelOpen)setPanel(false);if(S.phase==='idle')insertCoin();else if(S.phase==='move')startDrop();}
function bindUI(){
  addEventListener('keydown',e=>{
    if(S.phase==='menu'||e.target.tagName==='INPUT')return;
    if(keyMap[e.code]){held.add(e.code);recomputeInput();e.preventDefault();return;}
    if(e.code==='Space'||e.code==='Enter'){if(e.target.tagName==='BUTTON'){if(e.code==='Enter')return;e.target.blur();}mainAction();e.preventDefault();}
    else if(e.code==='KeyG'){if(S.phase==='idle')applyGunPort(S.portId);}
    else if(/^Digit[1-5]$/.test(e.code)){setView(['front','side','top','gun','free'][+e.code.slice(5)-1]);}
  });
  addEventListener('keyup',e=>{if(keyMap[e.code]){held.delete(e.code);recomputeInput();}});
  addEventListener('blur',()=>{held.clear();recomputeInput();});
  const joy=$('joy'),knob=$('knob');let jid=null;
  const jmove=e=>{const r=joy.getBoundingClientRect();let dx=(e.clientX-r.left-r.width/2)/(r.width/2-20),dy=(e.clientY-r.top-r.height/2)/(r.height/2-20);const m=Math.hypot(dx,dy);if(m>1){dx/=m;dy/=m;}S.joy={x:dx,z:dy};knob.style.transform=`translate(${dx*(r.width/2-28)}px,${dy*(r.height/2-28)}px)`;recomputeInput();};
  joy.addEventListener('pointerdown',e=>{jid=e.pointerId;joy.setPointerCapture(jid);jmove(e);AU.init();});
  joy.addEventListener('pointermove',e=>{if(e.pointerId===jid)jmove(e);});
  const jend=()=>{jid=null;S.joy={x:0,z:0};knob.style.transform='';recomputeInput();};
  joy.addEventListener('pointerup',jend);joy.addEventListener('pointercancel',jend);
  $('btnAct').onclick=()=>mainAction();
  $('btnGun').onclick=()=>applyGunPort(S.portId);
  document.querySelectorAll('#viewSeg button').forEach(b=>b.onclick=()=>setView(b.dataset.view));
  $('btnPanel').onclick=()=>setPanel(!S.panelOpen);
  $('btnSheetClose').onclick=()=>setPanel(false);
  $('btnSound').onclick=()=>{S.sound=!S.sound;$('btnSound').textContent='音效：'+(S.sound?'開':'關');AU.init();};
  $('btnMenu').onclick=()=>{if(S.phase!=='idle')return;S.phase='menu';$('menu').hidden=false;$('hud').hidden=true;renderMenu();};
  document.querySelectorAll('.tabs button').forEach(b=>b.onclick=()=>{document.querySelectorAll('.tabs button').forEach(x=>x.classList.toggle('on',x===b));document.querySelectorAll('.tabbody').forEach(x=>x.hidden=x.dataset.body!==b.dataset.tab);});
  $('btnRestock').onclick=()=>{if(S.phase!=='idle')return;const want={};INVENTORY[S.machineId].forEach(([k,n])=>want[k]=n);prizes.filter(p=>!p.won).forEach(p=>want[p.kind]--);let k=0;for(const [kind,n] of Object.entries(want))for(let i=0;i<n;i++){createPrize(kind,[rand(-3,3),2.5+Math.floor(k/6)*1.3,rand(-3.2,0)],qE(rand(0,3),rand(0,6),0));k++;}settle(1.5);prizes.forEach(syncPrize);toast(k?`補了 ${k} 件獎品`:'機台已經是滿的');};
  $('btnReset').onclick=()=>{if(S.phase!=='idle')return;resetPrizes();applyGunPort(S.portId,{silent:true});toast('已重新擺台');};
  $('btnClear').onclick=()=>{S.stats={spent:0,plays:0,wins:0,prizeCost:0,sinceWin:0,points:0,log:[]};S.lastReport=null;renderReport();updateHUD();renderExchange();};
  document.querySelectorAll('#skillSeg button').forEach(b=>b.onclick=()=>{S.skill=b.dataset.skill;document.querySelectorAll('#skillSeg button').forEach(x=>x.classList.toggle('on',x===b));});
  $('btnSim').onclick=()=>renderSim(simulateOwner(S.skill));
  $('btnStart').onclick=startSim;
  const tb=()=>{const l=isLight();document.querySelectorAll('.btnTheme').forEach(b=>b.textContent=l?'🌙 深色':'☀️ 米色');};
  document.querySelectorAll('.btnTheme').forEach(b=>b.onclick=()=>{const r=document.documentElement,l=!isLight();r.classList.toggle('sc-light',l);if(l)r.dataset.theme='light';else if(r.dataset.theme==='light')delete r.dataset.theme;try{localStorage.setItem('sc_theme',l?'light':'dark');}catch(e){}tb();applyTheme3D();applyAccent(S.mc||MACHINES[S.machineId]);});
  tb();
  const bq=$('btnQuality');if(bq){bq.onclick=()=>setQuality(quality==='high'?'low':'high');applyQuality();}
  canvas.addEventListener('pointerdown',()=>AU.init());
}
function setPanel(open){S.panelOpen=open;$('panel').hidden=!open;$('btnPanel').classList.toggle('on',open);}
const isCompact=()=>matchMedia('(max-width:820px) and (orientation:portrait), (max-height:500px) and (orientation:landscape)').matches;
function startSim(){
  AU.init();
  const needBuild=!S.built||S.mc.id!==S.machineId;
  $('btnStart').disabled=true;$('bootMsg').textContent='擺台中…';
  setTimeout(()=>{
    if(needBuild){buildMachine(S.machineId);}
    else{setGuard(D().guard);updateSign(cab);S.phase='idle';applyGunPort(S.portId,{silent:true});}
    applyAccent(S.mc);
    $('menu').hidden=true;$('hud').hidden=false;$('btnStart').disabled=false;$('bootMsg').textContent='';
    if(isCompact()||innerWidth<1280)setPanel(false);
    renderReport();renderOwnerQuick();renderSliders('ownerSliders','o');renderExchange();renderPorts();updateHUD();setView('front');
    toast(`${S.mc.name}・${OWNERS[S.ownerId].label}${S.custom?'（自訂）':''}　按「投幣」開始`);
  },30);
}
function onResize(){
  if(TEST)return false;
  const [w,h]=canvasSize();if(w<2||h<2)return false;
  camera.aspect=w/h;camera.updateProjectionMatrix();
  renderer.setSize(w,h,false);composer.setSize(w,h);
  return true;
}

/* =====================================================================
   BOOT
   ===================================================================== */
let acc=0,last=0,tClock=0;
function frame(now){
  requestAnimationFrame(frame);
  const dt=Math.min(0.05,(now-(last||now))/1000);last=now;tClock+=dt;
  acc+=dt;let n=0;while(acc>=H_STEP&&n<8){stepSim(H_STEP);acc-=H_STEP;n++;}if(n>=8)acc=0;
  syncVisuals(dt,tClock);updateCamera(dt,tClock);
  if(S.phase==='move'){$('stTimer').textContent=Math.ceil(S.timer);$('stTimer').classList.toggle('low',S.timer<6);}
  else $('stTimer').textContent='';
  if(Math.floor(tClock*10)!==Math.floor((tClock-dt)*10))updateHUD();
  if(S.gpuLost)return;
  if(canvas.width<2||canvas.height<2){if(!onResize())return;}
  composer.render();
  watchFps(now);
}
/* 開始遊玩後前幾秒若平均不到 38 fps，自動降到低畫質（只在「自動」模式） */
const fpsW={t0:0,n:0,done:false};
function watchFps(now){
  if(fpsW.done||!qualityAuto||quality!=='high'||S.phase==='menu'||document.hidden){fpsW.t0=0;return;}
  if(!fpsW.t0){fpsW.t0=now;fpsW.n=0;return;}
  fpsW.n++;const el=now-fpsW.t0;
  if(el>4000){const fps=fpsW.n*1000/el;fpsW.done=true;if(fps<38){setQuality('low',true);toast(`畫面約 ${Math.round(fps)} fps，已自動切到低畫質，可在右上角改回`);}}
}
const nextFrame=()=>TEST?Promise.resolve():new Promise(r=>requestAnimationFrame(()=>setTimeout(r,0)));
async function warmShaders(){if(!TEST&&renderer.compileAsync){try{await renderer.compileAsync(scene,camera);}catch(e){}}}
async function boot(){
  applyAccent(MACHINES[S.machineId]);
  renderMenu();bindUI();
  if(!TEST){
    progress(62,'載入字型');
    try{await Promise.race([Promise.all([document.fonts.load('900 60px "Noto Sans TC"','零食場選物場兌換場'),document.fonts.load('40px Bungee','SNACK')]),new Promise(r=>setTimeout(r,1200))]);}catch(e){}
    new ResizeObserver(()=>onResize()).observe(canvas);addEventListener('resize',onResize);applyQuality();
  }
  texCache.clear();
  progress(68,'搭建遊樂場');await nextFrame();
  buildRoom();
  if(!TEST)requestAnimationFrame(frame);
  progress(74,'擺放機台和獎品');await nextFrame();
  S.mc=MACHINES[S.machineId];
  buildMachine(S.machineId,{neighbors:false});
  S.phase='menu';
  progress(88,'準備材質');await nextFrame();await warmShaders();
  renderMenu();
  progress(100,'完成');
  $('btnStart').disabled=false;
  await nextFrame();
  neighborCabs=[];buildNeighbors();
  warmShaders();
}
globalThis.__claw={S,prizes:()=>prizes,world,insertCoin,startDrop,applyGunPort,stepSim,simulateOwner,setView,buildMachine,GUNPORTS,makeParams,MACHINES,rig:()=>rig};
boot().catch(err=>{console.error(err);progress(-1,err&&err.friendly?err.message:'載入失敗：'+(err&&err.message||err));});
