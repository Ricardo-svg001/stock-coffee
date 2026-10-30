import { Container, Sprite } from 'pixi.js';
import type { AssetManager } from '../assets/AssetManager';
import { GRASS_VARIANTS } from '../assets/catalog';
import { troughLevelIdx } from '../art/props';
import { ANIMAL } from '../game/items';
import { AnimationSystem } from '../systems/AnimationSystem';
import { Cullable, CullingSystem } from '../systems/CullingSystem';
import { DepthSorter } from '../systems/DepthSorter';
import { isoX, isoY, screenToTile, SLAB_DEPTH, TILE_H, TILE_W } from './iso';
import { Animal, MAP_H, MAP_W, Toy, TROUGH_TX, TROUGH_TY, WorldState } from './WorldState';

interface AnimalView { a: Animal; sprite: Sprite; shadow: Sprite; bubble: Sprite; cull: Cullable; shadowCull: Cullable }
interface ToyView { t: Toy; sprite: Sprite; cull: Cullable }
interface Particle { s: Sprite; vx: number; vy: number; life: number; max: number; kind: 'coin' | 'heart' | 'crumb' }

const POOL = 48;
const easeOutBack = (x: number) => { const c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2); };

export type Hit = { kind: 'animal'; id: number } | { kind: 'toy'; id: number } | { kind: 'trough' } | { kind: 'tile'; tx: number; ty: number } | { kind: 'none' };

/**
 * 世界場景：把 WorldState 同步成 PixiJS 顯示物件。
 * 圖層：地形 → 影子與選取光圈 → 物件（依深度排序）→ 頭上的泡泡與特效。
 * 動物與玩具只在增減時建立／移除 Sprite；每幀只更新位置、貼圖與可見性。特效用固定大小的物件池。
 */
export class WorldScene {
  readonly root = new Container();
  readonly terrain = new Container();
  readonly shadows = new Container();
  readonly objects = new Container();
  readonly overhead = new Container();
  readonly culling = new CullingSystem();
  readonly sorter: DepthSorter;
  readonly anim: AnimationSystem;
  private inv: number;
  private animals = new Map<number, AnimalView>();
  private toys = new Map<number, ToyView>();
  private trough: Sprite;
  private ring: Sprite;
  private pool: Particle[] = [];
  private version = -1;
  private time = 0;
  selected: { kind: 'animal' | 'toy'; id: number } | null = null;

  constructor(private state: WorldState, private am: AssetManager) {
    this.inv = 1 / am.scale;
    this.root.addChild(this.terrain, this.shadows, this.objects, this.overhead);
    this.sorter = new DepthSorter(this.objects);
    this.anim = new AnimationSystem(am);
    this.buildTerrain();
    this.buildProps();
    this.trough = this.sprite('trough3', this.objects);
    const tx = isoX(TROUGH_TX + 0.5, TROUGH_TY + 0.5), ty = isoY(TROUGH_TX + 0.5, TROUGH_TY + 0.5);
    this.trough.position.set(tx, ty);
    this.sorter.set(this.trough, TROUGH_TX + 0.5, TROUGH_TY + 0.5);
    this.culling.add({ view: this.trough, ...this.boundsOf('trough4', tx, ty) });
    this.ring = this.sprite('ring', this.shadows); this.ring.visible = false;
    for (let i = 0; i < POOL; i++) { const s = this.sprite('heart', this.overhead); s.visible = false; this.pool.push({ s, vx: 0, vy: 0, life: 0, max: 0, kind: 'heart' }); }
    this.sync(0);
  }

  private sprite(tex: string, parent: Container): Sprite {
    const s = new Sprite(this.am.get(tex));
    s.scale.set(this.inv);
    parent.addChild(s);
    return s;
  }

  private boundsOf(tex: string, sx: number, sy: number) {
    const ws = this.am.worldSize(tex);
    return { x0: sx - ws.ax, y0: sy - ws.ay, x1: sx - ws.ax + ws.w, y1: sy - ws.ay + ws.h };
  }

  private buildTerrain() {
    for (let ty = 0; ty < MAP_H; ty++) for (let tx = 0; tx < MAP_W; tx++) {
      const cx = isoX(tx + 0.5, ty + 0.5), cy = isoY(tx + 0.5, ty + 0.5);
      const v = ((tx * 7 + ty * 13 + ((tx * ty) % 5)) % GRASS_VARIANTS + GRASS_VARIANTS) % GRASS_VARIANTS;
      const tex = `grass${v}`, s = this.sprite(tex, this.terrain);
      s.position.set(cx, cy);
      this.culling.add({ view: s, ...this.boundsOf(tex, cx, cy) });
      for (const [edge, on] of [['edgeL', ty === MAP_H - 1], ['edgeR', tx === MAP_W - 1]] as const) {
        if (!on) continue;
        const e = this.sprite(edge, this.terrain);
        e.position.set(cx, cy);
        this.culling.add({ view: e, ...this.boundsOf(edge, cx, cy) });
      }
    }
  }

  private buildProps() {
    for (const p of this.state.props) {
      const s = this.sprite(p.tex, this.objects), sx = isoX(p.x, p.y), sy = isoY(p.x, p.y);
      s.position.set(sx, sy);
      this.sorter.set(s, p.x, p.y, p.depthOffset);
      this.culling.add({ view: s, ...this.boundsOf(p.tex, sx, sy) });
    }
  }

