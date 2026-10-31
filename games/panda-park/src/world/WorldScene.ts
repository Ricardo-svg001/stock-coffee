import { Container, Graphics, Sprite } from 'pixi.js';
import type { AssetManager } from '../assets/AssetManager';
import { GRASS_VARIANTS } from '../assets/catalog';
import { troughLevelIdx } from '../art/props';
import { DECOR } from '../game/items';
import { AnimalRig } from '../systems/AnimalRig';
import { AnimationSystem } from '../systems/AnimationSystem';
import { Cullable, CullingSystem } from '../systems/CullingSystem';
import { DepthSorter } from '../systems/DepthSorter';
import { isoX, isoY, screenToTile, SLAB_DEPTH, TILE_H, TILE_W } from './iso';
import { Animal, Decor, MAX_SIZE, Toy, TROUGH_TX, TROUGH_TY, WorldState } from './WorldState';

/** 熊貓用逐格動畫的 Sprite；其他動物用可愛風格的部位骨架 */
interface AnimalView { a: Animal; view: Container; sprite: Sprite | null; rig: AnimalRig | null; shadow: Sprite; bubble: Sprite; cull: Cullable; shadowCull: Cullable }
interface ToyView { t: Toy; sprite: Sprite; cull: Cullable }
interface Fish { s: Sprite; r: number; w: number; ph: number; wob: number }
interface DecorView { d: Decor; sprite: Sprite; cull: Cullable; ground: boolean; scale: number; jx: number; jy: number; extras: { s: Sprite; dx: number; dy: number; cull: Cullable }[]; fish: Fish[] }
interface PropView { s: Sprite; x: number; y: number; tx: number; ty: number; tex: string; cull: Cullable }
interface Particle { s: Sprite; vx: number; vy: number; life: number; max: number; kind: 'coin' | 'heart' | 'crumb' }

const POOL = 48;
const easeOutBack = (x: number) => { const c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2); };
const hash = (x: number, y: number) => { const h = Math.sin(x * 127.1 + y * 311.7) * 43758.5453; return h - Math.floor(h); };
const TREE_SCALE = [1, 1.12, 1.25];
/** 水面上的香蒲（相對池塘中心，Tile）與魚的數量 */
const WATER: Record<string, { cat: [number, number][]; fish: number; r: number }> = {
  pond: { cat: [[-1.05, -0.35], [0.85, 0.95]], fish: 3, r: 1.0 },
  bigpond: { cat: [[-1.55, -0.45], [-0.9, 1.45], [1.5, 0.65]], fish: 5, r: 1.4 },
};

/** 把世界座標依視角旋轉（0–3，每次 90°，繞地圖中心；n 是地圖邊長） */
export function rotate(x: number, y: number, r: number, n: number): [number, number] {
  switch (r & 3) {
    case 1: return [n - y, x];
    case 2: return [n - x, n - y];
    case 3: return [y, n - x];
    default: return [x, y];
  }
}

export type Hit = { kind: 'animal'; id: number } | { kind: 'toy'; id: number } | { kind: 'decor'; id: number } | { kind: 'trough' } | { kind: 'tile'; tx: number; ty: number } | { kind: 'none' };

/**
 * 世界場景：把 WorldState 同步成 PixiJS 顯示物件。
 * 圖層：地形 → 地面裝飾（池塘、石板路）→ 魚 → 影子與選取光圈 → 物件（依深度排序）→ 頭上的泡泡與特效。
 * 視角旋轉只重新擺放既有的 Sprite；買土地擴建時只補新的草地格與土層。
 */
