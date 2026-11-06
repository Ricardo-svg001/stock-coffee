import { Container, Graphics, Matrix, Sprite } from 'pixi.js';
import type { AssetManager } from '../assets/AssetManager';
import { GRASS_VARIANTS, PANDA_UNIT } from '../assets/catalog';
import { troughLevelIdx } from '../art/props';
import { DECOR, HOLD_ACTS } from '../game/items';
import type { AnimalSheet } from '../assets/AnimalSheet';
import type { BuildingSheet } from '../assets/BuildingSheet';
import { AnimalRig } from '../systems/AnimalRig';
import { AnimationSystem } from '../systems/AnimationSystem';
import { Cullable, CullingSystem } from '../systems/CullingSystem';
import { DepthSorter } from '../systems/DepthSorter';
import { isoX, isoY, SLAB_DEPTH, TILE_H } from './iso';
import { Animal, Decor, MAX_SIZE, Toy, TROUGH_TX, TROUGH_TY, WorldState } from './WorldState';

/** 熊貓用逐格動畫的 Sprite；其他動物用可愛風格的部位骨架 */
interface AnimalView {
  a: Animal; view: Container; sprite: Sprite | null; rig: AnimalRig | null; shadow: Sprite; bubble: Sprite; cull: Cullable;
  /** 熊貓玩玩具用：手上的玩具、疊在玩具前面的手掌、風箏線／飛碟光束 */
  held: Sprite | null; paws: Sprite | null; line: Graphics | null; lineOn: boolean;
  /** 這一幀實際畫的位置（玩耍時會坐到玩具上）與離地高度 */
  wx: number; wy: number; lift: number;
}
interface ToyView { t: Toy; sprite: Sprite; cull: Cullable; rolling: boolean }
/** 熊貓玩耍時的姿勢：on＝往玩具中心移動的比例、elev＝離地（世界像素）、hop＝跳（原版單位）、sway＝搖擺（弧度）、hide＝透明、rideX＝橫移（世界像素） */
interface PlayPose { on: number; elev: number; hop: number; sway: number; hide: number; rideX: number; beam: number }
interface Fish { s: Sprite; r: number; w: number; ph: number; wob: number }
interface WS { w: number; h: number; ax: number; ay: number }
interface DecorView { d: Decor; sprite: Sprite; cull: Cullable; ground: boolean; popped?: boolean; ws: WS; base: number; scale: number; jx: number; jy: number; extras: { s: Sprite; dx: number; dy: number; cull: Cullable }[]; fish: Fish[] }
interface PropView { s: Sprite; x: number; y: number; tx: number; ty: number; tex: string; cull: Cullable }
interface Particle { s: Sprite; vx: number; vy: number; life: number; max: number; kind: string; grow: number }

const POOL = 72;
const easeOutBack = (x: number) => { const c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2); };
const hash = (x: number, y: number) => { const h = Math.sin(x * 127.1 + y * 311.7) * 43758.5453; return h - Math.floor(h); };
const TREE_SCALE = [1, 1.12, 1.25];
const clamp01 = (x: number) => Math.max(0, Math.min(1, x));
const smooth = (e0: number, e1: number, x: number) => { const t = clamp01((x - e0) / (e1 - e0)); return t * t * (3 - 2 * t); };
const REST: PlayPose = { on: 0, elev: 0, hop: 0, sway: 0, hide: 0, rideX: 0, beam: 0 };
/** 水面上的香蒲（相對池塘中心，Tile）與魚的數量 */
const WATER: Record<string, { cat: [number, number][]; fish: number; r: number }> = {
  pond: { cat: [[-1.05, -0.35], [0.85, 0.95]], fish: 3, r: 1.0 },
  bigpond: { cat: [[-1.55, -0.45], [-0.9, 1.45], [1.5, 0.65]], fish: 5, r: 1.4 },
};

/** 地面圖層的本地座標：每格 64 單位（俯視、未投影） */
const L = 64;
/** 預設視角（45° 等角、俯角 30°）投影的反矩陣：原本畫成等角的地面貼圖（草地、池塘、影子）放進地面圖層時先「攤平」 */
const INV0 = { a: 0.5, b: -0.5, c: 1, d: 1 };
/** 俯角範圍（度）：越大越接近正上方往下看 */
export const PITCH_MIN = 20, PITCH_MAX = 58, PITCH_DEFAULT = 30;
const COS30 = Math.cos(Math.PI / 6);

export type Hit = { kind: 'animal'; id: number } | { kind: 'toy'; id: number } | { kind: 'decor'; id: number } | { kind: 'trough' } | { kind: 'tile'; tx: number; ty: number } | { kind: 'none' };

/**
 * 世界場景：把 WorldState 同步成 PixiJS 顯示物件（2.5D）。
 * 圖層：島嶼側面（土層）→ 地面（草地、池塘、石板路、魚、影子；整層用一個仿射矩陣投影）→ 直立物件（依深度排序）→ 泡泡與特效。
 * 視角可以任意角度旋轉、調整俯角：地面整層換矩陣就會正確變形；直立的竹子、建築、動物只重新計算位置與前後順序。
 */
export class WorldScene {
  readonly root = new Container();
  /** 島嶼側面（螢幕座標） */
  readonly sides = new Graphics();
  /** 地面：本地座標是俯視的地圖（每格 64），整層套投影矩陣 */
  readonly ground = new Container();
  readonly terrain = new Container();
  readonly groundLayer = new Container();
  readonly fishLayer = new Container();
  readonly shadows = new Container();
  readonly objects = new Container();
  readonly overhead = new Container();
  readonly culling = new CullingSystem();
  readonly sorter: DepthSorter;
  readonly anim: AnimationSystem;
  /** 目前的視角：水平旋轉角度（弧度，0 = 原本的方向）與俯角（度） */
  angle = 0; pitch = PITCH_DEFAULT;
  private ca = 1; private sa = 0; private k = 1; private vs = 1;
  private tmp = new Matrix();
  /** 目前畫出來的地圖邊長 */
  size = 0;
  private inv: number;
  private base = new Graphics();
  private grass: { s: Sprite; tx: number; ty: number; cull: Cullable }[] = [];
  private props: PropView[] = [];
  private animals = new Map<number, AnimalView>();
  private toys = new Map<number, ToyView>();
  private decors = new Map<number, DecorView>();
  private trough: Sprite; private troughCull: Cullable;
  private ring: Sprite;
  private pool: Particle[] = [];
  private version = -1;
  private landVersion = -1;
  private time = 0;
  selected: { kind: 'animal' | 'toy' | 'decor'; id: number } | null = null;

