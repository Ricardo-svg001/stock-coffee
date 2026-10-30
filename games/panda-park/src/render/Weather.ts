import { CanvasSource, Container, Graphics, Rectangle, Sprite, Texture } from 'pixi.js';

export type WeatherKind = 'day' | 'sunset' | 'moon' | 'galaxy' | 'storm';
export type WeatherMode = 'auto' | WeatherKind;
export const WEATHERS: { k: WeatherMode; n: string; e: string }[] = [
  { k: 'auto', n: '自動（依時間）', e: '🕰️' },
  { k: 'day', n: '晴天', e: '☀️' },
  { k: 'sunset', n: '日落', e: '🌇' },
  { k: 'moon', n: '月夜', e: '🌙' },
  { k: 'galaxy', n: '銀河', e: '🌌' },
  { k: 'storm', n: '雷雨', e: '⛈️' },
];

/** 自動模式：依當地時間 */
export function autoWeather(d = new Date()): WeatherKind {
  const h = d.getHours() + d.getMinutes() / 60;
  if (h >= 5 && h < 16.5) return 'day';
  if (h < 18.5 && h >= 16.5) return 'sunset';
  if (h >= 18.5 && h < 22) return 'moon';
  return 'galaxy';
}

/** 每種天氣讓島上物件乘上的顏色（夜晚偏藍、日落偏橘、雷雨偏灰） */
const TINT: Record<WeatherKind, number> = { day: 0xffffff, sunset: 0xffdcc0, moon: 0xb4c0e8, galaxy: 0xa8b0e0, storm: 0xa2abb6 };

const rand = (a: number, b: number) => a + Math.random() * (b - a);

/**
 * 天氣背景：
 * - 天空、遠山、月亮、銀河畫在島後面的一張 2D 畫布（只在換天氣或視窗大小改變時重畫，不佔每幀效能）。
 * - 會動的部分（雨絲、閃電、流星、閃爍的星星）用少量固定數量的 Sprite 放在 WebGL 畫面最上層。
 * - 島嶼依天氣換色調（Container tint，不使用濾鏡，iPhone 上沒有額外負擔）。
 */
export class Weather {
  readonly layer = new Container();
  kind: WeatherKind = 'day';
  mode: WeatherMode = 'auto';
  private sky: HTMLCanvasElement;
  private w = 1; private h = 1;
  private source: CanvasSource;
  private dotTex: Texture; private rainTex: Texture; private streakTex: Texture;
  private rain: { s: Sprite; v: number }[] = [];
  private stars: { s: Sprite; ph: number; sp: number }[] = [];
  private meteor: Sprite; private meteorT = 0; private meteorV = { x: 0, y: 0 };
  private flash: Sprite; private bolt = new Graphics();
  private flashT = 0; private nextStrike = 4;
  private time = 0; private repaintTimer = 0;
  private autoTimer = 0;
  private painted = false;

