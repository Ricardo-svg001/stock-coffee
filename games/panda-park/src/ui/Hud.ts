import { TRACKS } from '../audio/Music';
import { EMOJI_FONT } from '../art/props';
import { mulberry32 } from '../art/paint';
import { ANIMAL, DECOR, DECORS, DecorCat, FEEDS, ITEM, ITEMS, LAND_STEPS, MAX_ANIMALS, SHOP_ANIMALS, TROUGH_CAP } from '../game/items';
import { MAX_SIZE } from '../world/WorldState';
import { WEATHERS } from '../render/Weather';
import { AnimalSheet } from '../assets/AnimalSheet';
import { BuildingSheet } from '../assets/BuildingSheet';
import type { Game } from '../core/Game';

/**
 * 畫面上的介面（DOM）：金幣與飼料、商店、儲藏室、倒飼料、音樂、提示、選取時的狀態欄、對話泡泡。
 * 版面與配色沿用原版熊貓樂園。只在數值改變時更新文字，不每幀重建。
 */
const CSS = `
:root{--ink:#6b5440}
.pp-ui *{box-sizing:border-box}
.hudbox{position:fixed;top:calc(12px + env(safe-area-inset-top));left:calc(12px + env(safe-area-inset-left));display:flex;flex-wrap:wrap;gap:6px;z-index:5;max-width:calc(100vw - 170px)}
.hudbox .more{transition:opacity .2s,transform .2s}
.hudbox.min .more{display:none}
#hCoinChip{cursor:pointer;border:0;font:inherit}
#hCoinChip .caret{font-size:11px;opacity:.55;margin-left:2px;transition:transform .2s}
.hudbox.min #hCoinChip .caret{transform:rotate(-90deg)}
.chip{display:flex;align-items:center;gap:5px;padding:7px 11px;border-radius:999px;background:rgba(255,255,255,.78);-webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);box-shadow:0 4px 14px rgba(120,90,60,.13);color:var(--ink);font:700 13px "PingFang TC","Noto Sans CJK TC",sans-serif;white-space:nowrap;font-variant-numeric:tabular-nums}
.coin{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border-radius:50%;background:radial-gradient(circle at 35% 30%,#ffe9a6,#f6b73c 60%,#d9901c);color:#fff;font:800 11px sans-serif;flex:none}
.ui{position:fixed;top:calc(12px + env(safe-area-inset-top));right:calc(12px + env(safe-area-inset-right));display:flex;gap:6px;padding:5px;background:rgba(255,255,255,.75);-webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);border-radius:14px;box-shadow:0 4px 16px rgba(120,90,60,.15);z-index:6}
.ui button,.bar button,.ctx button{border:0;background:transparent;height:34px;min-width:34px;padding:0 8px;border-radius:10px;font:600 13px "PingFang TC","Noto Sans CJK TC",sans-serif;color:var(--ink);cursor:pointer;display:flex;align-items:center;justify-content:center;gap:4px}
.ui button.on{background:#ffe6c7}
.bar{position:fixed;left:50%;bottom:calc(14px + env(safe-area-inset-bottom));transform:translateX(-50%);display:flex;gap:6px;padding:6px;background:rgba(255,255,255,.82);-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px);border-radius:18px;box-shadow:0 6px 22px rgba(120,90,60,.18);z-index:5}
.bar button{height:48px;padding:0 14px;font-size:14px;border-radius:13px;flex-direction:column;gap:1px;min-width:74px;white-space:nowrap}
.bar button b{font-size:20px;line-height:1;font-family:${EMOJI_FONT};font-weight:400}
.bar button small{font-size:10px;font-weight:600;opacity:.7;font-variant-numeric:tabular-nums}
button:active{transform:scale(.95)}
.ctx{position:fixed;left:50%;bottom:calc(84px + env(safe-area-inset-bottom));transform:translateX(-50%);display:flex;align-items:center;gap:8px;padding:6px 6px 6px 12px;background:rgba(255,255,255,.92);border-radius:14px;box-shadow:0 6px 20px rgba(120,90,60,.18);color:var(--ink);font:600 13px "PingFang TC","Noto Sans CJK TC",sans-serif;z-index:5;white-space:nowrap;max-width:calc(100vw - 24px)}
.ctx[hidden]{display:none}
.ctx .em{font-family:${EMOJI_FONT};font-size:18px;display:inline-flex;align-items:center}
.tile .pic{filter:drop-shadow(0 3px 3px rgba(0,0,0,.15))}
.card .ti{font-size:12px;font-weight:800;color:#c27a3a;margin-top:2px}
.ctx .meter{width:72px;height:8px;border-radius:9px;background:#eee3d4;overflow:hidden;flex:none}.ctx .meter i{display:block;height:100%;border-radius:9px;transition:width .3s}
.ctx .act{opacity:.72}
.ctx .danger{color:#c0504d}.ctx .danger.armed{background:#fde3df}
.toast{position:fixed;left:50%;top:calc(70px + env(safe-area-inset-top));transform:translate(-50%,-8px);padding:10px 18px;border-radius:999px;background:rgba(255,255,255,.94);color:var(--ink);font:600 14px "PingFang TC","Noto Sans CJK TC",sans-serif;box-shadow:0 6px 20px rgba(120,90,60,.18);opacity:0;transition:opacity .25s,transform .25s;pointer-events:none;z-index:30;white-space:nowrap;max-width:92vw;overflow:hidden;text-overflow:ellipsis}
.toast.on{opacity:1;transform:translate(-50%,0)}
.hint{position:fixed;left:50%;bottom:calc(84px + env(safe-area-inset-bottom));transform:translateX(-50%);color:rgba(107,84,64,.72);font:500 12.5px "PingFang TC","Noto Sans CJK TC",sans-serif;text-align:center;pointer-events:none;transition:opacity 1s;z-index:4;line-height:1.6;width:max-content;max-width:94vw}
.say{position:fixed;left:0;top:0;z-index:7;pointer-events:none;padding:7px 11px;border-radius:12px;background:#fffdf8;color:var(--ink);font:700 13px/1.35 "PingFang TC","Noto Sans CJK TC",sans-serif;box-shadow:0 2px 8px rgba(90,60,40,.22);max-width:13em;text-align:center;transform-origin:50% 100%;will-change:transform}
.say::after{content:"";position:absolute;left:50%;bottom:-7px;margin-left:-7px;border:7px solid transparent;border-bottom:0;border-top-color:#fffdf8}
.say[hidden]{display:none}
.sheet{position:fixed;inset:0;z-index:20;display:none;align-items:center;justify-content:center;background:rgba(80,60,40,.25)}
.sheet.on{display:flex}
.panel{width:min(560px,100vw);height:min(860px,100%);display:flex;flex-direction:column;background:linear-gradient(180deg,#8f9cf2 0%,#b9c1f6 32%,#eef0fb 100%);border-radius:24px;box-shadow:0 20px 60px rgba(50,40,90,.35);overflow:hidden;color:#4b4f6b;font-family:"PingFang TC","Noto Sans CJK TC",sans-serif}
@media (max-width:600px){.panel{border-radius:0;height:100%}}
.ph{display:flex;align-items:center;gap:10px;padding:16px 16px 10px;padding-top:calc(16px + env(safe-area-inset-top))}
.ph h2{margin:0;font-size:22px;color:#fff;text-shadow:0 1px 2px rgba(60,50,120,.25);flex:1}
.ph .chip{background:rgba(255,255,255,.92)}
.x{border:0;width:36px;height:36px;border-radius:50%;background:rgba(255,255,255,.88);color:#5a5f80;font:700 18px sans-serif;cursor:pointer}
.tabs{display:flex;gap:6px;padding:0 16px 8px}.tabs button{border:0;padding:7px 14px;border-radius:999px;background:rgba(255,255,255,.45);color:#fff;font:700 13px "PingFang TC","Noto Sans CJK TC",sans-serif;cursor:pointer}.tabs button.on{background:#fff;color:#5b62b5}
.body{flex:1;overflow:auto;padding:4px 16px calc(24px + env(safe-area-inset-bottom));-webkit-overflow-scrolling:touch}
.sec{margin:14px 0 4px;font:800 19px "PingFang TC","Noto Sans CJK TC",sans-serif;color:#4b4f6b;display:flex;align-items:center;gap:8px}
.sec .new{background:#f2545b;color:#fff;font-size:12px;padding:2px 7px;border-radius:7px}
.sub{font-size:13px;color:#6d7192;margin-bottom:10px}
.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px 10px}
.card{display:flex;flex-direction:column;justify-content:flex-start;border:0;background:none;padding:0;text-align:left;cursor:pointer;font-family:inherit;color:#4b4f6b;position:relative;min-width:0}
.tile{aspect-ratio:1;max-width:100%;border-radius:18px;border:2.5px solid #e6e6ee;display:flex;align-items:center;justify-content:center;background:radial-gradient(circle,rgba(255,255,255,1) 22%,rgba(255,255,255,0) 70%),repeating-conic-gradient(from 0deg,#ffffff 0 7deg,#f0f0f4 7deg 14deg)}
.tile span{font-size:clamp(34px,10vw,58px);font-family:${EMOJI_FONT};filter:drop-shadow(0 3px 3px rgba(0,0,0,.12))}
.card .nm{margin-top:6px;font-size:14px;color:#6d7192;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.card .ds{font-size:11.5px;color:#8a8eab;line-height:1.35;margin-top:2px}
.card .pr{display:flex;align-items:center;gap:5px;font:800 16px "PingFang TC","Noto Sans CJK TC",sans-serif;color:#3f4361;margin-top:2px;font-variant-numeric:tabular-nums}
.card.poor .pr{color:#b2b5c8}
.card .cnt{position:absolute;top:6px;right:6px;background:#5b62b5;color:#fff;font:800 12px sans-serif;padding:2px 7px;border-radius:9px}
.empty{padding:30px 10px;text-align:center;color:#6d7192;font-size:14px}
.reset{margin:28px auto 0;display:block;border:0;background:rgba(255,255,255,.65);color:#a05454;padding:9px 14px;border-radius:10px;font:600 12px "PingFang TC","Noto Sans CJK TC",sans-serif;cursor:pointer}
.ver{margin:10px 0 0;text-align:center;font-size:11px;color:#8a8eab}.ver a{color:#6d7192}
.music{position:fixed;top:calc(60px + env(safe-area-inset-top));right:calc(12px + env(safe-area-inset-right));display:none;flex-direction:column;gap:2px;padding:8px;min-width:176px;background:rgba(255,255,255,.96);border-radius:14px;box-shadow:0 8px 24px rgba(120,90,60,.2);z-index:8;font:600 13px "PingFang TC","Noto Sans CJK TC",sans-serif;color:var(--ink)}
.music.on{display:flex}
.rot{position:fixed;right:calc(12px + env(safe-area-inset-right));bottom:calc(92px + env(safe-area-inset-bottom));display:flex;flex-direction:column;gap:4px;padding:5px;background:rgba(255,255,255,.75);-webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);border-radius:14px;box-shadow:0 4px 16px rgba(120,90,60,.15);z-index:5}
.rot button{border:0;background:transparent;width:42px;height:38px;border-radius:10px;font:700 18px "PingFang TC","Noto Sans CJK TC",sans-serif;color:var(--ink);cursor:pointer;display:flex;align-items:center;justify-content:center}
.rot button.sm{font-size:11.5px}
.wx{font-family:${EMOJI_FONT}}.music .mt{font-size:12px;opacity:.6;padding:2px 8px 4px}
.music button{border:0;background:transparent;text-align:left;padding:9px 10px;border-radius:9px;font:inherit;color:inherit;cursor:pointer}.music button.on{background:#ffe6c7}
.music label{display:flex;align-items:center;gap:8px;padding:8px 10px 2px;font-size:12px}.music input{flex:1;accent-color:#c98a4a}
.land{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,2fr);gap:14px;align-items:start}
.land-list{display:flex;flex-direction:column;gap:6px;font:700 14px "PingFang TC","Noto Sans CJK TC",sans-serif;color:#4b4f6b}
.land-row{display:flex;justify-content:space-between;align-items:center;gap:6px;padding:9px 12px;border-radius:12px;background:rgba(255,255,255,.7)}
.land-row span{display:flex;align-items:center;gap:5px}.land-row.done{opacity:.55}
.shake{animation:sh .35s}@keyframes sh{25%{transform:translateX(-5px)}75%{transform:translateX(5px)}}
`;