  constructor(private state: WorldState, private am: AssetManager, private sheet: AnimalSheet, private bsheet: BuildingSheet, angle = 0, pitch = PITCH_DEFAULT) {
    this.inv = 1 / am.scale;
    this.setParams(angle, pitch);
    this.terrain.addChild(this.base);
    this.ground.addChild(this.terrain, this.groundLayer, this.fishLayer, this.shadows);
    this.root.addChild(this.sides, this.ground, this.objects, this.overhead);
    this.sorter = new DepthSorter(this.objects);
    this.anim = new AnimationSystem(am);
    this.trough = this.sprite('trough3', this.objects);
    this.troughCull = { view: this.trough, x0: 0, y0: 0, x1: 0, y1: 0 }; this.culling.add(this.troughCull);
    this.ring = this.sprite('ring', this.shadows); this.ring.visible = false; this.ring.anchor.set(0.5);
    for (let i = 0; i < POOL; i++) { const s = this.sprite('heart', this.overhead); s.visible = false; this.pool.push({ s, vx: 0, vy: 0, life: 0, max: 0, kind: 'heart', grow: 0 }); }
    this.syncLand();
    this.sync(0);
  }

  // ---------- 投影（任意角度旋轉＋俯角） ----------
  private n() { return this.state.size; }
  private setParams(angle: number, pitch: number) {
    const T = Math.PI * 2; angle = ((((angle + Math.PI) % T) + T) % T) - Math.PI;   // 保持在 -180°～180°
    this.angle = angle; this.pitch = Math.min(PITCH_MAX, Math.max(PITCH_MIN, pitch));
    this.ca = Math.cos(angle); this.sa = Math.sin(angle);
    const ph = (this.pitch * Math.PI) / 180;
    this.k = Math.sin(ph) / 0.5;            // 地面在畫面上的上下壓縮（預設 30° 時為 1）
    this.vs = Math.cos(ph) / COS30;         // 直立高度的縮放（島嶼側面的厚度）
  }
  /** 世界 Tile 座標繞地圖中心旋轉後的座標 */
  private rot2(x: number, y: number): [number, number] {
    const c = this.n() / 2, dx = x - c, dy = y - c;
    return [this.ca * dx - this.sa * dy + c, this.sa * dx + this.ca * dy + c];
  }
  sx(x: number, y: number) { const [a, b] = this.rot2(x, y); return isoX(a, b); }
  sy(x: number, y: number) { const [a, b] = this.rot2(x, y), c = this.n() / 2; return c * 64 + (isoY(a, b) - c * 64) * this.k; }
  /** 畫面（世界像素）→ 地面上的 Tile 座標 */
  unproject(px: number, py: number) {
    const c = this.n() / 2, A = px / 64, B = (py - c * 64) / (32 * this.k), u = (A + B) / 2, v = (B - A) / 2;
    return { x: this.ca * u + this.sa * v + c, y: -this.sa * u + this.ca * v + c };
  }
  private depth(view: Container, x: number, y: number, offset = 0) { const [a, b] = this.rot2(x, y); this.sorter.set(view, a, b, offset); }
  /** 世界方向 → 畫面上往右（1）或往左（-1），0 表示正上下 */
  screenDir(dx: number, dy: number) { const s = (this.ca * dx - this.sa * dy) - (this.sa * dx + this.ca * dy); return Math.abs(s) < 1e-3 ? 0 : s > 0 ? 1 : -1; }
  /** 世界的 x 軸在畫面上朝左時，橫向的建築圖鏡像 */
  private get mirrored() { return this.ca - this.sa < -1e-6; }
  /** 把原本畫成等角投影的貼圖放進地面圖層（攤平，交給地面矩陣重新投影）；k 是額外縮放 */
  private flat(s: Sprite, x: number, y: number, k = 1) {
    const m = this.tmp, f = this.inv * k;
    m.set(INV0.a * f, INV0.b * f, INV0.c * f, INV0.d * f, x * L, y * L);
    s.setFromMatrix(m);
  }
  private flatBounds(c: Cullable, x: number, y: number, r: number) {
    const px = this.sx(x, y), py = this.sy(x, y);
    c.x0 = px - r; c.x1 = px + r; c.y0 = py - r * 0.6; c.y1 = py + r * 0.6;
  }

  /** 換視角（角度弧度、俯角度數）：地面換矩陣、側面重畫、直立物件重新擺放 */
  setView(angle: number, pitch = this.pitch) {
    this.setParams(angle, pitch);
    this.layout();
  }

  private applyGround() {
    const { ca, sa, k } = this, m = this.tmp;
    m.set(ca - sa, 0.5 * k * (ca + sa), -(sa + ca), 0.5 * k * (ca - sa), this.sx(0, 0), this.sy(0, 0));
    this.ground.setFromMatrix(m);
    this.drawSides();
  }

