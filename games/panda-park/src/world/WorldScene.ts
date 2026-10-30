import { Container, Graphics, Sprite } from 'pixi.js';
import type { AssetManager } from '../assets/AssetManager';
import { GRASS_VARIANTS } from '../assets/catalog';
import { troughLevelIdx } from '../art/props';
import { ANIMAL, DECOR } from '../game/items';
import { AnimationSystem } from '../systems/AnimationSystem';
import { Cullable, CullingSystem } from '../systems/CullingSystem';
import { DepthSorter } from '../systems/DepthSorter';
import { isoX, isoY, screenToTile, SLAB_DEPTH, TILE_H, TILE_W } from './iso';
import { Animal, Decor, MAP_H, MAP_W, Toy, TROUGH_TX, TROUGH_TY, WorldState } from './WorldState';

interface AnimalView { a: Animal; sprite: Sprite; shadow: Sprite; bubble: Sprite; cull: Cullable; shadowCull: Cullable }
interface ToyView { t: Toy; sprite: Sprite; cull: Cullable }
interface DecorView { d: Decor; sprite: Sprite; cull: Cullable; ground: boolean }
interface Placed { sprite: Sprite; tex: string; x: number; y: number; offset: number; cull: Cullable; sort: boolean; mirror: boolean; scale: number }
interface Particle { s: Sprite; vx: number; vy: number; life: number; max: number; kind: 'coin' | 'heart' | 'crumb' }

const POOL = 48;
const N = MAP_W;   // 地圖是正方形，旋轉 90° 後大小不變
const easeOutBack = (x: number) => { const c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2); };

/** 把世界座標依視角旋轉（0–3，每次 90°，繞地圖中心） */
export function rotate(x: number, y: number, r: number): [number, number] {
  switch (r & 3) {
    case 1: return [N - y, x];
    case 2: return [N - x, N - y];
    case 3: return [y, N - x];
    default: return [x, y];
  }
}

export type Hit = { kind: 'animal'; id: number } | { kind: 'toy'; id: number } | { kind: 'decor'; id: number } | { kind: 'trough' } | { kind: 'tile'; tx: number; ty: number } | { kind: 'none' };

/**
 * 世界場景：把 WorldState 同步成 PixiJS 顯示物件。
 * 圖層：地形 → 地面裝飾（池塘、石板路）→ 影子與選取光圈 → 物件（依深度排序）→ 頭上的泡泡與特效。
 * 視角旋轉只重新擺放既有的 Sprite（位置、深度、裁切外框），不重建場景也不重畫貼圖。
 */
export class WorldScene {
  readonly root = new Container();
  readonly terrain = new Container();
  readonly groundLayer = new Container();
  readonly shadows = new Container();
  readonly objects = new Container();
  readonly overhead = new Container();
  readonly culling = new CullingSystem();
  readonly sorter: DepthSorter;
  readonly anim: AnimationSystem;
  /** 目前的視角（0–3） */
  rot = 0;
  private inv: number;
  private grass: { s: Sprite; tx: number; ty: number; cull: Cullable }[] = [];
  private placed: Placed[] = [];
  private animals = new Map<number, AnimalView>();
  private toys = new Map<number, ToyView>();
  private decors = new Map<number, DecorView>();
  private trough: Placed;
  private ring: Sprite;
  private pool: Particle[] = [];
  private version = -1;
  private time = 0;
  selected: { kind: 'animal' | 'toy' | 'decor'; id: number } | null = null;

  constructor(private state: WorldState, private am: AssetManager, rot = 0) {
    this.rot = rot & 3;
    this.inv = 1 / am.scale;
    this.root.addChild(this.terrain, this.groundLayer, this.shadows, this.objects, this.overhead);
    this.sorter = new DepthSorter(this.objects);
    this.anim = new AnimationSystem(am);
    this.buildTerrain();
    for (const g of state.ground) this.place(g.tex, this.groundLayer, g.x, g.y, 0, false, false);
    for (const p of state.props) this.place(p.tex, this.objects, p.x, p.y, p.depthOffset, true, false, p.tex, p.scale ?? 1);
    this.trough = this.place('trough3', this.objects, TROUGH_TX + 0.5, TROUGH_TY + 0.5, 0, true, false, 'trough4');
    this.ring = this.sprite('ring', this.shadows); this.ring.visible = false;
    for (let i = 0; i < POOL; i++) { const s = this.sprite('heart', this.overhead); s.visible = false; this.pool.push({ s, vx: 0, vy: 0, life: 0, max: 0, kind: 'heart' }); }
    this.layout();
    this.sync(0);
  }