const fmt = (n: number) => Math.floor(n).toLocaleString('en-US');
const fmtDur = (s: number) => { s = Math.floor(s); const h = (s / 3600) | 0, m = ((s / 60) | 0) % 60, x = s % 60, p = (v: number) => String(v).padStart(2, '0'); return h ? `${h}:${p(m)}:${p(x)}` : `${p(m)}:${p(x)}`; };
const dayKey = () => { const d = new Date(); return d.getFullYear() * 10000 + (d.getMonth() + 1) * 100 + d.getDate(); };
function featured() {
  const rr = mulberry32(dayKey()), pool = ITEMS.filter(i => i.feat);
  for (let i = pool.length - 1; i > 0; i--) { const j = (rr() * (i + 1)) | 0; [pool[i], pool[j]] = [pool[j], pool[i]]; }
  return pool.slice(0, 6).sort((a, b) => a.p - b.p);
}
const esc = (s: string) => s.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]!));

export class Hud {
  readonly root = document.createElement('div');
  private $ = (id: string) => this.root.querySelector<HTMLElement>(`#${id}`)!;
  private toastTimer = 0;
  private sheetMode: 'shop' | 'store' | null = null;
  private shopTab: 'toy' | DecorCat | 'animal' | 'feed' | 'landbuy' = 'toy';
  private last = '';
  private ctxKey = '';
  private openedAt = Date.now();
  private timeMode: 'session' | 'total' = 'session';
  private armedRelease = 0;
  private sayFor = 0;
  private sayText = '';