  worldBounds() { return { x0: isoX(0, MAP_H), x1: isoX(MAP_W, 0), y0: isoY(0, 0) - 120, y1: isoY(MAP_W, MAP_H) + SLAB_DEPTH }; }
  center() { return { x: isoX(MAP_W / 2, MAP_H / 2), y: isoY(MAP_W / 2, MAP_H / 2) - TILE_H }; }

  /** 動物或玩具增減時，建立／移除對應的 Sprite */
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
      const tex = `toy_${t.k}`, sprite = this.sprite(tex, this.objects), sx = isoX(t.x, t.y), sy = isoY(t.x, t.y);
      sprite.position.set(sx, sy);
      this.sorter.set(sprite, t.x, t.y);
      const v: ToyView = { t, sprite, cull: { view: sprite, ...this.boundsOf(tex, sx, sy) } };
      this.culling.add(v.cull);
      this.toys.set(t.id, v);
    }
    for (const [id, v] of this.toys) if (!toyAlive.has(id)) {
      this.culling.remove(v.cull); v.sprite.destroy(); this.toys.delete(id);
      if (this.selected?.kind === 'toy' && this.selected.id === id) this.selected = null;
    }
    this.version = st.version;
  }

  /** 每幀：同步位置、動畫、特效（不配置新物件；只有動物或玩具增減時才建立 Sprite） */
  sync(dt: number) {
    const st = this.state;
    this.time += dt;
    if (st.version !== this.version) this.reconcile();
    const lv = troughLevelIdx(st.trough);
    const tt = this.am.get(`trough${lv}`); if (this.trough.texture !== tt) this.trough.texture = tt;

    for (const v of this.animals.values()) {
      const a = v.a, kind = ANIMAL[a.kind], sx = isoX(a.x, a.y), sy = isoY(a.x, a.y);
      const tex = this.anim.frameFor(a); if (v.sprite.texture !== tex) v.sprite.texture = tex;
      const pose = this.anim.pose(a);
      const appear = a.spawn < 1 ? Math.max(0.01, easeOutBack(a.spawn)) : 1, gone = a.mode === 'leave' ? 1 - a.leave : 1;
      const k = this.inv * a.size * appear * gone;
      const flip = kind.faceLeft ? -a.facing : a.facing;
      v.sprite.position.set(sx, sy - pose.lift);
      v.sprite.scale.set(k * flip, k * pose.squash);
      v.sprite.rotation = pose.rot;
      v.sprite.alpha = Math.min(1, a.spawn * 3) * gone;
      v.shadow.position.set(sx + 2, sy);
      const sh = (1 - Math.min(0.35, pose.lift / 40)) * appear * gone * (a.kind === 'panda' ? 1 : 0.75);
      v.shadow.scale.set(this.inv * sh);
      this.sorter.set(v.sprite, a.x, a.y);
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
    // 選取光圈
    const sel = this.selected;
    let ringOn = false;
    if (sel?.kind === 'animal') { const v = this.animals.get(sel.id); if (v) { ringOn = true; this.ring.position.set(isoX(v.a.x, v.a.y), isoY(v.a.x, v.a.y)); this.ring.scale.set(this.inv * (v.a.kind === 'panda' ? 1 : 0.85)); } }
    else if (sel?.kind === 'toy') { const v = this.toys.get(sel.id); if (v) { ringOn = true; this.ring.position.set(v.sprite.x, v.sprite.y); this.ring.scale.set(this.inv * 0.9); } }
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
      const sx = isoX(e.x, e.y), sy = isoY(e.x, e.y);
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
    const x = isoX(v.a.x, v.a.y), y = isoY(v.a.x, v.a.y) - this.headY(v.a, ws.h) - this.anim.pose(v.a).lift;
    return { x: x * w.scale.x + w.x, y: y * w.scale.y + w.y };
  }

  /** 點擊判定：最前面的動物 → 玩具 → 糧食槽 → 草地格 */
  hitTest(sx: number, sy: number): Hit {
    const p = this.toWorld(sx, sy), pad = 10;
    let best = { kind: 'none' } as Hit, bestZ = -Infinity;
    const test = (sprite: Sprite, tex: string, scale: number, hit: Hit) => {
      if (!sprite.visible) return;
      const ws = this.am.worldSize(tex), x0 = sprite.x - ws.ax * scale - pad, y0 = sprite.y - ws.ay * scale - pad;
      if (p.x >= x0 && p.x <= x0 + ws.w * scale + pad * 2 && p.y >= y0 && p.y <= y0 + ws.h * scale + pad * 2 && sprite.zIndex > bestZ) { best = hit; bestZ = sprite.zIndex; }
    };
    for (const v of this.animals.values()) if (v.a.mode !== 'leave') test(v.sprite, v.a.kind === 'panda' ? 'walk0' : `animal_${v.a.kind}`, v.a.size, { kind: 'animal', id: v.a.id });
    if (best.kind === 'animal') return best;
    for (const v of this.toys.values()) test(v.sprite, `toy_${v.t.k}`, 1, { kind: 'toy', id: v.t.id });
    test(this.trough, 'trough4', 1, { kind: 'trough' });
    if (best.kind !== 'none') return best;
    const t = screenToTile(p.x, p.y), tx = Math.floor(t.x), ty = Math.floor(t.y);
    if (tx >= 0 && ty >= 0 && tx < MAP_W && ty < MAP_H) return { kind: 'tile', tx, ty };
    return { kind: 'none' };
  }

  get spriteCount() { return this.culling.total; }
  get particlesActive() { return this.pool.filter(p => p.s.visible).length; }
}