  constructor(private world: Container, private onChange?: (k: WeatherKind) => void) {
    this.sky = document.createElement('canvas');
    this.sky.id = 'sky';
    this.sky.setAttribute('aria-hidden', 'true');
    this.sky.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;z-index:0;pointer-events:none';
    document.body.insertBefore(this.sky, document.body.firstChild);
    // 三張小圖（星點、雨絲、流星）放在同一張 128×64 畫布，只佔一個 GPU 貼圖
    const cv = document.createElement('canvas'); cv.width = 128; cv.height = 64;
    const c = cv.getContext('2d')!;
    const dg = c.createRadialGradient(8, 8, 0, 8, 8, 8); dg.addColorStop(0, 'rgba(255,255,255,1)'); dg.addColorStop(0.35, 'rgba(255,255,255,.7)'); dg.addColorStop(1, 'rgba(255,255,255,0)'); c.fillStyle = dg; c.fillRect(0, 0, 16, 16);
    const rg = c.createLinearGradient(0, 0, 0, 48); rg.addColorStop(0, 'rgba(220,235,255,0)'); rg.addColorStop(1, 'rgba(220,235,255,.85)'); c.fillStyle = rg; c.fillRect(21, 0, 2, 48);
    const sg = c.createLinearGradient(0, 0, 120, 0); sg.addColorStop(0, 'rgba(255,255,255,0)'); sg.addColorStop(1, 'rgba(255,255,255,1)'); c.fillStyle = sg;
    c.beginPath(); c.moveTo(0, 55); c.lineTo(118, 52.5); c.arc(117, 55, 2.5, -Math.PI / 2, Math.PI / 2); c.lineTo(0, 55); c.fill();
    this.source = new CanvasSource({ resource: cv });
    this.dotTex = new Texture({ source: this.source, frame: new Rectangle(0, 0, 16, 16) });
    this.rainTex = new Texture({ source: this.source, frame: new Rectangle(20, 0, 4, 48) });
    this.streakTex = new Texture({ source: this.source, frame: new Rectangle(0, 52, 120, 6) });
    for (let i = 0; i < 40; i++) { const s = new Sprite(this.dotTex); s.anchor.set(0.5); s.visible = false; this.layer.addChild(s); this.stars.push({ s, ph: Math.random() * 6.28, sp: rand(0.8, 2.4) }); }
    this.meteor = new Sprite(this.streakTex); this.meteor.anchor.set(1, 0.5); this.meteor.visible = false; this.layer.addChild(this.meteor);
    for (let i = 0; i < 110; i++) { const s = new Sprite(this.rainTex); s.anchor.set(0.5, 1); s.visible = false; s.rotation = 0.18; this.layer.addChild(s); this.rain.push({ s, v: rand(700, 1000) }); }
    this.layer.addChild(this.bolt);
    this.flash = new Sprite(Texture.WHITE); this.flash.alpha = 0; this.flash.visible = false; this.layer.addChild(this.flash);
  }

  /** 開場就把天氣用的貼圖上傳 GPU（之後切換天氣不會再新增 GPU 貼圖） */
  warm(r: { texture: { initSource(s: unknown): void } }) { r.texture.initSource(this.source); r.texture.initSource(Texture.WHITE.source); }

  setMode(m: WeatherMode) {
    this.mode = m;
    this.apply(m === 'auto' ? autoWeather() : m);
  }

  private apply(k: WeatherKind) {
    const changed = k !== this.kind || !this.painted;
    this.kind = k;
    this.world.tint = TINT[k];
    for (const r of this.rain) r.s.visible = false;
    for (const s of this.stars) s.s.visible = false;
    this.meteor.visible = false; this.flash.visible = false; this.bolt.clear();
    if (k === 'storm') for (const r of this.rain) { r.s.visible = true; r.s.position.set(rand(-40, this.w + 40), rand(-60, this.h)); r.s.alpha = rand(0.35, 0.75); r.s.scale.set(1, rand(0.6, 1.2)); }
    if (k === 'moon' || k === 'galaxy') for (const s of this.stars) { s.s.visible = true; s.s.position.set(rand(0, this.w), rand(0, this.h * 0.5)); s.s.scale.set(rand(0.25, 0.55)); }
    this.nextStrike = rand(2, 6); this.meteorT = rand(2, 6);
    if (changed) this.paint();
    this.onChange?.(k);
  }

  resize(w: number, h: number) {
    if (w === this.w && h === this.h) return;
    this.w = w; this.h = h;
    this.flash.width = w; this.flash.height = h;
    clearTimeout(this.repaintTimer);
    this.repaintTimer = window.setTimeout(() => this.paint(), 120);
  }