  constructor(private game: Game) {
    const st = document.createElement('style'); st.textContent = CSS; document.head.appendChild(st);
    this.root.className = 'pp-ui';
    this.root.innerHTML = `
<div class="hudbox" id="hudbox"><button class="chip" id="hCoinChip" aria-label="展開或收起資訊" aria-expanded="true"><span class="coin">$</span><span id="hCoin">0</span><span class="caret">▾</span></button><div class="chip more">🌿 飼料 <span id="hFeed">0</span></div><div class="chip more" id="hCountChip">🐾 <span id="hCount">0</span></div><div class="chip more" id="hTime" style="cursor:pointer">⏱ <span id="hTimeV">00:00</span></div></div>
<div class="ui"><button id="bWeather" class="wx" aria-label="天氣">☀️</button><button id="bMusic" aria-label="背景音樂">♪ 音樂</button></div>
<div class="music" id="weather"><div class="mt">天氣背景</div>${WEATHERS.map(w => `<button data-w="${w.k}"><span class="wx">${w.e}</span> ${w.n}</button>`).join('')}</div>
<div class="rot"><button id="bRotL" aria-label="向左旋轉" title="向左旋轉">↺</button><button id="bRotR" aria-label="向右旋轉" title="向右旋轉">↻</button><button id="bFit" class="sm" aria-label="看全島" title="看全島">全島</button><button id="bHome" class="sm" aria-label="復位" title="復位">復位</button></div>
<div class="music" id="music"><div class="mt">背景音樂（lofi）</div>${TRACKS.map((t, i) => `<button data-m="${i}">${['☕', '🎋', '🌙'][i]} ${t.name}</button>`).join('')}<button data-m="-1">🔇 關閉音樂</button><label>音量 <input type="range" id="mVol" min="0" max="1" step="0.05"></label></div>
<div class="bar"><button id="bShop"><b>🛒</b>商店</button><button id="bStore"><b>📦</b>儲藏室</button><button id="bPour"><b>🥣</b><span>倒飼料</span><small id="hTrough"></small></button></div>
<div class="ctx" id="ctx" hidden></div>
<div class="say" id="say" hidden></div>
<div class="toast" id="toast"></div>
<div class="hint" id="hint">點動物聊天 ・ 拖動畫面移動 ・ 雙指縮放<br>雙指扭轉可旋轉島嶼、雙指一起上下滑可調整俯角</div>
<div class="sheet" id="sheet"><div class="panel"><div class="ph"><h2 id="pTitle"></h2><div class="chip"><span class="coin">$</span><span id="pCoin"></span></div><button class="x" id="pClose" aria-label="關閉">✕</button></div><div class="tabs" id="pTabs"></div><div class="body" id="pBody"></div></div></div>`;
    document.body.appendChild(this.root);
    // 介面上的點擊不要傳到遊戲畫面（避免拖到地圖）
    this.root.addEventListener('pointerdown', e => { if ((e.target as HTMLElement).closest('button,input,.panel,.music,.ctx')) e.stopPropagation(); });
    this.$('bShop').onclick = () => this.openShop();
    this.$('bStore').onclick = () => this.openStore();
    this.$('bPour').onclick = () => this.pour();
    this.$('pClose').onclick = () => this.closeSheet();
    this.$('sheet').addEventListener('click', e => { if ((e.target as HTMLElement).id === 'sheet') this.closeSheet(); });
    // 左上角資訊：點金幣展開或收起（收起時只留金幣，不擋住效能面板）；記住上次的選擇，手機預設收起
    let min = window.innerWidth < 600;
    try { const v = localStorage.getItem('pandaPark2.hudMin'); if (v !== null) min = v === '1'; } catch { /* 忽略 */ }
    this.setHudMin(min);
    this.$('hCoinChip').onclick = () => { const m = !this.$('hudbox').classList.contains('min'); this.setHudMin(m); try { localStorage.setItem('pandaPark2.hudMin', m ? '1' : '0'); } catch { /* 忽略 */ } };
    this.$('hTime').onclick = () => { this.timeMode = this.timeMode === 'session' ? 'total' : 'session'; this.update(true); };
    this.$('bMusic').onclick = e => { e.stopPropagation(); this.game.music.unlock(); this.$('music').classList.toggle('on'); };
    this.$('music').querySelectorAll<HTMLButtonElement>('button').forEach(b => { b.onclick = () => this.game.setMusic(+b.dataset.m!); });
    const vol = this.$('mVol') as HTMLInputElement; vol.value = String(game.music.vol); vol.oninput = () => game.music.setVol(+vol.value);
    document.addEventListener('pointerdown', e => {
      if (!(e.target as HTMLElement).closest('#music,#bMusic')) this.$('music').classList.remove('on');
      if (!(e.target as HTMLElement).closest('#weather,#bWeather')) this.$('weather').classList.remove('on');
    }, true);
    this.$('bWeather').onclick = e => { e.stopPropagation(); this.$('weather').classList.toggle('on'); };
    this.$('weather').querySelectorAll<HTMLButtonElement>('button').forEach(b => { b.onclick = () => { this.game.setWeather(b.dataset.w as never); this.$('weather').classList.remove('on'); }; });
    this.$('bRotL').onclick = () => this.game.rotateView(-1);
    this.$('bRotR').onclick = () => this.game.rotateView(1);
    this.$('bFit').onclick = () => this.game.fitIsland();
    this.$('bHome').onclick = () => this.game.resetView();
    game.music.onChange = () => this.refreshMusic();
    this.refreshMusic();
  }