export class WorldScene {
  readonly root = new Container();
  readonly terrain = new Container();
  readonly groundLayer = new Container();
  readonly fishLayer = new Container();
  readonly shadows = new Container();
  readonly objects = new Container();
  readonly overhead = new Container();
  readonly culling = new CullingSystem();
  readonly sorter: DepthSorter;
  readonly anim: AnimationSystem;
  /** 目前的視角（0–3） */
  rot = 0;
  /** 目前畫出來的地圖邊長 */
  size = 0;
  private inv: number;
  private base = new Graphics();
  private grass: { s: Sprite; tx: number; ty: number; cull: Cullable }[] = [];
  private edges: { s: Sprite; cull: Cullable }[] = [];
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

  constructor(private state: WorldState, private am: AssetManager, rot = 0) {
    this.rot = rot & 3;
    this.inv = 1 / am.scale;
    this.terrain.addChild(this.base);
    this.root.addChild(this.terrain, this.groundLayer, this.fishLayer, this.shadows, this.objects, this.overhead);
    this.sorter = new DepthSorter(this.objects);
    this.anim = new AnimationSystem(am);
    this.trough = this.sprite('trough3', this.objects);
    this.troughCull = { view: this.trough, x0: 0, y0: 0, x1: 0, y1: 0 }; this.culling.add(this.troughCull);
    this.ring = this.sprite('ring', this.shadows); this.ring.visible = false;
    for (let i = 0; i < POOL; i++) { const s = this.sprite('heart', this.overhead); s.visible = false; this.pool.push({ s, vx: 0, vy: 0, life: 0, max: 0, kind: 'heart' }); }
    this.syncLand();
    this.sync(0);
  }

  // ---------- 投影（含旋轉） ----------
  private n() { return this.state.size; }
  sx(x: number, y: number) { const [a, b] = rotate(x, y, this.rot, this.n()); return isoX(a, b); }
  sy(x: number, y: number) { const [a, b] = rotate(x, y, this.rot, this.n()); return isoY(a, b); }
  private depth(view: Container, x: number, y: number, offset = 0) { const [a, b] = rotate(x, y, this.rot, this.n()); this.sorter.set(view, a, b, offset); }
  /** 世界方向 → 畫面上往右（1）或往左（-1），0 表示正上下 */
  screenDir(dx: number, dy: number) { const [a, b] = rotate(dx, dy, this.rot, 0), s = a - b; return Math.abs(s) < 1e-3 ? 0 : s > 0 ? 1 : -1; }

  private sprite(tex: string, parent: Container): Sprite {
    const s = new Sprite(this.am.get(tex));
    s.scale.set(this.inv);
    parent.addChild(s);
    return s;
  }