  /** 島嶼的側面土層：只畫朝向鏡頭的邊，依朝向深淺不同 */
  private drawSides() {
    const n = this.n(), g = this.sides, D = SLAB_DEPTH * this.vs;
    g.clear();
    const P = [[0, 0], [n, 0], [n, n], [0, n]].map(([x, y]) => [this.sx(x, y), this.sy(x, y)]);
    const cy = this.sy(n / 2, n / 2);
    const bands: [number, number, number][] = [[0, 0.16, 0x6f9c3f], [0.16, 0.5, 0x9a6a43], [0.5, 0.8, 0x845735], [0.8, 1, 0x6b4429]];
    for (let i = 0; i < 4; i++) {
      const [ax, ay] = P[i], [bx, by] = P[(i + 1) % 4];
      if ((ay + by) / 2 <= cy + 1) continue;
      const shade = bx - ax > 0 ? 0.82 : 1;   // 光從左上來：朝右的面比較暗
      for (const [o1, o2, col] of bands) {
        const r = ((col >> 16) & 255) * shade, gg = ((col >> 8) & 255) * shade, b = (col & 255) * shade;
        g.poly([ax, ay + D * o1 - (o1 ? 0 : 1), bx, by + D * o1 - (o1 ? 0 : 1), bx, by + D * o2, ax, ay + D * o2]).fill((r << 16) | (gg << 8) | b);
      }
      // 土裡的小石子
      for (let j = 1; j < 2 * n; j++) {
        const t = j / (2 * n), h = 0.55 + 0.3 * Math.abs(Math.sin(j * 12.9898));
        g.circle(ax + (bx - ax) * t, ay + (by - ay) * t + D * h, 1.6 + (j % 3) * 0.5).fill({ color: 0x5a3a24, alpha: 0.45 });
      }
    }
  }

  private sprite(tex: string, parent: Container): Sprite {
    const s = new Sprite(this.am.get(tex));
    s.scale.set(this.inv);
    parent.addChild(s);
    return s;
  }

  private setBounds(c: Cullable, tex: string | WS, sx: number, sy: number, mirror = false, k = 1) {
    const ws = typeof tex === 'string' ? this.am.worldSize(tex) : tex, ax = mirror ? ws.w - ws.ax : ws.ax;
    c.x0 = sx - ax * k; c.y0 = sy - ws.ay * k; c.x1 = c.x0 + ws.w * k; c.y1 = c.y0 + ws.h * k;
  }

  // ---------- 地形（會隨土地擴建長大） ----------
  /** 地圖大小或地面點綴改變時：補草地格、重畫土層與底色、補小點綴 */
  private syncLand() {
    const st = this.state, n = st.size;
    if (st.landVersion === this.landVersion) return;
    this.landVersion = st.landVersion;
    if (n !== this.size) {
      for (let ty = 0; ty < n; ty++) for (let tx = 0; tx < n; tx++) {
        if (tx < this.size && ty < this.size) continue;
        const v = ((tx * 7 + ty * 13 + ((tx * ty) % 5)) % GRASS_VARIANTS + GRASS_VARIANTS) % GRASS_VARIANTS;
        const s = this.sprite(`grass${v}`, this.terrain), cull: Cullable = { view: s, x0: 0, y0: 0, x1: 0, y1: 0 };
        this.flat(s, tx + 0.5, ty + 0.5, 1.012);   // 稍微放大一點點，旋轉時格子之間不會露縫
        this.culling.add(cull); this.grass.push({ s, tx, ty, cull });
      }
      // 草地底色：鋪在所有草地 Tile 下面，避免 Tile 接縫在深色天空前透出細線
      this.base.clear();
      this.base.rect(0.5, 0.5, n * L - 1, n * L - 1).fill(0x78bd4f);
      this.size = n;
    }
    for (let i = this.props.length; i < st.props.length; i++) {
      const p = st.props[i], s = this.sprite(p.tex, this.objects), cull: Cullable = { view: s, x0: 0, y0: 0, x1: 0, y1: 0 };
      this.culling.add(cull); this.props.push({ s, x: p.x, y: p.y, tx: p.tx, ty: p.ty, tex: p.tex, cull });
    }
    this.layout();
  }

  /** 依目前視角擺放所有靜態物件（開場、旋轉、擴建時呼叫） */
  private layout() {
    this.applyGround();
    for (const g of this.grass) this.flatBounds(g.cull, g.tx + 0.5, g.ty + 0.5, 100 * Math.max(1, this.k));
    for (const p of this.props) {
      const x = this.sx(p.x, p.y), y = this.sy(p.x, p.y);
      p.s.position.set(x, y); this.depth(p.s, p.x, p.y); this.setBounds(p.cull, p.tex, x, y);
    }
    const tx = this.sx(TROUGH_TX + 0.5, TROUGH_TY + 0.5), ty = this.sy(TROUGH_TX + 0.5, TROUGH_TY + 0.5);
    this.trough.position.set(tx, ty); this.depth(this.trough, TROUGH_TX + 0.5, TROUGH_TY + 0.5); this.setBounds(this.troughCull, 'trough4', tx, ty);
    for (const v of this.toys.values()) this.layoutToy(v);
    for (const v of this.decors.values()) this.layoutDecor(v);
  }
  private layoutToy(v: ToyView) {
    const t = v.t, e = t.rollT < 1 ? 1 - (1 - t.rollT) * (1 - t.rollT) : 1;
    const wx = t.fromX + (t.x - t.fromX) * e, wy = t.fromY + (t.y - t.fromY) * e;
    // 被踢：滾過去、彈兩下、轉圈
    const bounce = t.rollT < 1 ? Math.abs(Math.sin(t.rollT * Math.PI * 2)) * (1 - t.rollT) * 14 : 0;
    const x = this.sx(wx, wy), y = this.sy(wx, wy) - bounce;
    v.sprite.position.set(x, y); v.sprite.rotation = t.rollT < 1 ? (1 - e) * -2.4 * Math.sign(this.screenDir(t.x - t.fromX, t.y - t.fromY) || 1) : 0;
    this.depth(v.sprite, wx, wy); this.setBounds(v.cull, `toy_${t.k}`, x, y);
  }
  private decorCenter(d: Decor) { const k = DECOR[d.k]; return { x: d.x + k.fw / 2, y: d.y + k.fh / 2 }; }
  private layoutDecor(v: DecorView) {
    const c = this.decorCenter(v.d), wx = c.x + v.jx, wy = c.y + v.jy, x = this.sx(wx, wy), y = this.sy(wx, wy), m = !v.ground && this.mirrored;
    if (v.ground) {
      // 地面的池塘、石板路：跟著地面一起投影（任何角度都正確變形）
      const ws = v.ws, p = v.d.pop < 1 ? Math.max(0.01, easeOutBack(v.d.pop)) : 1;
      this.flat(v.sprite, wx, wy, p); this.flatBounds(v.cull, wx, wy, Math.max(ws.w, ws.h) * Math.max(1, this.k));
    } else {
      v.sprite.position.set(x, y); v.sprite.scale.x = Math.abs(v.sprite.scale.x) * (m ? -1 : 1);
      this.depth(v.sprite, wx, wy);
      this.setBounds(v.cull, v.ws, x, y, m, v.scale);
    }
    for (const e of v.extras) {
      const ex = c.x + e.dx, ey = c.y + e.dy, px = this.sx(ex, ey), py = this.sy(ex, ey);
      e.s.position.set(px, py); this.depth(e.s, ex, ey); this.setBounds(e.cull, 'cattail0', px, py);
    }
  }
  private decorTex(d: Decor) {
    switch (d.k) {
      case 'bamboo': return `bamboo${d.v || 1}`;
      case 'rock': return `rock${d.v & 1}`;
      default: return `decor_${d.k}`;
    }
  }

