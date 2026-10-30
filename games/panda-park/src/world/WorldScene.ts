import { Container, Sprite } from 'pixi.js';
import type { AssetManager } from '../assets/AssetManager';
import { GRASS_VARIANTS } from '../assets/catalog';
import { AnimationSystem } from '../systems/AnimationSystem';
import { Cullable, CullingSystem } from '../systems/CullingSystem';
import { DepthSorter } from '../systems/DepthSorter';
import { isoX, isoY, SLAB_DEPTH, TILE_H, TILE_W } from './iso';
import { MAP_H, MAP_W, WorldState } from './WorldState';

/**
 * 世界場景：把 WorldState 的資料同步成 PixiJS 顯示物件。
 * 圖層：地形（Tile 與側面）→ 影子 → 物件（竹子、熊貓等，依深度排序）。
 * 所有 Sprite 在建立時配置一次，之後每幀只更新位置、貼圖與可見性。
 */
export class WorldScene {
  readonly root = new Container();
  readonly terrain = new Container();
  readonly shadows = new Container();
  readonly objects = new Container();
  readonly culling = new CullingSystem();
  readonly sorter: DepthSorter;
  private anim: AnimationSystem;
  private panda: Sprite;
  private pandaShadow: Sprite;
  private pandaCull: Cullable;
  private shadowCull: Cullable;
  private inv: number;

  constructor(private state: WorldState, private am: AssetManager) {
    this.inv = 1 / am.scale;
    this.terrain.label = 'terrain'; this.shadows.label = 'shadows'; this.objects.label = 'objects';
    this.root.addChild(this.terrain, this.shadows, this.objects);
    this.sorter = new DepthSorter(this.objects);
    this.anim = new AnimationSystem(am);
    this.buildTerrain();
    this.buildProps();
    this.pandaShadow = this.sprite('pandaShadow', this.shadows);
    this.panda = this.sprite('sit0', this.objects);
    this.pandaCull = { view: this.panda, x0: 0, y0: 0, x1: 0, y1: 0 };
    this.shadowCull = { view: this.pandaShadow, x0: 0, y0: 0, x1: 0, y1: 0 };
    this.culling.add(this.pandaCull); this.culling.add(this.shadowCull);
    this.sync();
  }

  private sprite(tex: string, parent: Container): Sprite {
    const s = new Sprite(this.am.get(tex));
    s.scale.set(this.inv);
    parent.addChild(s);
    return s;
  }

  /** 依世界位置與貼圖大小，算出物件的外框（給裁切用） */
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
      // 地圖前緣的兩側加上分層土壤側面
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
      const s = this.sprite(p.tex, this.objects);
      const sx = isoX(p.x, p.y), sy = isoY(p.x, p.y);
      s.position.set(sx, sy);
      this.sorter.set(s, p.x, p.y, p.depthOffset);
      this.culling.add({ view: s, ...this.boundsOf(p.tex, sx, sy) });
    }
  }

  /** 世界外框（世界像素），給攝影機限制範圍 */
  worldBounds() {
    return { x0: isoX(0, MAP_H), x1: isoX(MAP_W, 0), y0: isoY(0, 0) - 120, y1: isoY(MAP_W, MAP_H) + SLAB_DEPTH };
  }
  center() { return { x: isoX(MAP_W / 2, MAP_H / 2), y: isoY(MAP_W / 2, MAP_H / 2) - TILE_H }; }

  /** 每幀：把熊貓的狀態同步到畫面（不配置任何新物件） */
  sync() {
    const p = this.state.panda, sx = isoX(p.x, p.y), sy = isoY(p.x, p.y);
    const tex = this.anim.frameFor(p);
    if (this.panda.texture !== tex) this.panda.texture = tex;
    this.panda.position.set(sx, sy);
    this.panda.scale.set(this.inv * p.facing, this.inv);
    this.pandaShadow.position.set(sx + 2, sy);
    this.sorter.set(this.panda, p.x, p.y);
    const ws = this.am.worldSize('walk0'), b = this.pandaCull;
    b.x0 = sx - ws.w; b.x1 = sx + ws.w; b.y0 = sy - ws.h; b.y1 = sy + 8;
    const sb = this.shadowCull;
    sb.x0 = sx - TILE_W / 2; sb.x1 = sx + TILE_W / 2; sb.y0 = sy - TILE_H / 2; sb.y1 = sy + TILE_H / 2;
  }

  get spriteCount() { return this.culling.total; }
}