  /** 每幀（秒）：只更新少量 Sprite */
  update(dt: number) {
    this.time += dt;
    this.autoTimer -= dt;
    if (this.mode === 'auto' && this.autoTimer <= 0) { this.autoTimer = 30; const k = autoWeather(); if (k !== this.kind) this.apply(k); }
    const k = this.kind;
    if (k === 'storm') {
      for (const r of this.rain) {
        const s = r.s; s.y += r.v * dt; s.x -= r.v * 0.18 * dt;
        if (s.y > this.h + 50) { s.y = rand(-80, -10); s.x = rand(-20, this.w + 120); }
      }
      this.nextStrike -= dt;
      if (this.nextStrike <= 0) { this.nextStrike = rand(5, 12); this.flashT = 0.0001; this.strike(); }
      if (this.flashT > 0) {
        this.flashT += dt;
        const t = this.flashT, a = t < 0.08 ? 0.55 : t < 0.14 ? 0.1 : t < 0.22 ? 0.4 : Math.max(0, 0.4 - (t - 0.22) * 1.2);
        this.flash.visible = a > 0.005; this.flash.alpha = a; this.bolt.alpha = Math.min(1, a * 2.2);
        if (a <= 0.005 && t > 0.3) { this.flashT = 0; this.bolt.clear(); this.flash.visible = false; }
      }
    } else if (k === 'moon' || k === 'galaxy') {
      for (const s of this.stars) s.s.alpha = 0.35 + 0.65 * Math.abs(Math.sin(this.time * s.sp + s.ph));
      this.meteorT -= dt;
      if (this.meteorT <= 0 && !this.meteor.visible) {
        this.meteor.visible = true; this.meteor.alpha = 1;
        this.meteor.position.set(rand(this.w * 0.3, this.w * 1.1), rand(0, this.h * 0.2));
        const ang = Math.PI - rand(0.35, 0.6); this.meteor.rotation = ang;
        const sp = rand(700, 1000); this.meteorV = { x: Math.cos(ang) * sp, y: Math.sin(ang) * sp };
        this.meteorT = k === 'galaxy' ? rand(3, 7) : rand(8, 16);
      }
      if (this.meteor.visible) {
        this.meteor.x += this.meteorV.x * dt; this.meteor.y += this.meteorV.y * dt; this.meteor.alpha -= dt * 1.4;
        if (this.meteor.alpha <= 0) this.meteor.visible = false;
      }
    }
  }

  /** 閃電：一道分岔的折線 */
  private strike() {
    const g = this.bolt; g.clear();
    let x = rand(this.w * 0.15, this.w * 0.85), y = 0;
    const pts: [number, number][] = [[x, y]], end = rand(this.h * 0.25, this.h * 0.45);
    while (y < end) { x += rand(-24, 24); y += rand(16, 34); pts.push([x, y]); }
    const path = (p: [number, number][], w: number, a: number) => { g.moveTo(p[0][0], p[0][1]); for (const q of p.slice(1)) g.lineTo(q[0], q[1]); g.stroke({ width: w, color: 0xf4f0ff, alpha: a }); };
    path(pts, 6, 0.25); path(pts, 2.2, 1);
    const b = pts[(pts.length / 2) | 0], br: [number, number][] = [b];
    let bx = b[0], by = b[1];
    for (let i = 0; i < 4; i++) { bx += rand(10, 30) * (Math.random() < 0.5 ? -1 : 1); by += rand(14, 26); br.push([bx, by]); }
    path(br, 1.4, 0.85);
  }

