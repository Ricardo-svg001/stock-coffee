// 遊戲邏輯（不引用任何渲染程式）。座標以 Tile 為單位，Tile (i,j) 的中心在 (i+0.5, j+0.5)。
import { mulberry32 } from '../art/paint';
import { BAMBOO_VARIANTS } from '../assets/catalog';

export const MAP_W = 12;
export const MAP_H = 12;

export type PropKind = 'bamboo' | 'sapling' | 'rock' | 'flower' | 'tuft' | 'shoot';
export interface Prop {
  id: number; kind: PropKind; tex: string;
  x: number; y: number;
  /** 大型物件可以自訂排序基準點（Tile 單位，加在 x+y 上） */
  depthOffset: number;
}

export type PandaMode = 'walk' | 'sit';
export interface PandaState {
  x: number; y: number;
  mode: PandaMode;
  path: number[];          // 待走的 Tile 索引
  timer: number;           // sit 剩餘秒數
  facing: 1 | -1;          // 1 = 面向螢幕右邊
  animT: number;           // 動作循環時間（0–1 循環）
  blinkT: number; blink: boolean;
}

const WALK_SPEED = 1.15;   // Tile / 秒

export class WorldState {
  readonly props: Prop[] = [];
  /** 1 = 不可走（竹子、石頭） */
  readonly blocked = new Uint8Array(MAP_W * MAP_H);
  readonly panda: PandaState;
  private rng: () => number;
  /** 熊貓本幀是否移動（給渲染層判斷要不要重新排序） */
  pandaMoved = true;

  constructor(seed = 20261030) {
    this.rng = mulberry32(seed);
    this.buildMap();
    const start = this.nearestFree(6, 6);
    this.panda = { x: start % MAP_W + 0.5, y: Math.floor(start / MAP_W) + 0.5, mode: 'sit', path: [], timer: 1.5,
      facing: 1, animT: 0, blinkT: 2, blink: false };
  }

  private add(kind: PropKind, tex: string, x: number, y: number, blocks: boolean, depthOffset = 0) {
    this.props.push({ id: this.props.length, kind, tex, x, y, depthOffset });
    if (blocks) this.blocked[Math.floor(y) * MAP_W + Math.floor(x)] = 1;
  }

  /** 固定種子產生地圖：後方角落是竹林，其餘草地點綴小石頭、小花、草叢 */
  private buildMap() {
    const R = this.rng;
    for (let ty = 0; ty < MAP_H; ty++) for (let tx = 0; tx < MAP_W; tx++) {
      const grove = tx + ty < 7 || (tx < 2 && ty < 9) || (ty < 2 && tx < 9);
      const jx = (R() - 0.5) * 0.5, jy = (R() - 0.5) * 0.5;
      if (grove && R() < 0.62) {
        // 越後面越高
        const back = 1 - Math.min(1, (tx + ty) / 9);
        const v = Math.min(BAMBOO_VARIANTS - 1, Math.max(0, Math.round((1 - back) * 4 + R() * 2)));
        this.add('bamboo', `bamboo${v}`, tx + 0.5 + jx, ty + 0.5 + jy, true);
      } else if (grove && R() < 0.35) {
        this.add('sapling', `sapling${(R() * 3) | 0}`, tx + 0.5 + jx, ty + 0.5 + jy, false);
      } else if (!grove && R() < 0.05) {
        this.add('rock', `rock${(R() * 2) | 0}`, tx + 0.5 + jx, ty + 0.5 + jy, true);
      } else if (R() < 0.22) {
        const r = R();
        const [kind, tex]: [PropKind, string] = r < 0.45 ? ['tuft', `tuft${(R() * 3) | 0}`] : r < 0.85 ? ['flower', `flower${(R() * 3) | 0}`] : ['shoot', `shoot${(R() * 2) | 0}`];
        this.add(kind, tex, tx + 0.5 + jx, ty + 0.5 + jy, false);
      }
    }
    // 散落在草地上的幾棵竹子
    for (const [tx, ty] of [[9, 3], [10, 4], [3, 10], [8, 9]]) {
      if (!this.blocked[ty * MAP_W + tx]) this.add('bamboo', `bamboo${BAMBOO_VARIANTS - 1 - ((R() * 2) | 0)}`, tx + 0.5, ty + 0.5, true);
    }
  }