  refreshMusic() {
    const m = this.game.music;
    this.$('music').querySelectorAll<HTMLButtonElement>('button').forEach(b => b.classList.toggle('on', +b.dataset.m! === m.want));
    this.$('bMusic').classList.toggle('on', m.want >= 0);
    this.$('bMusic').textContent = m.want >= 0 ? '♪ 音樂' : '♪̸ 靜音';
  }

  private setHudMin(min: boolean) {
    this.$('hudbox').classList.toggle('min', min);
    this.$('hCoinChip').setAttribute('aria-expanded', String(!min));
  }

  refreshWeather() {
    const w = this.game.weather;
    this.$('weather').querySelectorAll<HTMLButtonElement>('button').forEach(b => b.classList.toggle('on', b.dataset.w === w.mode));
    this.$('bWeather').textContent = WEATHERS.find(x => x.k === w.kind)?.e ?? '☀️';
  }

  toast(s: string, ms = 1800) {
    const t = this.$('toast'); t.textContent = s; t.classList.add('on');
    clearTimeout(this.toastTimer); this.toastTimer = window.setTimeout(() => t.classList.remove('on'), ms);
  }
  hideHint() { this.$('hint').style.opacity = '0'; }

  /** 數值改變才更新文字（每 0.25 秒呼叫一次） */
  update(force = false) {
    const st = this.game.state;
    const time = this.timeMode === 'session' ? (Date.now() - this.openedAt) / 1000 : st.playTime;
    const key = `${Math.floor(st.coins)}|${Math.floor(st.feed)}|${Math.ceil(st.trough)}|${st.activeAnimals()}|${Math.floor(time)}|${this.timeMode}`;
    if (!force && key === this.last) { this.updateCtx(); return; }
    this.last = key;
    this.$('hCoin').textContent = fmt(st.coins);
    this.$('hFeed').textContent = fmt(st.feed);
    this.$('hCount').textContent = `${st.activeAnimals()} / ${MAX_ANIMALS}`;
    this.$('hTrough').textContent = `${Math.ceil(st.trough)}/${TROUGH_CAP}`;
    this.$('hTimeV').textContent = `${this.timeMode === 'session' ? '本次' : '累計'} ${fmtDur(time)}`;
    if (this.sheetMode) this.$('pCoin').textContent = fmt(st.coins);
    this.updateCtx();
  }