  // ---------- 背景畫布（換天氣、改變視窗大小時才重畫） ----------
  private paint() {
    const dpr = Math.min(2, window.devicePixelRatio || 1), w = Math.max(1, this.w), h = Math.max(1, this.h);
    const cw = Math.round(w * dpr), ch = Math.round(h * dpr);
    if (this.sky.width !== cw || this.sky.height !== ch) { this.sky.width = cw; this.sky.height = ch; }
    const c = this.sky.getContext('2d'); if (!c) return;
    this.painted = true;
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    const k = this.kind;
    const sky = (stops: [number, string][]) => { const g = c.createLinearGradient(0, 0, 0, h); for (const [t, col] of stops) g.addColorStop(t, col); c.fillStyle = g; c.fillRect(0, 0, w, h); };
    let seed = 7; const R = () => { seed = (seed * 16807) % 2147483647; return (seed - 1) / 2147483646; };
    const glow = (x: number, y: number, r: number, col: string) => { const g = c.createRadialGradient(x, y, 0, x, y, r); g.addColorStop(0, col); g.addColorStop(1, col.replace(/[\d.]+\)$/, '0)')); c.fillStyle = g; c.fillRect(x - r, y - r, r * 2, r * 2); };
    const starsField = (n: number, maxY: number, bright: number) => {
      for (let i = 0; i < n; i++) { const x = R() * w, y = Math.pow(R(), 1.3) * maxY, r = R() < 0.06 ? 1.4 : 0.4 + R() * 0.7; c.fillStyle = `rgba(255,255,255,${(0.3 + R() * 0.7) * bright})`; c.beginPath(); c.arc(x, y, r, 0, 6.283); c.fill(); }
    };
    // 遠山：好幾層水墨山影，越遠越淡
    const mountains = (cols: string[], base: number) => {
      cols.forEach((col, li) => {
        const y0 = h * (base + li * 0.07), amp = h * (0.09 - li * 0.012);
        c.fillStyle = col; c.beginPath(); c.moveTo(0, h);
        for (let x = 0; x <= w + 20; x += 18) {
          const t = x / w * (4 + li * 2) + li * 1.7;
          const y = y0 - Math.abs(Math.sin(t)) * amp * 0.8 - Math.sin(t * 2.3 + 1) * amp * 0.25 - (R() - 0.5) * 4;
          c.lineTo(x, y);
        }
        c.lineTo(w, h); c.closePath(); c.fill();
      });
    };
    const clouds = (n: number, col: string, y0: number, y1: number, sc = 1) => {
      for (let i = 0; i < n; i++) {
        const x = R() * w, y = y0 + R() * (y1 - y0), s = (30 + R() * 50) * sc;
        c.fillStyle = col;
        for (let j = 0; j < 5; j++) { c.beginPath(); c.ellipse(x + (j - 2) * s * 0.55, y + Math.abs(j - 2) * s * 0.08, s * (0.55 - Math.abs(j - 2) * 0.08), s * 0.32, 0, 0, 6.283); c.fill(); }
      }
    };