  /** 島嶼在畫面上的範圍（世界像素）；top 是往上留給竹子、樹的空間 */
  private extent(top: number) {
    const n = this.n(), xs: number[] = [], ys: number[] = [];
    for (const [x, y] of [[0, 0], [n, 0], [n, n], [0, n]]) { xs.push(this.sx(x, y)); ys.push(this.sy(x, y)); }
    return { x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys) - top, y1: Math.max(...ys) + SLAB_DEPTH * this.vs };
  }
  worldBounds() { return this.extent(120); }
  center() { const n = this.n(); return { x: this.sx(n / 2, n / 2), y: this.sy(n / 2, n / 2) - TILE_H }; }
  /** 整座島（含高大的竹子與樹）在畫面上的範圍，給「看全島」的縮放用 */
  islandRect() { return this.extent(300); }

  /** 動物、玩具或建築增減時，建立／移除對應的顯示物件 */
  private reconcile() {
    const st = this.state;
    const alive = new Set<number>();
    for (const a of st.animals) {
      alive.add(a.id);
      if (this.animals.has(a.id)) continue;
      const shadow = this.sprite('pandaShadow', this.shadows), bubble = this.sprite('bubble', this.overhead);
      shadow.anchor.set(0.5);
      let view: Container, sprite: Sprite | null = null, rig: AnimalRig | null = null;
      let held: Sprite | null = null, paws: Sprite | null = null, line: Graphics | null = null;
      if (a.kind === 'panda') {
        sprite = this.sprite('sit0', this.objects); view = sprite;
        line = new Graphics(); line.visible = false; this.objects.addChild(line);
        held = this.sprite('heart', this.objects); held.visible = false;
        paws = this.sprite('pawsHug', this.objects); paws.visible = false;
      }
      else { rig = new AnimalRig(this.sheet, a.kind); view = rig.root; this.objects.addChild(view); }
      bubble.visible = false;
      const v: AnimalView = { a, view, sprite, rig, shadow, bubble, cull: { view, x0: 0, y0: 0, x1: 0, y1: 0 }, held, paws, line, lineOn: false, wx: a.x, wy: a.y, lift: 0 };
      this.culling.add(v.cull);
      this.animals.set(a.id, v);
    }
    for (const [id, v] of this.animals) if (!alive.has(id)) {
      this.culling.remove(v.cull);
      if (v.rig) v.rig.destroy(); else v.sprite!.destroy();
      v.shadow.destroy(); v.bubble.destroy();   // 只移除顯示物件，貼圖仍在 Atlas 裡
      v.held?.destroy(); v.paws?.destroy(); v.line?.destroy();
      this.animals.delete(id);
      if (this.selected?.kind === 'animal' && this.selected.id === id) this.selected = null;
    }
    const toyAlive = new Set<number>();
    for (const t of st.toys) {
      toyAlive.add(t.id);
      if (this.toys.has(t.id)) continue;
      const sprite = this.sprite(`toy_${t.k}`, this.objects);
      const v: ToyView = { t, sprite, cull: { view: sprite, x0: 0, y0: 0, x1: 0, y1: 0 }, rolling: false };
      this.layoutToy(v); this.culling.add(v.cull); this.toys.set(t.id, v);
    }
    for (const [id, v] of this.toys) if (!toyAlive.has(id)) {
      this.culling.remove(v.cull); v.sprite.destroy(); this.toys.delete(id);
      if (this.selected?.kind === 'toy' && this.selected.id === id) this.selected = null;
    }
    const decAlive = new Set<number>();
    for (const d of st.decors) {
      decAlive.add(d.id);
      if (this.decors.has(d.id)) continue;
      const k = DECOR[d.k], ground = !!k.ground, img = this.bsheet.has(d.k);
      // 使用者提供的建築圖用建築圖集，其他用程式畫的 Atlas
      let sprite: Sprite, ws: WS, base = this.inv;
      if (img) { sprite = new Sprite(this.bsheet.get(d.k)); base = 1 / this.bsheet.scale; sprite.scale.set(base); this.objects.addChild(sprite); ws = this.bsheet.worldSize(d.k); }
      else { sprite = this.sprite(this.decorTex(d), ground ? this.groundLayer : this.objects); ws = this.am.worldSize(this.decorTex(d)); }
      const scale = d.k === 'cherry' || d.k === 'maple' ? TREE_SCALE[d.v] ?? 1 : 1;
      // 竹子、石頭在格子裡稍微錯開，看起來比較自然
      const jit = d.k === 'bamboo' || d.k === 'rock' ? 0.22 : 0, jx = (hash(d.x, d.y) - 0.5) * 2 * jit, jy = (hash(d.y + 7, d.x + 3) - 0.5) * 2 * jit;
      const v: DecorView = { d, sprite, ground, scale, jx, jy, ws, base, cull: { view: sprite, x0: 0, y0: 0, x1: 0, y1: 0 }, extras: [], fish: [] };
      const w = WATER[d.k];
      if (w) {
        w.cat.forEach(([dx, dy], i) => { const s = this.sprite(`cattail${i % 3}`, this.objects), cull: Cullable = { view: s, x0: 0, y0: 0, x1: 0, y1: 0 }; this.culling.add(cull); v.extras.push({ s, dx, dy, cull }); });
        for (let i = 0; i < w.fish; i++) {
          const s = this.sprite(`koi${i % 3}`, this.fishLayer); s.anchor.set(0.5);
          v.fish.push({ s, r: w.r * (0.3 + 0.5 * hash(d.id, i)), w: (0.35 + 0.35 * hash(i, d.id)) * (i % 2 ? 1 : -1), ph: hash(i * 3, d.id + 1) * Math.PI * 2, wob: 0.15 + 0.2 * hash(d.id + 2, i) });
        }
      }
      this.layoutDecor(v); this.culling.add(v.cull); this.decors.set(d.id, v);
    }
    for (const [id, v] of this.decors) if (!decAlive.has(id)) {
      this.culling.remove(v.cull); v.sprite.destroy();
      for (const e of v.extras) { this.culling.remove(e.cull); e.s.destroy(); }
      for (const f of v.fish) f.s.destroy();
      this.decors.delete(id);
      if (this.selected?.kind === 'decor' && this.selected.id === id) this.selected = null;
    }
    // 被建築、地景、玩具蓋住的小點綴不畫
    for (const p of this.props) { const i = p.ty * MAX_SIZE + p.tx, on = !st.decorAt[i] && !st.toyAt[i]; if (p.s.renderable !== on) p.s.renderable = on; }
    this.version = st.version;
  }

  /** 每幀：同步位置、動畫、特效（不配置新物件；只有動物、玩具、建築增減時才建立） */
  sync(dt: number) {
    const st = this.state;
    this.time += dt;
    if (st.landVersion !== this.landVersion) this.syncLand();
    if (st.version !== this.version) this.reconcile();
    const lv = troughLevelIdx(st.trough);
    const tt = this.am.get(`trough${lv}`); if (this.trough.texture !== tt) this.trough.texture = tt;

    // 被熊貓拿在手上、戴在頭上的玩具：地上的那個先不畫
    const heldToys = new Set<number>();
    for (const v of this.animals.values()) if (v.a.mode === 'play' && v.a.act && HOLD_ACTS.has(v.a.act)) heldToys.add(v.a.toyId);
    for (const v of this.animals.values()) {
      const a = v.a;
      const appear = a.spawn < 1 ? Math.max(0.01, easeOutBack(a.spawn)) : 1, gone = a.mode === 'leave' ? 1 - a.leave : 1;
      const f = this.screenDir(a.dirX, a.dirY); if (f) a.facing = f as 1 | -1;
      const toy = a.mode === 'play' && a.act ? this.toys.get(a.toyId) : undefined;
      const pp = toy ? this.playPose(a, toy.t) : REST;
      const wx = toy ? a.x + (toy.t.x - a.x) * pp.on : a.x, wy = toy ? a.y + (toy.t.y - a.y) * pp.on : a.y;
      const sx = this.sx(wx, wy) + pp.rideX, sy = this.sy(wx, wy);
      v.wx = wx; v.wy = wy;
      let lift = 0, w: number, h: number;
      if (v.rig) {
        lift = v.rig.pose(a, this.time);
        const k = a.size * appear * gone;
        v.view.position.set(sx, sy - lift);
        v.view.scale.set(k * a.facing, k);
        w = v.rig.half * a.size; h = -v.rig.top * a.size;
      } else {
        const s = v.sprite!, tex = this.anim.frameFor(a); if (s.texture !== tex) s.texture = tex;
        const k = this.inv * a.size * appear * gone, u = PANDA_UNIT * a.size * appear * gone;
        lift = pp.elev + pp.hop * 9 * u;
        s.position.set(sx, sy - lift); s.scale.set(k * a.facing, k); s.rotation = pp.sway;
        const ws = this.am.worldSize('walk0'); w = ws.w / 2 * a.size; h = ws.h * a.size;
      }
      v.lift = lift;
      v.view.alpha = Math.min(1, a.spawn * 3) * gone * (1 - pp.hide);
      const sh = (1 - Math.min(0.35, lift / 40)) * appear * gone * (v.rig ? 0.85 : 1) * (1 - pp.hide);
      this.flat(v.shadow, wx, wy, sh);
      // 坐上、躺上、搭乘玩具時要畫在玩具前面
      this.depth(v.view, wx, wy, pp.on > 0.01 ? 0.02 : 0);
      if (v.sprite) this.pandaExtras(v, toy?.t ?? null, pp, sx, sy - lift, appear * gone);
      const c = v.cull; c.x0 = sx - w - 8; c.x1 = sx + w + 8; c.y0 = sy - h - lift - 8; c.y1 = sy + 8;
      // 肚子餓泡泡（吃飯中、說話中不顯示）
      const hungry = a.sat < 50 && a.mode !== 'eat' && a.mode !== 'leave' && a.spawn >= 1 && !a.talk;
      v.bubble.visible = hungry;
      if (hungry) {
        const bt = this.am.get(a.sat < 20 ? 'bubbleCrit' : 'bubble'); if (v.bubble.texture !== bt) v.bubble.texture = bt;
        const bob = Math.sin(this.time * 4 + a.id) * 2 * (a.sat < 20 ? 1.6 : 1);
        v.bubble.position.set(sx, sy - this.headY(v) - lift - 6 + bob);
      }
    }
    for (const v of this.toys.values()) {
      const p = v.t.pop < 1 ? easeOutBack(v.t.pop) : 1;
      v.sprite.scale.set(this.inv * Math.max(0.01, p));
      if (v.t.rollT < 1 || v.rolling) { v.rolling = v.t.rollT < 1; this.layoutToy(v); }
      const show = !heldToys.has(v.t.id); if (v.sprite.renderable !== show) v.sprite.renderable = show;
    }
    for (const v of this.decors.values()) {
      if (v.fish.length) this.swim(v);
      if (v.ground) { if (v.d.pop < 1 || !v.popped) { v.popped = v.d.pop >= 1; this.layoutDecor(v); } continue; }
      const target = v.base * v.scale;
      if (v.d.pop >= 1 && v.sprite.scale.y === target) continue;
      const p = v.d.pop < 1 ? Math.max(0.01, easeOutBack(v.d.pop)) : 1, m = this.mirrored ? -1 : 1;
      v.sprite.scale.set(target * p * m, target * p);
    }
    // 選取光圈
    const sel = this.selected;
    let ringOn = false;
    if (sel?.kind === 'animal') { const v = this.animals.get(sel.id); if (v) { ringOn = true; this.flat(this.ring, v.a.x, v.a.y, v.a.kind === 'panda' ? 1 : 0.85); } }
    else if (sel?.kind === 'toy') { const v = this.toys.get(sel.id); if (v) { ringOn = true; this.flat(this.ring, v.t.x, v.t.y, 0.9); } }
    else if (sel?.kind === 'decor') { const v = this.decors.get(sel.id); if (v) { const k = DECOR[v.d.k], c = this.decorCenter(v.d); ringOn = true; this.flat(this.ring, c.x, c.y, 1.1 * Math.max(k.fw, k.fh)); } }
    this.ring.visible = ringOn;
    if (ringOn) this.ring.alpha = 0.75 + 0.25 * Math.sin(this.time * 5);
    this.updateFx(dt);
  }

  /** 錦鯉：在水面範圍內繞圈、擺尾，偶爾潛下去（變淡） */
  private swim(v: DecorView) {
    const c = this.decorCenter(v.d), on = v.sprite.visible && v.d.pop >= 1, t = this.time;
    for (const f of v.fish) {
      f.s.visible = on; if (!on) continue;
      const a = f.ph + t * f.w, r = f.r * (1 + Math.sin(t * 0.5 + f.ph) * f.wob);
      const x = c.x + Math.cos(a) * r, y = c.y + Math.sin(a) * r * 0.92;
      const dx = -Math.sin(a) * Math.sign(f.w), dy = Math.cos(a) * Math.sign(f.w);
      // 魚在地面圖層（俯視座標）裡游，視角怎麼轉都跟著水面正確變形
      f.s.position.set(x * L, y * L);
      f.s.rotation = Math.atan2(dy, dx);
      f.s.scale.set(this.inv * 0.85 * (1 + Math.sin(t * 9 + f.ph) * 0.06), this.inv * 0.85);
      f.s.alpha = 0.55 + 0.4 * (0.5 + 0.5 * Math.sin(t * 0.6 + f.ph * 2));
    }
  }

  private headY(v: AnimalView) {
    if (v.rig) return -v.rig.top * v.a.size * 0.97;
    const sleep = v.a.mode === 'play' && v.a.act === 'bed';
    return this.am.worldSize('walk0').h * v.a.size * (this.anim.isMoving(v.a) || sleep ? 0.62 : 0.88);
  }

  // ---------- 熊貓玩玩具 ----------
  /** 依動作與經過時間算出這一幀的姿勢（照原版的動作曲線） */
  private playPose(a: Animal, t: Toy): PlayPose {
    const ph = a.ph, th = this.am.worldSize(`toy_${t.k}`).h;
    const e = smooth(0, 1, Math.min(ph / 0.4, Math.max(0, a.timer) / 0.4));   // 開始時移過去、結束前移回來
    const p: PlayPose = { on: 0, elev: 0, hop: 0, sway: 0, hide: 0, rideX: 0, beam: 0 };
    switch (a.act) {
      case 'kick': p.hop = Math.abs(Math.sin(ph * 8)) * 0.6; break;
      case 'float': p.hop = Math.abs(Math.sin(ph * 3)) * 0.5; break;
      case 'seat': p.on = e; p.elev = th * 0.42 * e; p.sway = Math.sin(ph * 1.6) * 0.03; break;
      case 'bed': p.on = e; p.elev = th * 0.35 * e; break;
      case 'bath':
        p.sway = Math.sin(ph * 3) * 0.08;
        if (t.k === 'bathtub') { p.on = e; p.elev = th * 0.25 * e; }
        break;
      case 'hug': p.sway = Math.sin(ph * 2.2) * 0.05; if (t.k === 'gamepad') p.hop = Math.abs(Math.sin(ph * 14)) * 0.25; break;
      case 'wear': p.sway = Math.sin(ph * 2.5) * 0.06; break;
      case 'music': p.sway = Math.sin(ph * 5) * 0.1; p.hop = Math.abs(Math.sin(ph * 5)) * 0.25; break;
      case 'screen': if (t.k === 'robot') p.hop = Math.abs(Math.sin(ph * 6)) * 0.4; break;
      case 'sniff': p.sway = Math.sin(ph * 1.5) * 0.05; break;
      case 'ouch': p.hop = ph < 0.5 ? Math.sin((ph / 0.5) * Math.PI) * 1.4 : Math.abs(Math.sin(ph * 10)) * 0.15 * Math.max(0, 1.2 - ph); break;
      case 'enter': p.on = e; p.hide = e; break;
      case 'ride':
        p.on = e;
        if (t.k === 'ferris') { const g = ph * 0.9 - Math.PI / 2; p.elev = th * (0.5 + 0.36 * Math.sin(g)) * e; p.rideX = Math.cos(g) * th * 0.36 * e; }
        else if (t.k === 'carousel') { p.elev = (th * 0.35 + Math.sin(ph * 3) * th * 0.06) * e; p.rideX = Math.sin(ph * 1.2) * th * 0.18 * e; }
        else if (t.k === 'rocket') p.elev = th * (0.4 + 0.25 * Math.abs(Math.sin(ph * 0.8))) * e;
        else { p.elev = th * 0.4 * e; p.sway = Math.sin(ph * 2) * 0.1 * e; }
        break;
      case 'beam': {
        const up = Math.min(1, ph / 1.4), down = a.timer < 1.4 ? Math.max(0, a.timer / 1.4) : 1, k = Math.min(up, down);
        p.on = Math.min(1, k * 2.5); p.elev = k * th * 0.95; p.hide = smooth(0.7, 1, k); p.sway = Math.sin(ph * 4) * 0.06 * (1 - p.hide);
        p.beam = k > 0.02 || ph < 1.4 ? Math.max(0.35, 1 - p.hide * 0.6) : 0;
        break;
      }
      case 'admire': p.sway = Math.sin(ph * 1.2) * 0.03; break;
    }
    return p;
  }

  /** 熊貓手上的玩具、手掌、風箏線、飛碟光束（跟著熊貓的位置、朝向、搖擺） */
  private pandaExtras(v: AnimalView, t: Toy | null, pp: PlayPose, px: number, py: number, k: number) {
    const a = v.a, held = v.held!, paws = v.paws!, line = v.line!, u = PANDA_UNIT * a.size * k, f = a.facing;
    const cs = Math.cos(pp.sway), sn = Math.sin(pp.sway);
    /** 熊貓繪圖座標 (dx, dy) → 世界像素 */
    const P = (dx: number, dy: number): [number, number] => { const x = dx * u * f, y = dy * u; return [px + x * cs - y * sn, py + x * sn + y * cs]; };
    const z = v.view.zIndex, alpha = v.view.alpha;
    let holdOn = false, pawTex = '', drawLine = false;
    if (t && a.act && HOLD_ACTS.has(a.act)) {
      const tex = `toy_${t.k}`, ws = this.am.worldSize(tex);
      const put = (hUnits: number, dx: number, bottom: number) => {
        const [x, y] = P(dx, bottom), sc = this.inv * (hUnits * u) / ws.h;
        held.position.set(x, y); held.scale.set(sc, sc); held.rotation = pp.sway;
      };
      const tt = this.am.get(tex); if (held.texture !== tt) held.texture = tt;
      holdOn = true;
      if (a.act === 'hug') { put(34, 1, -21); pawTex = 'pawsHug'; }
      else if (a.act === 'wear') { if (t.k === 'headphone') put(64, 0, -50); else put(28, 0, -88); }
      else {   // float：拉著氣球、風箏的線
        const kite = t.k === 'kite', fy = (kite ? -185 : -150) + Math.sin(this.time * 2 + a.id) * 6, fx = 26 + Math.sin(this.time * 1.3 + a.id) * 5;
        put(kite ? 46 : 40, fx, fy + (kite ? 20 : 6)); held.rotation = pp.sway + Math.sin(this.time * 1.7 + a.id) * 0.08;
        const [x0, y0] = P(12, -36), [cx, cy] = P(24, (fy - 36) / 2), [x1, y1] = P(fx, fy + (kite ? 20 : 6));
        line.clear().moveTo(x0, y0).quadraticCurveTo(cx, cy, x1, y1).stroke({ width: Math.max(0.8, u * 0.8), color: 0x5a5050, alpha: 0.7 });
        drawLine = true; pawTex = 'pawOne';
      }
      held.alpha = alpha; held.zIndex = z + 1;
    }
    if (t && pp.beam > 0) {   // 飛碟的光束：從飛碟往下照到熊貓
      const top = this.sy(t.x, t.y) - this.am.worldSize(`toy_${t.k}`).h * 0.55, bx = this.sx(t.x, t.y), bot = this.sy(t.x, t.y) + 4, w0 = 10, w1 = 34;
      line.clear().poly([bx - w0, top, bx + w0, top, bx + w1, bot, bx - w1, bot]).fill({ color: 0xbef5ff, alpha: 0.32 * pp.beam });
      drawLine = true;
    }
    held.visible = holdOn;
    if (pawTex) {
      const pt = this.am.get(pawTex); if (paws.texture !== pt) paws.texture = pt;
      paws.position.set(px, py); paws.scale.set(this.inv * a.size * k * f, this.inv * a.size * k); paws.rotation = pp.sway;
      paws.alpha = alpha; paws.zIndex = z + 2;
    }
    paws.visible = !!pawTex;
    if (drawLine) { line.zIndex = z + 1; line.alpha = 1; }
    else if (v.lineOn) line.clear();
    line.visible = drawLine; v.lineOn = drawLine;
  }

  /** 消化邏輯層的一次性事件：金幣、愛心、碎屑（物件池，不建立新 Sprite） */
  private updateFx(dt: number) {
    const ev = this.state.fx;
    for (let i = 0; i < ev.length; i++) {
      const e = ev[i];
      if (e.kind === 'toast') continue;
      const p = this.pool.find(q => !q.s.visible); if (!p) break;
      if (e.kind === 'spark') { this.spawnSpark(p, e.tex, e.id, e.c); continue; }
      const sx = this.sx(e.x, e.y), sy = this.sy(e.x, e.y);
      p.kind = e.kind; p.life = 0;
      p.s.texture = this.am.get(e.kind === 'coin' ? 'coin' : 'heart');
      p.s.tint = e.kind === 'crumb' ? 0x9cc45c : 0xffffff;
      p.s.position.set(sx + (Math.random() - 0.5) * 16, sy - (e.kind === 'crumb' ? 30 : 70));
      p.vx = e.kind === 'crumb' ? (Math.random() - 0.5) * 50 : (Math.random() - 0.5) * 14;
      p.vy = e.kind === 'crumb' ? -50 : -34;
      p.max = e.kind === 'coin' ? 1.3 : e.kind === 'crumb' ? 0.6 : 1.1;
      p.s.scale.set(this.inv * (e.kind === 'crumb' ? 0.35 : 1)); p.s.rotation = 0; p.grow = 0;
      p.s.visible = true;
    }
    for (const p of this.pool) {
      if (!p.s.visible) continue;
      p.life += dt;
      if (p.life >= p.max) { p.s.visible = false; continue; }
      if (p.kind === 'crumb') p.vy += 260 * dt;
      p.s.x += p.vx * dt; p.s.y += p.vy * dt;
      p.s.alpha = Math.min(1, (1 - p.life / p.max) * 2);
      if (p.grow) { const g = this.inv * p.grow * (1 + p.life / p.max * 0.8); p.s.scale.set(g); }
      if (p.kind === 'note' || p.kind === 'zzz') p.s.x += Math.sin(p.life * 6) * 12 * dt;
    }
  }

  /** 熊貓玩耍時冒出的小特效 */
  private spawnSpark(p: Particle, tex: string, id: number, c?: number) {
    const v = this.animals.get(id); if (!v || v.view.alpha < 0.05 && tex !== 'note' && tex !== 'hehe') return;
    const R = Math.random, x = this.sx(v.wx, v.wy), foot = this.sy(v.wx, v.wy) - v.lift, head = foot - this.headY(v), f = v.a.facing;
    let px = x, py = head, sc = 1;
    p.kind = tex; p.life = 0; p.grow = 0; p.s.rotation = 0;
    switch (tex) {
      case 'star': px += (R() - 0.5) * 50 + f * 14; py = head + 10 + R() * 30; p.vx = (R() - 0.5) * 22; p.vy = -24; p.max = 0.9; sc = 0.6 + R() * 0.6; p.s.rotation = R() * 6; break;
      case 'note': px += (R() - 0.5) * 50; py = head - 8; p.vx = (R() - 0.5) * 24; p.vy = -34; p.max = 1.5; sc = 0.8 + R() * 0.3; break;
      case 'bubble': px += (R() - 0.5) * 60; py = foot - 10 - R() * 45; p.vx = (R() - 0.5) * 14; p.vy = -26 - R() * 20; p.max = 1.6; sc = 0.5 + R() * 0.8; break;
      case 'zzz': px += 16 * f; py = head + 4; p.vx = 9 * f; p.vy = -20; p.max = 1.7; sc = 0.7 + R() * 0.4; break;
      case 'flash': px += f * 16; py = foot - 46 * PANDA_UNIT * v.a.size; p.vx = 0; p.vy = 0; p.max = 0.35; p.grow = 0.9; break;
      default: py = head - 14; p.vx = 0; p.vy = -22; p.max = 1.4; break;   // 字：好痛！哈啾！嘿嘿
    }
    p.s.texture = this.am.get(`fx_${tex}`);
    p.s.tint = c ?? 0xffffff;
    p.s.position.set(px, py); p.s.scale.set(this.inv * sc); p.s.alpha = 1;
    p.s.visible = true;
  }

  /** 螢幕座標 → 世界座標（世界像素） */
  toWorld(sx: number, sy: number) {
    const w = this.root.parent!;
    return { x: (sx - w.x) / w.scale.x, y: (sy - w.y) / w.scale.y };
  }
  /** 動物頭頂在螢幕上的位置（給對話泡泡用） */
  headOnScreen(id: number): { x: number; y: number } | null {
    const v = this.animals.get(id); if (!v) return null;
    const w = this.root.parent!, lift = v.rig ? v.rig.lift : v.lift;
    const x = this.sx(v.wx, v.wy), y = this.sy(v.wx, v.wy) - this.headY(v) - lift;
    return { x: x * w.scale.x + w.x, y: y * w.scale.y + w.y };
  }
  /** 世界 Tile 座標 → 螢幕座標（測試與提示用） */
  tileOnScreen(x: number, y: number) {
    const w = this.root.parent!;
    return { x: this.sx(x, y) * w.scale.x + w.x, y: this.sy(x, y) * w.scale.y + w.y };
  }

  /** 螢幕座標下的地圖格（世界 Tile），不在島上回傳 null */
  tileAt(sx: number, sy: number) {
    const n = this.n(), p = this.toWorld(sx, sy), w = this.unproject(p.x, p.y);
    const tx = Math.floor(w.x), ty = Math.floor(w.y);
    return tx >= 0 && ty >= 0 && tx < n && ty < n ? { tx, ty } : null;
  }

  /** 點擊判定：最前面的動物 → 玩具／糧食槽 → 建築地景（佔地格或圖案）→ 草地格 */
  hitTest(sx: number, sy: number): Hit {
    const p = this.toWorld(sx, sy), pad = 10;
    let best = { kind: 'none' } as Hit, bestZ = -Infinity;
    const test = (sprite: Sprite, tex: string | WS, scale: number, hit: Hit, pd = pad) => {
      if (!sprite.visible) return;
      const ws = typeof tex === 'string' ? this.am.worldSize(tex) : tex, ax = sprite.scale.x < 0 ? ws.w - ws.ax : ws.ax;
      const x0 = sprite.x - ax * scale - pd, y0 = sprite.y - ws.ay * scale - pd;
      if (p.x >= x0 && p.x <= x0 + ws.w * scale + pd * 2 && p.y >= y0 && p.y <= y0 + ws.h * scale + pd * 2 && sprite.zIndex > bestZ) { best = hit; bestZ = sprite.zIndex; }
    };
    for (const v of this.animals.values()) {
      if (v.a.mode === 'leave' || !v.view.visible) continue;
      if (v.sprite) { test(v.sprite, 'walk0', v.a.size, { kind: 'animal', id: v.a.id }); continue; }
      const r = v.rig!, w = r.half * v.a.size + pad, h = -r.top * v.a.size + pad, x = v.view.x, y = v.view.y;
      if (p.x >= x - w && p.x <= x + w && p.y >= y - h && p.y <= y + pad && v.view.zIndex > bestZ) { best = { kind: 'animal', id: v.a.id }; bestZ = v.view.zIndex; }
    }
    if (best.kind === 'animal') return best;
    for (const v of this.toys.values()) test(v.sprite, `toy_${v.t.k}`, 1, { kind: 'toy', id: v.t.id });
    test(this.trough, 'trough4', 1, { kind: 'trough' });
    if (best.kind !== 'none') return best;
    const t = this.tileAt(sx, sy);
    const onTile = t ? this.state.decorAtTile(t.tx, t.ty) : null;
    if (onTile) return { kind: 'decor', id: onTile.id };
    for (const v of this.decors.values()) if (!v.ground) test(v.sprite, v.ws, v.scale, { kind: 'decor', id: v.d.id }, 0);
    if (best.kind !== 'none') return best;
    return t ? { kind: 'tile', tx: t.tx, ty: t.ty } : { kind: 'none' };
  }

  get spriteCount() { return this.culling.total; }
  get particlesActive() { return this.pool.filter(p => p.s.visible).length; }
}