  // ---------- 投影（含旋轉） ----------
  sx(x: number, y: number) { const [a, b] = rotate(x, y, this.rot); return isoX(a, b); }
  sy(x: number, y: number) { const [a, b] = rotate(x, y, this.rot); return isoY(a, b); }
  private depth(view: Container, x: number, y: number, offset = 0) { const [a, b] = rotate(x, y, this.rot); this.sorter.set(view, a, b, offset); }
  /** 世界方向 → 畫面上往右（1）或往左（-1），0 表示正上下 */
  screenDir(dx: number, dy: number) { const [a, b] = rotate(dx, dy, this.rot), [o0, o1] = rotate(0, 0, this.rot), s = (a - o0) - (b - o1); return Math.abs(s) < 1e-3 ? 0 : s > 0 ? 1 : -1; }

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

  private place(tex: string, parent: Container, x: number, y: number, offset: number, sort: boolean, mirror: boolean, boundsTex = tex, scale = 1): Placed {
    const sprite = this.sprite(tex, parent), cull: Cullable = { view: sprite, x0: 0, y0: 0, x1: 0, y1: 0 };
    sprite.scale.set(this.inv * scale);
    const p: Placed = { sprite, tex: boundsTex, x, y, offset, cull, sort, mirror, scale };
    this.culling.add(cull); this.placed.push(p);
    return p;
  }

  private buildTerrain() {
    // 草地底色：鋪在所有草地 Tile 下面，避免 Tile 接縫在深色天空（夜晚、雷雨）前透出細線
    const base = new Graphics();
    base.poly([isoX(0, 0), isoY(0, 0) + 2, isoX(N, 0) - 2, isoY(N, 0), isoX(N, N), isoY(N, N) - 2, isoX(0, N) + 2, isoY(0, N)]).fill(0x78bd4f);
    this.terrain.addChild(base);
    for (let ty = 0; ty < MAP_H; ty++) for (let tx = 0; tx < MAP_W; tx++) {
      const v = ((tx * 7 + ty * 13 + ((tx * ty) % 5)) % GRASS_VARIANTS + GRASS_VARIANTS) % GRASS_VARIANTS;
      const s = this.sprite(`grass${v}`, this.terrain), cull: Cullable = { view: s, x0: 0, y0: 0, x1: 0, y1: 0 };
      this.culling.add(cull); this.grass.push({ s, tx, ty, cull });
    }
    // 島嶼前緣的土層：固定在畫面上的前兩條邊（旋轉後地形本身不變，所以不用跟著移動）
    for (let i = 0; i < N; i++) for (const [edge, tx, ty] of [['edgeL', i, N - 1], ['edgeR', N - 1, i]] as const) {
      const cx = isoX(tx + 0.5, ty + 0.5), cy = isoY(tx + 0.5, ty + 0.5), e = this.sprite(edge, this.terrain);
      e.position.set(cx, cy);
      const cull: Cullable = { view: e, x0: 0, y0: 0, x1: 0, y1: 0 }; this.setBounds(cull, edge, cx, cy); this.culling.add(cull);
    }
  }