    if (k === 'day') {
      sky([[0, '#9fd3ee'], [0.45, '#d4ecf1'], [0.75, '#f6efdc'], [1, '#efe4cc']]);
      glow(w * 0.82, h * 0.1, Math.max(w, h) * 0.25, 'rgba(255,248,214,.85)');
      clouds(6, 'rgba(255,255,255,.75)', h * 0.04, h * 0.28);
      mountains(['rgba(150,185,190,.45)', 'rgba(120,165,160,.45)', 'rgba(110,150,130,.4)'], 0.5);
      glow(w * 0.5, h * 0.62, Math.max(w, h) * 0.5, 'rgba(255,250,236,.5)');
    } else if (k === 'sunset') {
      sky([[0, '#36457e'], [0.3, '#8a5b8f'], [0.55, '#e3787f'], [0.75, '#ffb46b'], [1, '#ffd9a0']]);
      const sx = w * 0.25, sy = h * 0.52;
      glow(sx, sy, Math.max(w, h) * 0.45, 'rgba(255,190,120,.6)');
      c.fillStyle = '#ffe2a6'; c.beginPath(); c.arc(sx, sy, Math.min(w, h) * 0.07, 0, 6.283); c.fill();
      clouds(7, 'rgba(255,160,150,.45)', h * 0.08, h * 0.4, 1.2);
      clouds(4, 'rgba(120,80,130,.35)', h * 0.05, h * 0.25, 1.4);
      mountains(['rgba(150,90,120,.55)', 'rgba(110,70,110,.6)', 'rgba(80,55,95,.65)'], 0.52);
    } else if (k === 'moon') {
      sky([[0, '#0c1534'], [0.5, '#1d2f5c'], [1, '#3a4f7e']]);
      starsField(160, h * 0.6, 0.8);
      const mx = w * 0.78, my = h * 0.14, mr = Math.min(w, h) * 0.065;
      glow(mx, my, mr * 7, 'rgba(200,215,255,.35)');
      c.fillStyle = '#fbf3d5'; c.beginPath(); c.arc(mx, my, mr, 0, 6.283); c.fill();
      c.fillStyle = 'rgba(210,200,170,.45)';
      for (const [dx, dy, r] of [[-0.3, -0.2, 0.22], [0.25, 0.15, 0.16], [-0.05, 0.35, 0.12]]) { c.beginPath(); c.arc(mx + dx * mr, my + dy * mr, r * mr, 0, 6.283); c.fill(); }
      clouds(4, 'rgba(120,140,190,.25)', h * 0.1, h * 0.35);
      mountains(['rgba(40,60,100,.7)', 'rgba(28,44,80,.8)', 'rgba(20,32,62,.85)'], 0.55);
    } else if (k === 'galaxy') {
      sky([[0, '#03040d'], [0.5, '#0f0f2e'], [1, '#231a4a']]);
      starsField(500, h, 0.9);
      // 銀河帶：斜斜的一條，雲氣＋密集星點
      c.save(); c.translate(w / 2, h * 0.35); c.rotate(-0.55);
      const L = Math.hypot(w, h);
      for (let i = 0; i < 40; i++) {
        const x = (R() - 0.5) * L, y = (R() - 0.5) * 70, r = 40 + R() * 90;
        const col = R() < 0.5 ? 'rgba(150,120,255,.10)' : R() < 0.5 ? 'rgba(255,170,210,.08)' : 'rgba(140,200,255,.10)';
        const g = c.createRadialGradient(x, y, 0, x, y, r); g.addColorStop(0, col); g.addColorStop(1, 'rgba(0,0,0,0)'); c.fillStyle = g; c.fillRect(x - r, y - r, r * 2, r * 2);
      }
      for (let i = 0; i < 1400; i++) {
        const x = (R() - 0.5) * L, y = (R() + R() + R() - 1.5) * 55;
        c.fillStyle = `rgba(255,${230 + R() * 25 | 0},${220 + R() * 35 | 0},${0.25 + R() * 0.6})`; c.fillRect(x, y, R() < 0.1 ? 1.6 : 0.9, R() < 0.1 ? 1.6 : 0.9);
      }
      c.fillStyle = 'rgba(10,8,25,.35)';
      for (let i = 0; i < 18; i++) { c.beginPath(); c.ellipse((R() - 0.5) * L, (R() - 0.5) * 20, 30 + R() * 60, 4 + R() * 6, 0, 0, 6.283); c.fill(); }
      c.restore();
      mountains(['rgba(25,25,60,.75)', 'rgba(16,16,42,.85)', 'rgba(10,10,28,.9)'], 0.58);
    } else {
      sky([[0, '#2c3340'], [0.5, '#4c5562'], [1, '#727b85']]);
      clouds(9, 'rgba(40,46,56,.55)', -h * 0.02, h * 0.3, 1.6);
      clouds(7, 'rgba(90,98,110,.45)', h * 0.1, h * 0.38, 1.3);
      mountains(['rgba(80,90,100,.55)', 'rgba(60,70,80,.6)', 'rgba(45,55,64,.7)'], 0.52);
      c.fillStyle = 'rgba(200,210,225,.08)'; c.fillRect(0, 0, w, h);
    }
  }

  destroy() {
    clearTimeout(this.repaintTimer);
    this.sky.remove();
    this.layer.destroy({ children: true });
    this.dotTex.destroy(false); this.rainTex.destroy(false); this.streakTex.destroy(false); this.source.destroy();
  }
}