  private nearestFree(tx: number, ty: number): number {
    for (let r = 0; r < MAP_W; r++) for (let dy = -r; dy <= r; dy++) for (let dx = -r; dx <= r; dx++) {
      const x = tx + dx, y = ty + dy;
      if (x >= 0 && y >= 0 && x < MAP_W && y < MAP_H && !this.blocked[y * MAP_W + x]) return y * MAP_W + x;
    }
    return 0;
  }

  // BFS 用的暫存陣列，重複使用（避免每次找路都配置新記憶體）
  private prev = new Int16Array(MAP_W * MAP_H);
  private queue = new Int16Array(MAP_W * MAP_H);

  /** 在可走的 Tile 間找路（四方向），回傳由近到遠的 Tile 索引 */
  private findPath(from: number, to: number): number[] {
    const prev = this.prev, q = this.queue;
    prev.fill(-1); prev[from] = from;
    let head = 0, tail = 0; q[tail++] = from;
    while (head < tail) {
      const cur = q[head++]; if (cur === to) break;
      const cx = cur % MAP_W, cy = (cur / MAP_W) | 0;
      const nb = [cx + 1 < MAP_W ? cur + 1 : -1, cx > 0 ? cur - 1 : -1, cy + 1 < MAP_H ? cur + MAP_W : -1, cy > 0 ? cur - MAP_W : -1];
      for (const n of nb) if (n >= 0 && prev[n] < 0 && !this.blocked[n]) { prev[n] = cur; q[tail++] = n; }
    }
    if (prev[to] < 0) return [];
    const path: number[] = [];
    for (let c = to; c !== from; c = prev[c]) path.push(c);
    return path.reverse();
  }

  private pickWalk() {
    const p = this.panda, from = Math.floor(p.y) * MAP_W + Math.floor(p.x);
    for (let i = 0; i < 20; i++) {
      const tx = Math.floor(p.x) + Math.round((this.rng() - 0.5) * 10), ty = Math.floor(p.y) + Math.round((this.rng() - 0.5) * 10);
      if (tx < 1 || ty < 1 || tx >= MAP_W - 1 || ty >= MAP_H - 1) continue;
      const to = ty * MAP_W + tx;
      if (to === from || this.blocked[to]) continue;
      const path = this.findPath(from, to);
      if (path.length >= 2) { p.path = path; p.mode = 'walk'; return; }
    }
    p.mode = 'sit'; p.timer = 1.5;
  }

  /** 固定步長更新（秒） */
  update(dt: number) {
    const p = this.panda;
    this.pandaMoved = false;
    p.blinkT -= dt;
    if (p.blinkT < 0) { p.blink = true; if (p.blinkT < -0.14) { p.blink = false; p.blinkT = 1.8 + this.rng() * 3.5; } }
    if (p.mode === 'sit') {
      p.animT = (p.animT + dt * 0.45) % 1;
      p.timer -= dt;
      if (p.timer <= 0) this.pickWalk();
      return;
    }
    // 走路：沿路徑一格一格前進
    const next = p.path[0];
    if (next === undefined) { p.mode = 'sit'; p.timer = 2 + this.rng() * 3; return; }
    const tx = (next % MAP_W) + 0.5, ty = Math.floor(next / MAP_W) + 0.5;
    const dx = tx - p.x, dy = ty - p.y, dist = Math.hypot(dx, dy), step = WALK_SPEED * dt;
    // 螢幕上的水平方向是 (dx - dy)
    const sdx = dx - dy;
    if (Math.abs(sdx) > 1e-3) p.facing = sdx > 0 ? 1 : -1;
    if (dist <= step) { p.x = tx; p.y = ty; p.path.shift(); }
    else { p.x += (dx / dist) * step; p.y += (dy / dist) * step; }
    p.animT = (p.animT + dt * 1.75) % 1;
    this.pandaMoved = true;
  }

  /** 存檔用 */
  snapshot() { return { x: +this.panda.x.toFixed(3), y: +this.panda.y.toFixed(3) }; }
  restore(s: { x: number; y: number }) {
    const tx = Math.floor(s.x), ty = Math.floor(s.y);
    if (tx < 0 || ty < 0 || tx >= MAP_W || ty >= MAP_H || this.blocked[ty * MAP_W + tx]) return;
    this.panda.x = s.x; this.panda.y = s.y; this.panda.path = []; this.panda.mode = 'sit';
  }
}