  // ---------- 選取時的狀態欄 ----------
  private updateCtx() {
    const g = this.game, st = g.state, c = this.$('ctx'), sel = g.scene.selected, placing = g.placing;
    let key = 'none';
    if (placing) key = `place|${placing}`;
    else if (sel?.kind === 'animal') {
      const a = st.animals.find(x => x.id === sel.id);
      if (a) key = `a|${a.id}|${Math.ceil(a.sat)}|${st.activity(a)}|${this.armedRelease === a.id}`;
    } else if (sel?.kind === 'toy') key = `t|${sel.id}`;
    else if (sel?.kind === 'decor') key = `d|${sel.id}`;
    if (key === this.ctxKey) return;
    this.ctxKey = key;
    if (key === 'none') { c.hidden = true; return; }
    c.hidden = false;
    if (placing) {
      const it = ITEM[placing] ?? DECOR[placing], d = DECOR[placing];
      const size = d && (d.fw > 1 || d.fh > 1) ? `（${d.fw}×${d.fh} 格）` : '';
      c.innerHTML = `<span class="em">${it.e}</span><span>點草地放置 ${esc(it.n)}${size}</span><button id="cCancel">取消</button>`;
      this.$('cCancel').onclick = () => g.cancelPlacing();
    } else if (sel?.kind === 'animal') {
      const a = st.animals.find(x => x.id === sel.id)!, s = Math.ceil(a.sat);
      const color = s < 20 ? '#e46a5f' : s < 50 ? '#f1b34a' : '#86c35a';
      const armed = this.armedRelease === a.id;
      c.innerHTML = `<span class="em">${this.face(a.kind, 26)}</span><b>${esc(a.name)}</b><span class="act">${esc(st.activity(a))}</span><span>飽食</span><span class="meter"><i style="width:${s}%;background:${color}"></i></span><span id="cSat">${s}</span><button id="cRel" class="danger${armed ? ' armed' : ''}">${armed ? '確定送走？' : '送走'}</button>`;
      this.$('cRel').onclick = () => {
        if (this.armedRelease === a.id) { this.armedRelease = 0; g.release(a.id); return; }
        this.armedRelease = a.id; this.ctxKey = ''; this.updateCtx();
        window.setTimeout(() => { if (this.armedRelease === a.id) { this.armedRelease = 0; this.ctxKey = ''; this.updateCtx(); } }, 3000);
      };
    } else if (sel?.kind === 'toy') {
      const t = st.toys.find(x => x.id === sel.id);
      if (!t) { c.hidden = true; return; }
      const it = ITEM[t.k];
      c.innerHTML = `<span class="em">${it.e}</span><span>${esc(it.n)}</span><button id="cPick">收回儲藏室</button>`;
      this.$('cPick').onclick = () => g.pickupToy(t.id);
    } else if (sel?.kind === 'decor') {
      const d = st.decors.find(x => x.id === sel.id);
      if (!d) { c.hidden = true; return; }
      const it = DECOR[d.k];
      c.innerHTML = `<span class="em">${it.e}</span><span>${esc(it.n)}</span><button id="cPick">收回儲藏室</button>`;
      this.$('cPick').onclick = () => g.pickupDecor(d.id);
    }
    c.querySelectorAll('button').forEach(b => b.addEventListener('pointerdown', e => e.stopPropagation()));
  }