  private setBounds(c: Cullable, tex: string, sx: number, sy: number, mirror = false, k = 1) {
    const ws = this.am.worldSize(tex), ax = mirror ? ws.w - ws.ax : ws.ax;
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
        this.culling.add(cull); this.grass.push({ s, tx, ty, cull });
      }
      // 島嶼前緣的土層：固定在畫面上的前兩條邊（旋轉後地形不變，所以不用跟著移動）
      for (const e of this.edges) { this.culling.remove(e.cull); e.s.destroy(); }
      this.edges = [];
      for (let i = 0; i < n; i++) for (const [edge, tx, ty] of [['edgeL', i, n - 1], ['edgeR', n - 1, i]] as const) {
        const cx = isoX(tx + 0.5, ty + 0.5), cy = isoY(tx + 0.5, ty + 0.5), s = this.sprite(edge, this.terrain);
        s.position.set(cx, cy);
        const cull: Cullable = { view: s, x0: 0, y0: 0, x1: 0, y1: 0 }; this.setBounds(cull, edge, cx, cy); this.culling.add(cull);
        this.edges.push({ s, cull });
      }
      // 草地底色：鋪在所有草地 Tile 下面，避免 Tile 接縫在深色天空前透出細線
      this.base.clear();
      this.base.poly([isoX(0, 0), isoY(0, 0) + 2, isoX(n, 0) - 2, isoY(n, 0), isoX(n, n), isoY(n, n) - 2, isoX(0, n) + 2, isoY(0, n)]).fill(0x78bd4f);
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
    for (const g of this.grass) {
      const cx = this.sx(g.tx + 0.5, g.ty + 0.5), cy = this.sy(g.tx + 0.5, g.ty + 0.5);
      g.s.position.set(cx, cy); this.setBounds(g.cull, 'grass0', cx, cy);
    }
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
    const x = this.sx(v.t.x, v.t.y), y = this.sy(v.t.x, v.t.y);
    v.sprite.position.set(x, y); this.depth(v.sprite, v.t.x, v.t.y); this.setBounds(v.cull, `toy_${v.t.k}`, x, y);
  }
  private decorCenter(d: Decor) { const k = DECOR[d.k]; return { x: d.x + k.fw / 2, y: d.y + k.fh / 2 }; }
  private layoutDecor(v: DecorView) {
    const c = this.decorCenter(v.d), wx = c.x + v.jx, wy = c.y + v.jy, x = this.sx(wx, wy), y = this.sy(wx, wy), m = !v.ground && this.rot % 2 === 1;
    v.sprite.position.set(x, y); v.sprite.scale.x = Math.abs(v.sprite.scale.x) * (m ? -1 : 1);
    if (!v.ground) this.depth(v.sprite, wx, wy);
    this.setBounds(v.cull, this.decorTex(v.d), x, y, m, v.scale);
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

  /** 換視角：只移動既有 Sprite */
  setRotation(r: number) {
    r &= 3; if (r === this.rot) return;
    this.rot = r; this.layout();
  }

  worldBounds() { const n = this.n(); return { x0: isoX(0, n), x1: isoX(n, 0), y0: isoY(0, 0) - 120, y1: isoY(n, n) + SLAB_DEPTH }; }
  center() { const n = this.n(); return { x: isoX(n / 2, n / 2), y: isoY(n / 2, n / 2) - TILE_H }; }
  /** 整座島（含高大的竹子與樹）在畫面上的範圍，給「看全島」的縮放用 */
  islandRect() { const n = this.n(); return { x0: isoX(0, n), x1: isoX(n, 0), y0: isoY(0, 0) - 300, y1: isoY(n, n) + SLAB_DEPTH }; }

  /** 畫面上的某個世界點（世界像素），換視角後應該在哪裡（旋轉時讓鏡頭對準同一個地方） */
  remap(px: number, py: number, from: number, to: number) {
    const n = this.n(), t = screenToTile(px, py), [wx, wy] = rotate(t.x, t.y, (4 - from) & 3, n), [a, b] = rotate(wx, wy, to, n);
    return { x: isoX(a, b), y: isoY(a, b) };
  }

  /** 動物、玩具或建築增減時，建立／移除對應的顯示物件 */
  private reconcile() {
    const st = this.state;
    const alive = new Set<number>();
    for (const a of st.animals) {
      alive.add(a.id);
      if (this.animals.has(a.id)) continue;
      const shadow = this.sprite('pandaShadow', this.shadows), bubble = this.sprite('bubble', this.overhead);
      let view: Container, sprite: Sprite | null = null, rig: AnimalRig | null = null;
      if (a.kind === 'panda') { sprite = this.sprite('sit0', this.objects); view = sprite; }
      else { rig = new AnimalRig(this.am, a.kind); view = rig.root; this.objects.addChild(view); }
      bubble.visible = false;
      const v: AnimalView = { a, view, sprite, rig, shadow, bubble, cull: { view, x0: 0, y0: 0, x1: 0, y1: 0 }, shadowCull: { view: shadow, x0: 0, y0: 0, x1: 0, y1: 0 } };
      this.culling.add(v.cull); this.culling.add(v.shadowCull);
      this.animals.set(a.id, v);
    }
    for (const [id, v] of this.animals) if (!alive.has(id)) {
      this.culling.remove(v.cull); this.culling.remove(v.shadowCull);
      if (v.rig) v.rig.destroy(); else v.sprite!.destroy();
      v.shadow.destroy(); v.bubble.destroy();   // 只移除顯示物件，貼圖仍在 Atlas 裡
      this.animals.delete(id);
      if (this.selected?.kind === 'animal' && this.selected.id === id) this.selected = null;
    }
    const toyAlive = new Set<number>();
    for (const t of st.toys) {
      toyAlive.add(t.id);
      if (this.toys.has(t.id)) continue;
      const sprite = this.sprite(`toy_${t.k}`, this.objects);
      const v: ToyView = { t, sprite, cull: { view: sprite, x0: 0, y0: 0, x1: 0, y1: 0 } };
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
      const k = DECOR[d.k], ground = !!k.ground, sprite = this.sprite(this.decorTex(d), ground ? this.groundLayer : this.objects);
      const scale = d.k === 'cherry' || d.k === 'maple' ? TREE_SCALE[d.v] ?? 1 : 1;
      // 竹子、石頭在格子裡稍微錯開，看起來比較自然
      const jit = d.k === 'bamboo' || d.k === 'rock' ? 0.22 : 0, jx = (hash(d.x, d.y) - 0.5) * 2 * jit, jy = (hash(d.y + 7, d.x + 3) - 0.5) * 2 * jit;
      const v: DecorView = { d, sprite, ground, scale, jx, jy, cull: { view: sprite, x0: 0, y0: 0, x1: 0, y1: 0 }, extras: [], fish: [] };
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

    for (const v of this.animals.values()) {
      const a = v.a, sx = this.sx(a.x, a.y), sy = this.sy(a.x, a.y);
      const appear = a.spawn < 1 ? Math.max(0.01, easeOutBack(a.spawn)) : 1, gone = a.mode === 'leave' ? 1 - a.leave : 1;
      const f = this.screenDir(a.dirX, a.dirY); if (f) a.facing = f as 1 | -1;
      let lift = 0, w: number, h: number;
      if (v.rig) {
        lift = v.rig.pose(a, this.time);
        const k = a.size * appear * gone;
        v.view.position.set(sx, sy - lift);
        v.view.scale.set(k * a.facing, k);
        w = v.rig.spec.half * v.rig.H * a.size; h = -v.rig.spec.top * v.rig.H * a.size;
      } else {
        const s = v.sprite!, tex = this.anim.frameFor(a); if (s.texture !== tex) s.texture = tex;
        const k = this.inv * a.size * appear * gone;
        s.position.set(sx, sy); s.scale.set(k * a.facing, k);
        const ws = this.am.worldSize('walk0'); w = ws.w / 2 * a.size; h = ws.h * a.size;
      }
      v.view.alpha = Math.min(1, a.spawn * 3) * gone;
      v.shadow.position.set(sx + 2, sy);
      const sh = (1 - Math.min(0.35, lift / 40)) * appear * gone * (v.rig ? Math.min(1, 0.45 + v.rig.spec.half * 0.9) : 1);
      v.shadow.scale.set(this.inv * sh);
      this.depth(v.view, a.x, a.y);
      const c = v.cull; c.x0 = sx - w - 8; c.x1 = sx + w + 8; c.y0 = sy - h - lift - 8; c.y1 = sy + 8;
      const s2 = v.shadowCull; s2.x0 = sx - TILE_W / 2; s2.x1 = sx + TILE_W / 2; s2.y0 = sy - TILE_H / 2; s2.y1 = sy + TILE_H / 2;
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
    }
    for (const v of this.decors.values()) {
      if (v.fish.length) this.swim(v);
      const target = this.inv * v.scale;
      if (v.d.pop >= 1 && v.sprite.scale.y === target) continue;
      const p = v.d.pop < 1 ? Math.max(0.01, easeOutBack(v.d.pop)) : 1, m = !v.ground && this.rot % 2 === 1 ? -1 : 1;
      v.sprite.scale.set(target * p * m, target * p);
    }
    // 選取光圈
    const sel = this.selected;
    let ringOn = false;
    if (sel?.kind === 'animal') { const v = this.animals.get(sel.id); if (v) { ringOn = true; this.ring.position.set(this.sx(v.a.x, v.a.y), this.sy(v.a.x, v.a.y)); this.ring.scale.set(this.inv * (v.a.kind === 'panda' ? 1 : 0.85)); } }
    else if (sel?.kind === 'toy') { const v = this.toys.get(sel.id); if (v) { ringOn = true; this.ring.position.set(v.sprite.x, v.sprite.y); this.ring.scale.set(this.inv * 0.9); } }
    else if (sel?.kind === 'decor') { const v = this.decors.get(sel.id); if (v) { const k = DECOR[v.d.k]; ringOn = true; this.ring.position.set(v.sprite.x, v.sprite.y); this.ring.scale.set(this.inv * 1.1 * Math.max(k.fw, k.fh)); } }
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
      const px = this.sx(x, y), py = this.sy(x, y), qx = this.sx(x + dx * 0.1, y + dy * 0.1), qy = this.sy(x + dx * 0.1, y + dy * 0.1);
      f.s.position.set(px, py);
      f.s.rotation = Math.atan2(qy - py, qx - px);
      f.s.scale.set(this.inv * (1 + Math.sin(t * 9 + f.ph) * 0.06), this.inv * 0.8);
      f.s.alpha = 0.55 + 0.4 * (0.5 + 0.5 * Math.sin(t * 0.6 + f.ph * 2));
    }
  }

  private headY(v: AnimalView) {
    if (v.rig) return -v.rig.spec.top * v.rig.H * v.a.size;
    return this.am.worldSize('walk0').h * v.a.size * (this.anim.isMoving(v.a) ? 0.62 : 0.88);
  }

  /** 消化邏輯層的一次性事件：金幣、愛心、碎屑（物件池，不建立新 Sprite） */
  private updateFx(dt: number) {
    const ev = this.state.fx;
    for (let i = 0; i < ev.length; i++) {
      const e = ev[i];
      if (e.kind === 'toast') continue;
      const p = this.pool.find(q => !q.s.visible); if (!p) break;
      const sx = this.sx(e.x, e.y), sy = this.sy(e.x, e.y);
      p.kind = e.kind; p.life = 0;
      p.s.texture = this.am.get(e.kind === 'coin' ? 'coin' : 'heart');
      p.s.tint = e.kind === 'crumb' ? 0x9cc45c : 0xffffff;
      p.s.position.set(sx + (Math.random() - 0.5) * 16, sy - (e.kind === 'crumb' ? 30 : 70));
      p.vx = e.kind === 'crumb' ? (Math.random() - 0.5) * 50 : (Math.random() - 0.5) * 14;
      p.vy = e.kind === 'crumb' ? -50 : -34;
      p.max = e.kind === 'coin' ? 1.3 : e.kind === 'crumb' ? 0.6 : 1.1;
      p.s.scale.set(this.inv * (e.kind === 'crumb' ? 0.35 : 1));
      p.s.visible = true;
    }
    for (const p of this.pool) {
      if (!p.s.visible) continue;
      p.life += dt;
      if (p.life >= p.max) { p.s.visible = false; continue; }
      if (p.kind === 'crumb') p.vy += 260 * dt;
      p.s.x += p.vx * dt; p.s.y += p.vy * dt;
      p.s.alpha = Math.min(1, (1 - p.life / p.max) * 2);
    }
  }

  /** 螢幕座標 → 世界座標（世界像素） */
  toWorld(sx: number, sy: number) {
    const w = this.root.parent!;
    return { x: (sx - w.x) / w.scale.x, y: (sy - w.y) / w.scale.y };
  }
  /** 動物頭頂在螢幕上的位置（給對話泡泡用） */
  headOnScreen(id: number): { x: number; y: number } | null {
    const v = this.animals.get(id); if (!v) return null;
    const w = this.root.parent!, lift = v.rig ? v.rig.lift : 0;
    const x = this.sx(v.a.x, v.a.y), y = this.sy(v.a.x, v.a.y) - this.headY(v) - lift;
    return { x: x * w.scale.x + w.x, y: y * w.scale.y + w.y };
  }
  /** 世界 Tile 座標 → 螢幕座標（測試與提示用） */
  tileOnScreen(x: number, y: number) {
    const w = this.root.parent!;
    return { x: this.sx(x, y) * w.scale.x + w.x, y: this.sy(x, y) * w.scale.y + w.y };
  }

  /** 螢幕座標下的地圖格（世界 Tile），不在島上回傳 null */
  tileAt(sx: number, sy: number) {
    const n = this.n(), p = this.toWorld(sx, sy), t = screenToTile(p.x, p.y), [wx, wy] = rotate(t.x, t.y, (4 - this.rot) & 3, n);
    const tx = Math.floor(wx), ty = Math.floor(wy);
    return tx >= 0 && ty >= 0 && tx < n && ty < n ? { tx, ty } : null;
  }

  /** 點擊判定：最前面的動物 → 玩具／糧食槽 → 建築地景（佔地格或圖案）→ 草地格 */
  hitTest(sx: number, sy: number): Hit {
    const p = this.toWorld(sx, sy), pad = 10;
    let best = { kind: 'none' } as Hit, bestZ = -Infinity;
    const test = (sprite: Sprite, tex: string, scale: number, hit: Hit, pd = pad) => {
      if (!sprite.visible) return;
      const ws = this.am.worldSize(tex), ax = sprite.scale.x < 0 ? ws.w - ws.ax : ws.ax;
      const x0 = sprite.x - ax * scale - pd, y0 = sprite.y - ws.ay * scale - pd;
      if (p.x >= x0 && p.x <= x0 + ws.w * scale + pd * 2 && p.y >= y0 && p.y <= y0 + ws.h * scale + pd * 2 && sprite.zIndex > bestZ) { best = hit; bestZ = sprite.zIndex; }
    };
    for (const v of this.animals.values()) {
      if (v.a.mode === 'leave' || !v.view.visible) continue;
      if (v.sprite) { test(v.sprite, 'walk0', v.a.size, { kind: 'animal', id: v.a.id }); continue; }
      const r = v.rig!, w = r.spec.half * r.H * v.a.size + pad, h = -r.spec.top * r.H * v.a.size + pad, x = v.view.x, y = v.view.y;
      if (p.x >= x - w && p.x <= x + w && p.y >= y - h && p.y <= y + pad && v.view.zIndex > bestZ) { best = { kind: 'animal', id: v.a.id }; bestZ = v.view.zIndex; }
    }
    if (best.kind === 'animal') return best;
    for (const v of this.toys.values()) test(v.sprite, `toy_${v.t.k}`, 1, { kind: 'toy', id: v.t.id });
    test(this.trough, 'trough4', 1, { kind: 'trough' });
    if (best.kind !== 'none') return best;
    const t = this.tileAt(sx, sy);
    const onTile = t ? this.state.decorAtTile(t.tx, t.ty) : null;
    if (onTile) return { kind: 'decor', id: onTile.id };
    for (const v of this.decors.values()) if (!v.ground) test(v.sprite, this.decorTex(v.d), v.scale, { kind: 'decor', id: v.d.id }, 0);
    if (best.kind !== 'none') return best;
    return t ? { kind: 'tile', tx: t.tx, ty: t.ty } : { kind: 'none' };
  }

  get spriteCount() { return this.culling.total; }
  get particlesActive() { return this.pool.filter(p => p.s.visible).length; }
}