  /** 依目前視角擺放所有靜態物件（開場與旋轉時呼叫） */
  private layout() {
    for (const g of this.grass) {
      const cx = this.sx(g.tx + 0.5, g.ty + 0.5), cy = this.sy(g.tx + 0.5, g.ty + 0.5);
      g.s.position.set(cx, cy); this.setBounds(g.cull, 'grass0', cx, cy);
    }
    for (const p of this.placed) this.layoutPlaced(p);
    for (const v of this.toys.values()) this.layoutToy(v);
    for (const v of this.decors.values()) this.layoutDecor(v);
  }
  private layoutPlaced(p: Placed) {
    const x = this.sx(p.x, p.y), y = this.sy(p.x, p.y), m = p.mirror && this.rot % 2 === 1;
    p.sprite.position.set(x, y); p.sprite.scale.x = Math.abs(p.sprite.scale.x) * (m ? -1 : 1);
    if (p.sort) this.depth(p.sprite, p.x, p.y, p.offset);
    this.setBounds(p.cull, p.tex, x, y, m, p.scale);
  }
  private layoutToy(v: ToyView) {
    const x = this.sx(v.t.x, v.t.y), y = this.sy(v.t.x, v.t.y);
    v.sprite.position.set(x, y); this.depth(v.sprite, v.t.x, v.t.y); this.setBounds(v.cull, `toy_${v.t.k}`, x, y);
  }
  private decorCenter(d: Decor) { const k = DECOR[d.k]; return { x: d.x + k.fw / 2, y: d.y + k.fh / 2 }; }
  private layoutDecor(v: DecorView) {
    const c = this.decorCenter(v.d), x = this.sx(c.x, c.y), y = this.sy(c.x, c.y), m = !v.ground && this.rot % 2 === 1;
    v.sprite.position.set(x, y); v.sprite.scale.x = Math.abs(v.sprite.scale.x) * (m ? -1 : 1);
    if (!v.ground) this.depth(v.sprite, c.x, c.y);
    this.setBounds(v.cull, this.decorTex(v.d.k), x, y, m);
  }
  private decorTex(k: string) { return k === 'bamboo' ? 'bamboo1' : `decor_${k}`; }

  /** 換視角：只移動既有 Sprite */
  setRotation(r: number) {
    r &= 3; if (r === this.rot) return;
    this.rot = r; this.layout();
  }

  worldBounds() { return { x0: isoX(0, MAP_H), x1: isoX(MAP_W, 0), y0: isoY(0, 0) - 120, y1: isoY(MAP_W, MAP_H) + SLAB_DEPTH }; }
  center() { return { x: isoX(MAP_W / 2, MAP_H / 2), y: isoY(MAP_W / 2, MAP_H / 2) - TILE_H }; }
  /** 整座島（含高大的竹子與樹）在畫面上的範圍，給「看全島」的縮放用 */
  islandRect() { return { x0: isoX(0, MAP_H), x1: isoX(MAP_W, 0), y0: isoY(0, 0) - 300, y1: isoY(MAP_W, MAP_H) + SLAB_DEPTH }; }

  /** 畫面上的某個世界點（世界像素），換視角後應該在哪裡（旋轉時讓鏡頭對準同一個地方） */
  remap(px: number, py: number, from: number, to: number) {
    const t = screenToTile(px, py), [wx, wy] = rotate(t.x, t.y, (4 - from) & 3), [a, b] = rotate(wx, wy, to);
    return { x: isoX(a, b), y: isoY(a, b) };
  }

  /** 動物、玩具或建築增減時，建立／移除對應的 Sprite */
  private reconcile() {
    const st = this.state;
    const alive = new Set<number>();
    for (const a of st.animals) {
      alive.add(a.id);
      if (this.animals.has(a.id)) continue;
      const tex = a.kind === 'panda' ? 'sit0' : `animal_${a.kind}`;
      const shadow = this.sprite('pandaShadow', this.shadows), sprite = this.sprite(tex, this.objects), bubble = this.sprite('bubble', this.overhead);
      bubble.visible = false;
      const v: AnimalView = { a, sprite, shadow, bubble, cull: { view: sprite, x0: 0, y0: 0, x1: 0, y1: 0 }, shadowCull: { view: shadow, x0: 0, y0: 0, x1: 0, y1: 0 } };
      this.culling.add(v.cull); this.culling.add(v.shadowCull);
      this.animals.set(a.id, v);
    }
    for (const [id, v] of this.animals) if (!alive.has(id)) {
      this.culling.remove(v.cull); this.culling.remove(v.shadowCull);
      v.sprite.destroy(); v.shadow.destroy(); v.bubble.destroy();   // 只移除顯示物件，貼圖仍在 Atlas 裡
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
      const ground = !!DECOR[d.k].ground, sprite = this.sprite(this.decorTex(d.k), ground ? this.groundLayer : this.objects);
      const v: DecorView = { d, sprite, ground, cull: { view: sprite, x0: 0, y0: 0, x1: 0, y1: 0 } };
      this.layoutDecor(v); this.culling.add(v.cull); this.decors.set(d.id, v);
    }
    for (const [id, v] of this.decors) if (!decAlive.has(id)) {
      this.culling.remove(v.cull); v.sprite.destroy(); this.decors.delete(id);
      if (this.selected?.kind === 'decor' && this.selected.id === id) this.selected = null;
    }
    this.version = st.version;
  }