  // ---------- 對話泡泡（每幀更新位置） ----------
  updateSay() {
    const g = this.game, el = this.$('say');
    const a = this.sayFor ? g.state.animals.find(x => x.id === this.sayFor) : undefined;
    if (!a || !a.talk) { if (!el.hidden) el.hidden = true; this.sayFor = 0; return; }
    if (this.sayText !== a.talk.text) { this.sayText = a.talk.text; el.textContent = a.talk.text; }
    const p = g.scene.headOnScreen(a.id);
    if (!p) { el.hidden = true; return; }
    el.hidden = false;
    const t = a.talk.t, pop = t < 0.2 ? 0.6 + (t / 0.2) * 0.4 : 1, fade = Math.min(1, (a.talk.max - t) / 0.3);
    const w = el.offsetWidth, h = el.offsetHeight;
    const x = Math.max(8, Math.min(window.innerWidth - w - 8, p.x - w / 2)), y = p.y - h - 14;
    el.style.transform = `translate(${x.toFixed(1)}px,${y.toFixed(1)}px) scale(${pop.toFixed(3)})`;
    el.style.opacity = fade.toFixed(2);
  }
  showSay(id: number) { this.sayFor = id; this.sayText = ''; }

  /** 動物頭像：角色動物用圖集裡的頭像，熊貓用開場畫好的熊貓 */
  private pandaPic = '';
  private face(kind: string, h: number) {
    if (AnimalSheet.hasKind(kind)) return `<i class="pic" style="${AnimalSheet.iconStyle(kind, h)}"></i>`;
    if (kind === 'panda') {
      if (!this.pandaPic) this.pandaPic = this.game.assets.snapshotDataUrl('sit0', 160);
      return `<img class="pic" src="${this.pandaPic}" alt="" style="height:${h}px">`;
    }
    return ANIMAL[kind]?.e ?? '';
  }

  /** 建築頭像：使用者提供的建築用圖，其他用表情符號 */
  private dpic(k: string, h: number) { return BuildingSheet.has(k) ? `<i class="pic" style="${BuildingSheet.iconStyle(k, h)}"></i>` : DECOR[k]?.e ?? ''; }

  // ---------- 商店 ----------
  private card(e: string, n: string, p: number | null, extra = '', cls = '', data = '') {
    return `<button class="card ${cls}" ${data}><div class="tile"><span>${e}</span></div>${extra}<div class="nm">${esc(n)}</div>${p === null ? '' : `<div class="pr"><span class="coin">$</span>${fmt(p)}</div>`}</button>`;
  }
  openShop(tab?: 'toy' | DecorCat | 'animal' | 'feed' | 'landbuy') {
    const st = this.game.state;
    this.sheetMode = 'shop'; if (tab) this.shopTab = tab;
    this.$('pTitle').textContent = '商店'; this.$('sheet').classList.add('on');
    const tabs: [typeof this.shopTab, string][] = [['toy', '玩具'], ['build', '建築'], ['land', '地景'], ['animal', '動物'], ['feed', '糧食'], ['landbuy', '土地']];
    this.$('pTabs').innerHTML = tabs.map(([k, n]) => `<button data-t="${k}" class="${this.shopTab === k ? 'on' : ''}">${n}</button>`).join('');
    this.$('pTabs').querySelectorAll<HTMLButtonElement>('button').forEach(b => { b.onclick = () => this.openShop(b.dataset.t as typeof this.shopTab); });
    const poor = (p: number) => (st.coins < p ? 'poor' : '');
    let html = '';
    if (this.shopTab === 'feed') {
      html = `<div class="sec">動物糧食</div><div class="sub">買來的飼料放進儲藏室，按「倒飼料」倒進糧食槽</div><div class="grid">${FEEDS.map(f => this.card(f.e, `${f.n} ${f.d}`, f.p, '', poor(f.p), `data-k="${f.k}"`)).join('')}</div>`;
    } else if (this.shopTab === 'build' || this.shopTab === 'land') {
      const cat = this.shopTab, list = DECORS.filter(d => d.cat === cat && !d.noSale);
      html = `<div class="sec">${cat === 'build' ? '建築' : '地景'}</div><div class="sub">${cat === 'build' ? '涼亭、竹屋、燈籠…幫樂園蓋點東西' : '石板路、池塘、櫻花樹…佈置樂園的風景'} ・ 買來放進儲藏室，再拿出來擺</div><div class="grid">${list.map(d => this.card(this.dpic(d.k, 84), d.n, d.p, '', poor(d.p), `data-k="${d.k}"`).replace('</div><div class="pr">', `</div><div class="ds">${esc(d.desc)}</div><div class="pr">`)).join('')}</div>`;
    } else if (this.shopTab === 'landbuy') {
      const n = st.size, next = st.nextLand();
      const steps = LAND_STEPS.map(l => `<div class="land-row${l.size <= n ? ' done' : ''}"><span>${l.size}×${l.size}</span><span>${l.size <= n ? '✓ 已擴建' : `<span class="coin">$</span>${fmt(l.p)}`}</span></div>`).join('');
      html = `<div class="sec">土地</div><div class="sub">每次把島往外擴 2 格 ・ 最大 ${MAX_SIZE}×${MAX_SIZE} ・ 目前 ${n}×${n}</div>
        <div class="land">${next ? this.card('🏝️', `擴建到 ${next.size}×${next.size}`, next.p, '', poor(next.p), 'id="bLand"') : `<div class="empty">🏝️ 已經擴建到上限 ${MAX_SIZE}×${MAX_SIZE} 了</div>`}<div class="land-list">${steps}</div></div>`;
    } else if (this.shopTab === 'animal') {
      html = `<div class="sec">動物</div><div class="sub">買下就會來到樂園 ・ 目前 ${st.activeAnimals()} / ${MAX_ANIMALS} 隻 ・ 記得餵牠們</div><div class="grid">${SHOP_ANIMALS.map(a => this.card(this.face(a.k, 84), a.n, a.p, '', poor(a.p), `data-k="${a.k}"`).replace('</div><div class="pr">', `</div><div class="ti">${esc(a.title)}</div><div class="ds">${esc(a.desc)}</div><div class="pr">`)).join('')}</div>`;
    } else {
      html = `<div class="sec">今日精選 <span class="new">新</span></div><div class="sub">每天換一批</div><div class="grid">${featured().map(i => this.card(i.e, i.n, i.p, '', poor(i.p), `data-k="${i.k}"`)).join('')}</div>
        <div class="sec">常駐系列</div><div class="sub">隨時都能購買</div><div class="grid">${ITEMS.filter(i => !i.feat).map(i => this.card(i.e, i.n, i.p, '', poor(i.p), `data-k="${i.k}"`)).join('')}</div>`;
    }
    this.$('pBody').innerHTML = html;
    this.$('pBody').querySelectorAll<HTMLButtonElement>('.card[data-k]').forEach(b => { b.onclick = () => this.buy(b.dataset.k!, b); });
    const land = this.root.querySelector<HTMLButtonElement>('#bLand');
    if (land) land.onclick = () => {
      const r = this.game.buyLand(); this.toast(r.msg, 2600);
      if (!r.ok) { land.classList.remove('shake'); void land.offsetWidth; land.classList.add('shake'); return; }
      this.closeSheet(); this.update(true);
    };
    this.$('pCoin').textContent = fmt(st.coins);
  }
  private buy(k: string, el: HTMLElement) {
    const r = this.game.buy(k);
    this.toast(r.msg, 2200);
    if (!r.ok) { el.classList.remove('shake'); void el.offsetWidth; el.classList.add('shake'); return; }
    if (ANIMAL[k]) { this.closeSheet(); return; }   // 買了動物：關掉商店看牠出場
    const scroll = this.$('pBody').scrollTop; this.openShop(); this.$('pBody').scrollTop = scroll;
  }