  /** 每幀：同步位置、動畫、特效（不配置新物件；只有動物、玩具、建築增減時才建立 Sprite） */
  sync(dt: number) {
    const st = this.state;
    this.time += dt;
    if (st.version !== this.version) this.reconcile();
    const lv = troughLevelIdx(st.trough);
    const tt = this.am.get(`trough${lv}`); if (this.trough.sprite.texture !== tt) this.trough.sprite.texture = tt;

    for (const v of this.animals.values()) {
      const a = v.a, kind = ANIMAL[a.kind], sx = this.sx(a.x, a.y), sy = this.sy(a.x, a.y);
      const tex = this.anim.frameFor(a); if (v.sprite.texture !== tex) v.sprite.texture = tex;
      const pose = this.anim.pose(a);
      const appear = a.spawn < 1 ? Math.max(0.01, easeOutBack(a.spawn)) : 1, gone = a.mode === 'leave' ? 1 - a.leave : 1;
      const k = this.inv * a.size * appear * gone;
      const f = this.screenDir(a.dirX, a.dirY); if (f) a.facing = f as 1 | -1;
      const flip = kind.faceLeft ? -a.facing : a.facing;
      v.sprite.position.set(sx, sy - pose.lift);
      v.sprite.scale.set(k * flip, k * pose.squash);
      v.sprite.rotation = pose.rot;
      v.sprite.alpha = Math.min(1, a.spawn * 3) * gone;
      v.shadow.position.set(sx + 2, sy);
      const sh = (1 - Math.min(0.35, pose.lift / 40)) * appear * gone * (a.kind === 'panda' ? 1 : 0.75);
      v.shadow.scale.set(this.inv * sh);
      this.depth(v.sprite, a.x, a.y);
      const ws = this.am.worldSize(a.kind === 'panda' ? 'walk0' : `animal_${a.kind}`), c = v.cull;
      c.x0 = sx - ws.w; c.x1 = sx + ws.w; c.y0 = sy - ws.h - pose.lift; c.y1 = sy + 8;
      const s2 = v.shadowCull; s2.x0 = sx - TILE_W / 2; s2.x1 = sx + TILE_W / 2; s2.y0 = sy - TILE_H / 2; s2.y1 = sy + TILE_H / 2;
      // 肚子餓泡泡（吃飯中、說話中不顯示）
      const hungry = a.sat < 50 && a.mode !== 'eat' && a.mode !== 'leave' && a.spawn >= 1 && !a.talk;
      v.bubble.visible = hungry;
      if (hungry) {
        const bt = this.am.get(a.sat < 20 ? 'bubbleCrit' : 'bubble'); if (v.bubble.texture !== bt) v.bubble.texture = bt;
        const head = this.headY(a, ws.h), bob = Math.sin(this.time * 4 + a.id) * 2 * (a.sat < 20 ? 1.6 : 1);
        v.bubble.position.set(sx, sy - head - 6 + bob);
      }
    }
    for (const v of this.toys.values()) {
      const p = v.t.pop < 1 ? easeOutBack(v.t.pop) : 1;
      v.sprite.scale.set(this.inv * Math.max(0.01, p));
    }
    for (const v of this.decors.values()) {
      if (v.d.pop >= 1 && v.sprite.scale.y === this.inv) continue;
      const p = v.d.pop < 1 ? Math.max(0.01, easeOutBack(v.d.pop)) : 1, m = !v.ground && this.rot % 2 === 1 ? -1 : 1;
      v.sprite.scale.set(this.inv * p * m, this.inv * p);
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

  private headY(a: Animal, h: number) { return h * a.size * (a.kind === 'panda' ? (this.anim.isMoving(a) ? 0.62 : 0.88) : 0.95); }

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
    const w = this.root.parent!, ws = this.am.worldSize(v.a.kind === 'panda' ? 'walk0' : `animal_${v.a.kind}`);
    const x = this.sx(v.a.x, v.a.y), y = this.sy(v.a.x, v.a.y) - this.headY(v.a, ws.h) - this.anim.pose(v.a).lift;
    return { x: x * w.scale.x + w.x, y: y * w.scale.y + w.y };
  }
  /** 世界 Tile 座標 → 螢幕座標（測試與提示用） */
  tileOnScreen(x: number, y: number) {
    const w = this.root.parent!;
    return { x: this.sx(x, y) * w.scale.x + w.x, y: this.sy(x, y) * w.scale.y + w.y };
  }

  /** 螢幕座標下的地圖格（世界 Tile），不在島上回傳 null */
  tileAt(sx: number, sy: number) {
    const p = this.toWorld(sx, sy), t = screenToTile(p.x, p.y), [wx, wy] = rotate(t.x, t.y, (4 - this.rot) & 3);
    const tx = Math.floor(wx), ty = Math.floor(wy);
    return tx >= 0 && ty >= 0 && tx < MAP_W && ty < MAP_H ? { tx, ty } : null;
  }

  /** 點擊判定：最前面的動物 → 玩具／建築 → 糧食槽 → 地面（石板路、池塘）→ 草地格 */
  hitTest(sx: number, sy: number): Hit {
    const p = this.toWorld(sx, sy), pad = 10;
    let best = { kind: 'none' } as Hit, bestZ = -Infinity;
    const test = (sprite: Sprite, tex: string, scale: number, hit: Hit, pd = pad) => {
      if (!sprite.visible) return;
      const ws = this.am.worldSize(tex), ax = sprite.scale.x < 0 ? ws.w - ws.ax : ws.ax;
      const x0 = sprite.x - ax * scale - pd, y0 = sprite.y - ws.ay * scale - pd;
      if (p.x >= x0 && p.x <= x0 + ws.w * scale + pd * 2 && p.y >= y0 && p.y <= y0 + ws.h * scale + pd * 2 && sprite.zIndex > bestZ) { best = hit; bestZ = sprite.zIndex; }
    };
    for (const v of this.animals.values()) if (v.a.mode !== 'leave') test(v.sprite, v.a.kind === 'panda' ? 'walk0' : `animal_${v.a.kind}`, v.a.size, { kind: 'animal', id: v.a.id });
    if (best.kind === 'animal') return best;
    for (const v of this.toys.values()) test(v.sprite, `toy_${v.t.k}`, 1, { kind: 'toy', id: v.t.id });
    test(this.trough.sprite, 'trough4', 1, { kind: 'trough' });
    if (best.kind !== 'none') return best;
    const t = screenToTile(p.x, p.y), [wx, wy] = rotate(t.x, t.y, (4 - this.rot) & 3), tx = Math.floor(wx), ty = Math.floor(wy);
    // 建築：點在佔地格上，或點在建築圖案（屋頂）上
    const onTile = this.state.decorAtTile(tx, ty);
    if (onTile) return { kind: 'decor', id: onTile.id };
    for (const v of this.decors.values()) if (!v.ground) test(v.sprite, this.decorTex(v.d.k), 1, { kind: 'decor', id: v.d.id }, 0);
    if (best.kind !== 'none') return best;
    if (tx >= 0 && ty >= 0 && tx < MAP_W && ty < MAP_H) return { kind: 'tile', tx, ty };
    return { kind: 'none' };
  }

  get spriteCount() { return this.culling.total; }
  get particlesActive() { return this.pool.filter(p => p.s.visible).length; }
}