  // ---------- 儲藏室 ----------
  openStore() {
    const g = this.game, st = g.state;
    this.sheetMode = 'store'; this.$('pTitle').textContent = '儲藏室'; this.$('sheet').classList.add('on'); this.$('pTabs').innerHTML = '';
    const owned = Object.entries(st.inv).filter(([k, n]) => n > 0 && ITEM[k]);
    const ownedDecor = Object.entries(st.inv).filter(([k, n]) => n > 0 && DECOR[k]);
    this.$('pBody').innerHTML = `<div class="sec">飼料</div><div class="sub">庫存 ${fmt(st.feed)} 份 ・ 糧食槽 ${Math.ceil(st.trough)}/${TROUGH_CAP}</div>
      <div class="grid">${this.card('🥣', '倒進糧食槽', null, '', '', 'id="sPour"')}</div>
      <div class="sec">玩具</div><div class="sub">點一下拿出來，再點草地放好 ・ 場上已有 ${st.toys.length} 個</div>
      ${owned.length ? `<div class="grid">${owned.map(([k, n]) => this.card(ITEM[k].e, ITEM[k].n, null, `<span class="cnt">×${n}</span>`, '', `data-k="${k}"`)).join('')}</div>` : '<div class="empty">還沒有玩具，去商店逛逛吧 🛒</div>'}
      <div class="sec">建築與地景</div><div class="sub">點一下拿出來，再點草地放好（大的會佔好幾格） ・ 場上已有 ${st.decors.length} 個</div>
      ${ownedDecor.length ? `<div class="grid">${ownedDecor.map(([k, n]) => this.card(this.dpic(k, 84), DECOR[k].n, null, `<span class="cnt">×${n}</span>`, '', `data-k="${k}"`)).join('')}</div>` : '<div class="empty">還沒有建築或地景，商店的「建築」「地景」可以買 🏯</div>'}
      <button class="reset" id="sReset">重置樂園</button>
      <div class="ver">熊貓樂園 ${g.build} ・ <a href="/panda/classic">原版熊貓樂園</a> ・ <a href="/">回 Stock Coffee</a></div>`;
    this.$('sPour').onclick = () => { this.closeSheet(); this.pour(); };
    let armed = false;
    this.$('sReset').onclick = () => {
      if (!armed) { armed = true; this.$('sReset').textContent = '確定重置？存檔會清空，重新給 30,000 金幣'; return; }
      g.resetGame();
    };
    this.$('pBody').querySelectorAll<HTMLButtonElement>('.card[data-k]').forEach(b => { b.onclick = () => { this.closeSheet(); g.startPlacing(b.dataset.k!); }; });
    this.$('pCoin').textContent = fmt(st.coins);
  }

  closeSheet() { this.$('sheet').classList.remove('on'); this.sheetMode = null; }
  get sheetOpen() { return this.sheetMode !== null; }

  private pour() { const r = this.game.pour(); this.toast(r.msg); this.update(true); }
}
