// 遊戲邏輯（不引用任何渲染程式）。座標以 Tile 為單位，Tile (i,j) 的中心在 (i+0.5, j+0.5)。
// 規則照原版熊貓樂園：飢餓、糧食槽、吃飯、玩具、產生金幣、餓壞離開。
import { mulberry32 } from '../art/paint';
import { BAMBOO_VARIANTS } from '../assets/catalog';
import { ANIMAL_LINES, LineKey, PANDA_LINES, SOUNDS } from '../game/dialogue';
import { ANIMAL, DECOR, FEEDS, ITEM, MAX_ANIMALS, START_COINS, START_FEED, TROUGH_CAP } from '../game/items';

export const MAP_W = 12;
export const MAP_H = 12;
/** 糧食槽的位置（Tile） */
export const TROUGH_TX = 6, TROUGH_TY = 8;

export const HUNGER_RATE = 1 / 8;     // 每秒掉多少飽食度
export const EAT_RATE = 1.4;          // 每秒吃掉多少份飼料
export const SAT_PER_FOOD = 3;        // 一份飼料補多少飽食度
const POUR_AMOUNT = 25;               // 「倒飼料」一次最多倒多少

export type PropKind = 'bamboo' | 'sapling' | 'rock' | 'flower' | 'tuft' | 'shoot' | 'tree' | 'cattail';
export interface Prop { id: number; kind: PropKind; tex: string; x: number; y: number; depthOffset: number; scale?: number }
/** 貼在地面的地圖裝飾（池塘），畫在動物下面 */
export interface GroundProp { tex: string; x: number; y: number }
/** 地圖內建的水池（佔 3×3 格，不能走）與櫻花樹 */
export const POND = { x: 8, y: 5, w: 3, h: 3 };
const CHERRY_TILES: [number, number, number][] = [[9, 2, 1.3], [2, 9, 1.12], [10, 10, 1.18], [5, 3, 1.25]];

export type Mode = 'sit' | 'walk' | 'goEat' | 'eat' | 'goPlay' | 'play' | 'talk' | 'leave';
export interface Animal {
  id: number; kind: string; name: string;
  x: number; y: number; size: number;
  mode: Mode; path: number[]; timer: number;
  facing: 1 | -1; animT: number; blinkT: number; blink: boolean;
  sat: number; coinT: number;
  /** 最後移動的世界方向（畫面依目前旋轉角度換算左右朝向） */
  dirX: number; dirY: number;
  toyId: number;          // goPlay / play 的目標玩具
  spawn: number;          // 0→1 出場動畫
  leave: number;          // 0→1 離場動畫
  talk: { text: string; t: number; max: number } | null;
  talkN: number; talkT: number;
  seekT: number;          // 肚子餓卻走不到糧食槽時，隔多久再試
}
export interface Toy { id: number; k: string; x: number; y: number; pop: number }
/** 建築與地景：(x, y) 是佔地的起點格（整數），佔 fw×fh 格 */
export interface Decor { id: number; k: string; x: number; y: number; pop: number }

/** 給畫面的一次性事件（金幣、愛心、提示），由渲染層取走 */
export type FxEvent = { kind: 'coin' | 'heart' | 'crumb'; x: number; y: number; n?: number } | { kind: 'toast'; text: string };

const NAMES = ['團團', '圓圓', '湯圓', '糯米', '芝麻', '豆豆', '胖胖', '毛毛', '咕嚕', '小竹', '阿福', '麻糬', '奶茶', '布丁', '飯糰', '可可', '妞妞', '米粒', '丸子', '嘟嘟', '咩咩', '點點', '小筍', '咖啡', '小白', '花生', '芋圓', '豆花', '小橘', '寶寶'];

export class WorldState {
  readonly props: Prop[] = [];
  readonly ground: GroundProp[] = [];
  /** 地形阻擋（竹子、石頭、糧食槽）；玩具另外記在 toyAt */
  readonly blocked = new Uint8Array(MAP_W * MAP_H);
  /** 每格上的玩具 id（0 表示沒有） */
  readonly toyAt = new Int32Array(MAP_W * MAP_H);
  /** 每格上的建築／地景 id；decorBlock 代表那一格不能走（石板路可以走） */
  readonly decorAt = new Int32Array(MAP_W * MAP_H);
  readonly decorBlock = new Uint8Array(MAP_W * MAP_H);
  readonly decors: Decor[] = [];
  readonly animals: Animal[] = [];
  readonly toys: Toy[] = [];
  readonly fx: FxEvent[] = [];
  coins = START_COINS; feed = START_FEED; trough = 60;
  inv: Record<string, number> = {};
  playTime = 0;
  /** 動物或玩具有增減（渲染層用來同步顯示物件） */
  version = 0;
  musicOn = false;
  private nextId = 1;
  private rng: () => number;
  private warnT = 0;

  constructor(seed = 20261030) {
    this.rng = mulberry32(seed);
    this.buildMap();
  }

  // ---------- 地圖 ----------
  private addProp(kind: PropKind, tex: string, x: number, y: number, blocks: boolean, depthOffset = 0) {
    this.props.push({ id: this.props.length, kind, tex, x, y, depthOffset });
    if (blocks) this.blocked[Math.floor(y) * MAP_W + Math.floor(x)] = 1;
  }

  /** 固定種子產生地圖：後方角落是竹林，其餘草地點綴小石頭、小花、草叢；糧食槽周圍留空 */
  private buildMap() {
    const R = this.rng;
    const nearTrough = (tx: number, ty: number) => Math.abs(tx - TROUGH_TX) <= 1 && Math.abs(ty - TROUGH_TY) <= 1;
    const inPond = (tx: number, ty: number) => tx >= POND.x && tx < POND.x + POND.w && ty >= POND.y && ty < POND.y + POND.h;
    // 水池：地面貼圖＋水面不能走；岸邊幾叢香蒲
    this.ground.push({ tex: 'mapPond', x: POND.x + POND.w / 2, y: POND.y + POND.h / 2 });
    for (let ty = POND.y; ty < POND.y + POND.h; ty++) for (let tx = POND.x; tx < POND.x + POND.w; tx++) this.blocked[ty * MAP_W + tx] = 1;
    for (const [x, y, i] of [[POND.x + 0.35, POND.y + 0.9, 0], [POND.x + 0.6, POND.y + 2.55, 1], [POND.x + 2.7, POND.y + 1.9, 2]]) this.addProp('cattail', `cattail${i}`, x, y, false);
    // 櫻花樹
    const cherry = new Set<number>();
    for (const [tx, ty, sc] of CHERRY_TILES) { cherry.add(ty * MAP_W + tx); this.addProp('tree', 'decor_cherry', tx + 0.5, ty + 0.5, true); this.props[this.props.length - 1].scale = sc; }
    for (let ty = 0; ty < MAP_H; ty++) for (let tx = 0; tx < MAP_W; tx++) {
      const grove = tx + ty < 7 || (tx < 2 && ty < 9) || (ty < 2 && tx < 9);
      const jx = (R() - 0.5) * 0.5, jy = (R() - 0.5) * 0.5;
      if (nearTrough(tx, ty) || inPond(tx, ty) || cherry.has(ty * MAP_W + tx)) continue;
      // 竹林密度是 1.0 版的一半
      if (grove && R() < 0.31) {
        const back = 1 - Math.min(1, (tx + ty) / 9);
        const v = Math.min(BAMBOO_VARIANTS - 1, Math.max(0, Math.round((1 - back) * 4 + R() * 2)));
        this.addProp('bamboo', `bamboo${v}`, tx + 0.5 + jx, ty + 0.5 + jy, true);
      } else if (grove && R() < 0.35) {
        this.addProp('sapling', `sapling${(R() * 3) | 0}`, tx + 0.5 + jx, ty + 0.5 + jy, false);
      } else if (!grove && R() < 0.05) {
        this.addProp('rock', `rock${(R() * 2) | 0}`, tx + 0.5 + jx, ty + 0.5 + jy, true);
      } else if (R() < 0.22) {
        const r = R();
        const [kind, tex]: [PropKind, string] = r < 0.45 ? ['tuft', `tuft${(R() * 3) | 0}`] : r < 0.85 ? ['flower', `flower${(R() * 3) | 0}`] : ['shoot', `shoot${(R() * 2) | 0}`];
        this.addProp(kind, tex, tx + 0.5 + jx, ty + 0.5 + jy, false);
      }
    }
    for (const [tx, ty] of [[10, 3], [4, 10]]) {
      if (!this.blocked[ty * MAP_W + tx]) this.addProp('bamboo', `bamboo${BAMBOO_VARIANTS - 1 - ((R() * 2) | 0)}`, tx + 0.5, ty + 0.5, true);
    }
    this.blocked[TROUGH_TY * MAP_W + TROUGH_TX] = 1;
  }

  isFree(tx: number, ty: number) {
    if (tx < 0 || ty < 0 || tx >= MAP_W || ty >= MAP_H) return false;
    const i = ty * MAP_W + tx;
    return !this.blocked[i] && !this.toyAt[i] && !this.decorBlock[i];
  }
  /** 這一格可以放東西（沒有地形、玩具、建築，而且不在糧食槽旁邊） */
  canBuild(tx: number, ty: number) {
    if (tx < 0 || ty < 0 || tx >= MAP_W || ty >= MAP_H) return false;
    const i = ty * MAP_W + tx;
    if (this.blocked[i] || this.toyAt[i] || this.decorAt[i]) return false;
    return !(Math.abs(tx - TROUGH_TX) <= 1 && Math.abs(ty - TROUGH_TY) <= 1);
  }
  private animalOn(tx: number, ty: number) { return this.animals.some(a => a.mode !== 'leave' && Math.floor(a.x) === tx && Math.floor(a.y) === ty); }

  private nearestFree(tx: number, ty: number): number {
    for (let r = 0; r < MAP_W; r++) for (let dy = -r; dy <= r; dy++) for (let dx = -r; dx <= r; dx++) {
      if (this.isFree(tx + dx, ty + dy)) return (ty + dy) * MAP_W + tx + dx;
    }
    return 0;
  }

  // BFS 用的暫存陣列，重複使用
  private prev = new Int16Array(MAP_W * MAP_H);
  private queue = new Int16Array(MAP_W * MAP_H);

  /** 找路（四方向，避開地形與玩具）；回傳由近到遠的 Tile 索引 */
  private findPath(from: number, to: number): number[] {
    const prev = this.prev, q = this.queue;
    prev.fill(-1); prev[from] = from;
    let head = 0, tail = 0; q[tail++] = from;
    while (head < tail) {
      const cur = q[head++]; if (cur === to) break;
      const cx = cur % MAP_W, cy = (cur / MAP_W) | 0;
      for (let k = 0; k < 4; k++) {
        const nx = cx + (k === 0 ? 1 : k === 1 ? -1 : 0), ny = cy + (k === 2 ? 1 : k === 3 ? -1 : 0);
        if (!this.isFree(nx, ny)) continue;
        const n = ny * MAP_W + nx;
        if (prev[n] < 0) { prev[n] = cur; q[tail++] = n; }
      }
    }
    if (prev[to] < 0) return [];
    const path: number[] = [];
    for (let c = to; c !== from; c = prev[c]) path.push(c);
    return path.reverse();
  }

  private tileOf(a: { x: number; y: number }) { return Math.floor(a.y) * MAP_W + Math.floor(a.x); }

  /** 走到目標格旁邊的空格（吃飯、玩玩具用） */
  private pathBeside(a: Animal, tx: number, ty: number): number[] | null {
    const from = this.tileOf(a), opts = [[1, 0], [-1, 0], [0, 1], [0, -1]];
    for (let i = opts.length - 1; i > 0; i--) { const j = (this.rng() * (i + 1)) | 0; [opts[i], opts[j]] = [opts[j], opts[i]]; }
    for (const [dx, dy] of opts) {
      const nx = tx + dx, ny = ty + dy;
      if (!this.isFree(nx, ny)) continue;
      const to = ny * MAP_W + nx;
      if (to === from) return [];
      const p = this.findPath(from, to);
      if (p.length) return p;
    }
    return null;
  }

  // ---------- 動物 ----------
  private pickName() {
    const used = new Set(this.animals.map(a => a.name)), free = NAMES.filter(n => !used.has(n)), pool = free.length ? free : NAMES;
    return pool[(Math.random() * pool.length) | 0];
  }

  addAnimal(kind: string, at?: { x: number; y: number }, extra?: Partial<Animal>): Animal | null {
    if (!ANIMAL[kind] || this.activeAnimals() >= MAX_ANIMALS) return null;
    const t = at ? this.nearestFree(Math.floor(at.x), Math.floor(at.y)) : this.spawnTile();
    const a: Animal = {
      id: this.nextId++, kind, name: this.pickName(),
      x: (t % MAP_W) + 0.5, y: Math.floor(t / MAP_W) + 0.5, size: 0.92 + Math.random() * 0.14,
      mode: 'sit', path: [], timer: 1 + Math.random() * 2, facing: Math.random() < 0.5 ? 1 : -1,
      animT: Math.random(), blinkT: 1 + Math.random() * 3, blink: false,
      sat: 80, coinT: 4 + Math.random() * 8, dirX: 1, dirY: 0, toyId: 0, spawn: 0, leave: 0, talk: null, talkN: 0, talkT: 0, seekT: 0,
      ...extra,
    };
    this.animals.push(a); this.version++;
    return a;
  }
  /** 新動物出生的格子：中央附近、可以走、而且還沒有其他動物站著（避免一次買很多隻時疊在一起） */
  private spawnTile(): number {
    const taken = new Set<number>();
    for (const a of this.animals) if (a.mode !== 'leave') taken.add(Math.floor(a.y) * MAP_W + Math.floor(a.x));
    for (let r = 1; r <= 5; r++) {
      const cands: number[] = [];
      for (let ty = 6 - r; ty <= 6 + r; ty++) for (let tx = 6 - r; tx <= 6 + r; tx++) {
        if (tx < 1 || ty < 1 || tx >= MAP_W - 1 || ty >= MAP_H - 1) continue;
        const i = ty * MAP_W + tx;
        if (this.isFree(tx, ty) && !taken.has(i)) cands.push(i);
      }
      if (cands.length) return cands[(Math.random() * cands.length) | 0];
    }
    return this.nearestFree(5 + ((Math.random() * 3) | 0), 5 + ((Math.random() * 3) | 0));
  }
  activeAnimals() { return this.animals.filter(a => a.mode !== 'leave').length; }

  /** 送走一隻動物（狀態欄的按鈕） */
  release(id: number) {
    const a = this.animals.find(x => x.id === id);
    if (a && a.mode !== 'leave') { a.mode = 'leave'; a.leave = 0; a.talk = null; }
  }

  private choose(a: Animal) {
    a.toyId = 0;
    if (a.sat < 50 && this.trough > 0) {
      const p = this.pathBeside(a, TROUGH_TX, TROUGH_TY);
      if (p) { a.path = p; a.mode = 'goEat'; return; }
    }
    if (this.toys.length && this.rng() < 0.35) {
      const toy = this.toys[(this.rng() * this.toys.length) | 0];
      const p = this.pathBeside(a, Math.floor(toy.x), Math.floor(toy.y));
      if (p) { a.path = p; a.mode = 'goPlay'; a.toyId = toy.id; return; }
    }
    if (this.rng() < 0.55) {
      const from = this.tileOf(a);
      for (let i = 0; i < 16; i++) {
        const tx = Math.floor(a.x) + Math.round((this.rng() - 0.5) * 10), ty = Math.floor(a.y) + Math.round((this.rng() - 0.5) * 10);
        if (!this.isFree(tx, ty) || tx < 1 || ty < 1 || tx >= MAP_W - 1 || ty >= MAP_H - 1) continue;
        const p = this.findPath(from, ty * MAP_W + tx);
        if (p.length >= 2) { a.path = p; a.mode = 'walk'; return; }
      }
    }
    a.mode = 'sit'; a.timer = 2 + this.rng() * 3;
  }

  /** 沿路徑前進一步；回傳 true 表示到達 */
  private step(a: Animal, dt: number): boolean {
    const next = a.path[0];
    if (next === undefined) return true;
    const ntx = next % MAP_W, nty = Math.floor(next / MAP_W);
    if (!this.isFree(ntx, nty)) { a.path = []; return true; }   // 路被玩具擋住了：到此為止，重新決定
    const tx = ntx + 0.5, ty = nty + 0.5, dx = tx - a.x, dy = ty - a.y, dist = Math.hypot(dx, dy);
    const spd = ANIMAL[a.kind].speed * (a.sat < 20 ? 0.7 : 1), step = spd * dt;
    if (dist > 1e-4) { a.dirX = dx / dist; a.dirY = dy / dist; }
    if (dist <= step) { a.x = tx; a.y = ty; a.path.shift(); }
    else { a.x += (dx / dist) * step; a.y += (dy / dist) * step; }
    a.animT = (a.animT + dt * (a.kind === 'panda' ? 1.75 : 2.2 * spd)) % 1;
    return a.path.length === 0;
  }

  private faceTo(a: Animal, tx: number, ty: number) { const dx = tx - a.x, dy = ty - a.y, d = Math.hypot(dx, dy); if (d > 1e-4) { a.dirX = dx / d; a.dirY = dy / d; } }

  /** 固定步長更新（秒） */
  update(dt: number) {
    this.playTime += dt;
    let removed = false;
    for (const t of this.toys) if (t.pop < 1) t.pop = Math.min(1, t.pop + dt / 0.45);
    for (const d of this.decors) if (d.pop < 1) d.pop = Math.min(1, d.pop + dt / 0.5);
    for (const a of this.animals) {
      if (a.spawn < 1) a.spawn = Math.min(1, a.spawn + dt / 0.55);
      a.blinkT -= dt;
      if (a.blinkT < 0) { a.blink = true; if (a.blinkT < -0.14) { a.blink = false; a.blinkT = 1.8 + this.rng() * 3.5; } }
      if (a.talk) { a.talk.t += dt; if (a.talk.t > a.talk.max) a.talk = null; }
      if (a.talkT > 0) a.talkT -= dt; else a.talkN = 0;
      if (a.mode === 'leave') { a.leave += dt / 0.6; if (a.leave >= 1) removed = true; continue; }

      if (a.mode !== 'eat') a.sat = Math.max(0, a.sat - HUNGER_RATE * dt);
      if (a.sat <= 0) {
        a.mode = 'leave'; a.leave = 0; a.talk = null;
        this.fx.push({ kind: 'toast', text: `${a.name}餓壞了，離開了樂園…` });
        continue;
      }
      a.coinT -= dt;
      if (a.coinT <= 0) { a.coinT = 10; if (a.sat >= 50) { const n = a.mode === 'play' ? 6 : 3; this.coins += n; this.fx.push({ kind: 'coin', x: a.x, y: a.y, n }); } }

      // 肚子餓又有飼料：放下手邊的事去吃
      a.seekT -= dt;
      if (a.sat < 50 && this.trough > 0 && a.seekT <= 0 && a.mode !== 'goEat' && a.mode !== 'eat' && a.mode !== 'talk') { a.seekT = 2; this.choose(a); }

      switch (a.mode) {
        case 'sit': case 'talk':
          a.animT = (a.animT + dt * 0.45) % 1; a.timer -= dt;
          if (a.timer <= 0) this.choose(a);
          break;
        case 'walk':
          if (this.step(a, dt)) { a.mode = 'sit'; a.timer = 2 + this.rng() * 3; }
          break;
        case 'goEat':
          if (this.trough <= 0) { this.choose(a); break; }
          if (this.step(a, dt)) {
            if (Math.abs(Math.floor(a.x) - TROUGH_TX) + Math.abs(Math.floor(a.y) - TROUGH_TY) === 1) { a.mode = 'eat'; this.faceTo(a, TROUGH_TX + 0.5, TROUGH_TY + 0.5); }
            else this.choose(a);
          }
          break;
        case 'eat': {
          a.animT = (a.animT + dt * 0.9) % 1;
          const f = Math.min(this.trough, EAT_RATE * dt);
          this.trough -= f; a.sat = Math.min(100, a.sat + f * SAT_PER_FOOD);
          if (this.rng() < dt * 1.5) this.fx.push({ kind: 'crumb', x: a.x, y: a.y });
          if (a.sat >= 99 || this.trough <= 0) { a.mode = 'sit'; a.timer = 1.5 + this.rng() * 2; }
          break;
        }
        case 'goPlay': {
          const toy = this.toys.find(t => t.id === a.toyId);
          if (!toy) { this.choose(a); break; }
          if (this.step(a, dt)) { a.mode = 'play'; a.timer = 4 + this.rng() * 3; this.faceTo(a, toy.x, toy.y); }
          break;
        }
        case 'play': {
          a.animT = (a.animT + dt * 0.6) % 1; a.timer -= dt;
          if (!this.toys.some(t => t.id === a.toyId)) { this.choose(a); break; }
          if (this.rng() < dt * 0.9) this.fx.push({ kind: 'heart', x: a.x, y: a.y });
          if (a.timer <= 0) this.choose(a);
          break;
        }
      }
    }
    if (removed) {
      for (let i = this.animals.length - 1; i >= 0; i--) if (this.animals[i].mode === 'leave' && this.animals[i].leave >= 1) this.animals.splice(i, 1);
      this.version++;
    }
    this.warnT -= dt;
    if (this.trough <= 0 && this.warnT < 0 && this.animals.some(a => a.sat < 50 && a.mode !== 'leave')) {
      this.warnT = 25; this.fx.push({ kind: 'toast', text: '糧食槽空了！快幫動物們倒飼料' });
    }
  }

  // ---------- 對話 ----------
  activity(a: Animal): string {
    const toy = a.toyId ? this.toys.find(t => t.id === a.toyId) : null;
    switch (a.mode) {
      case 'eat': return a.kind === 'panda' ? '啃竹筍' : '吃飯中';
      case 'goEat': return '去吃飯';
      case 'walk': return '散步';
      case 'goPlay': return toy ? `去找${ITEM[toy.k].n}` : '散步';
      case 'play': return toy ? `玩${ITEM[toy.k].n}` : '玩耍';
      case 'talk': return '聊天';
      case 'leave': return '離開中';
      default: return '發呆';
    }
  }

  /** 點動物：說一句話（依飢餓、狀態、時段挑台詞；連點會「被戳」） */
  talk(id: number) {
    const a = this.animals.find(x => x.id === id);
    if (!a || a.mode === 'leave') return;
    a.talkN++; a.talkT = 2.5;
    const L = a.kind === 'panda' ? PANDA_LINES : ANIMAL_LINES;
    const pick = (k: LineKey) => L[k][(Math.random() * L[k].length) | 0];
    const h = new Date().getHours(), toy = a.toyId ? this.toys.find(t => t.id === a.toyId) : null;
    let line: string;
    if (a.talkN >= 3) line = pick('poke');
    else if (a.sat < 15) line = pick('starving');
    else if (a.mode === 'eat') line = pick('eating');
    else if (a.sat < 50) line = pick('hungry');
    else if (a.mode === 'play' && toy) line = pick('play').replace('{t}', ITEM[toy.k].n);
    else {
      const r = Math.random();
      if (r < 0.15 && this.musicOn) line = pick('music');
      else if (r < 0.3 && (h >= 22 || h < 5)) line = pick('night');
      else if (r < 0.3 && h >= 5 && h < 10) line = pick('morning');
      else if (r < 0.4) line = pick('market');
      else if (r < 0.5 && a.sat > 90) line = pick('full');
      else line = pick('hi');
    }
    line = line.replace('{n}', a.name);
    const snd = SOUNDS[a.kind];
    if (snd && Math.random() < 0.6) line = `${snd[(Math.random() * snd.length) | 0]}${line}`;
    a.talk = { text: line, t: 0, max: 2.8 };
    // 坐下來看著你說話（正在吃飯、玩耍就不打斷）
    if (a.mode === 'sit' || a.mode === 'walk') { a.mode = 'talk'; a.path = []; a.timer = Math.max(a.timer, 2.4); }
    this.fx.push({ kind: 'heart', x: a.x, y: a.y });
    if (a.talkN === 1 && Math.random() < 0.25 && a.sat >= 50) { this.coins += 1; this.fx.push({ kind: 'coin', x: a.x, y: a.y, n: 1 }); }
  }

  // ---------- 商店、儲藏室、糧食槽 ----------
  buy(k: string): { ok: boolean; msg: string } {
    const feed = FEEDS.find(f => f.k === k), item = ITEM[k], animal = ANIMAL[k], decor = DECOR[k];
    const price = feed?.p ?? item?.p ?? decor?.p ?? animal?.p;
    if (price === undefined) return { ok: false, msg: '找不到這個商品' };
    if (animal?.retired) return { ok: false, msg: `${animal.n}目前沒有販售` };
    if (this.coins < price) return { ok: false, msg: '金幣不夠喔，讓動物吃飽就會賺金幣' };
    if (animal && this.activeAnimals() >= MAX_ANIMALS) return { ok: false, msg: `樂園已經住滿 ${MAX_ANIMALS} 隻囉` };
    this.coins -= price;
    if (feed) { this.feed += feed.amt; return { ok: true, msg: `買了${feed.n}，飼料 +${feed.amt}` }; }
    if (animal) { const a = this.addAnimal(k)!; return { ok: true, msg: `${animal.e} ${a.name}（${animal.n}）來到樂園了！` }; }
    this.inv[k] = (this.inv[k] || 0) + 1;
    const it = item ?? decor;
    return { ok: true, msg: `${it.e} ${it.n} 已放進儲藏室` };
  }

  pour(): { ok: boolean; msg: string } {
    if (this.trough >= TROUGH_CAP - 0.5) return { ok: false, msg: '糧食槽已經滿滿的了' };
    if (this.feed <= 0) return { ok: false, msg: '飼料用完了，去商店買一些吧' };
    const amt = Math.min(POUR_AMOUNT, this.feed, TROUGH_CAP - this.trough);
    this.feed -= amt; this.trough += amt;
    return { ok: true, msg: `倒了 ${Math.round(amt)} 份飼料` };
  }

  placeToy(k: string, tx: number, ty: number): boolean {
    if (!ITEM[k] || !(this.inv[k] > 0) || !this.canBuild(tx, ty)) return false;   // 糧食槽四周留給動物吃飯
    if (this.animalOn(tx, ty)) return false;
    const toy: Toy = { id: this.nextId++, k, x: tx + 0.5, y: ty + 0.5, pop: 0 };
    this.toys.push(toy); this.toyAt[ty * MAP_W + tx] = toy.id;
    this.inv[k]--; if (this.inv[k] <= 0) delete this.inv[k];
    this.version++;
    return true;
  }

  pickupToy(id: number) {
    const i = this.toys.findIndex(t => t.id === id); if (i < 0) return;
    const t = this.toys[i];
    this.toyAt[Math.floor(t.y) * MAP_W + Math.floor(t.x)] = 0;
    this.toys.splice(i, 1); this.inv[t.k] = (this.inv[t.k] || 0) + 1;
    for (const a of this.animals) if (a.toyId === id && a.mode !== 'leave') this.choose(a);
    this.version++;
  }

  /** 放置建築或地景：點的那一格要在佔地範圍內，會自動找一個放得下的起點；回傳放好的物件 */
  placeDecor(k: string, tx: number, ty: number): Decor | null {
    const d = DECOR[k]; if (!d || !(this.inv[k] > 0)) return null;
    for (let oy = 0; oy < d.fh; oy++) for (let ox = 0; ox < d.fw; ox++) {
      const x0 = tx - ox, y0 = ty - oy;
      if (!this.fits(k, x0, y0)) continue;
      const dec = this.putDecor(k, x0, y0);
      this.inv[k]--; if (this.inv[k] <= 0) delete this.inv[k];
      return dec;
    }
    return null;
  }
  private fits(k: string, x0: number, y0: number) {
    const d = DECOR[k];
    for (let y = y0; y < y0 + d.fh; y++) for (let x = x0; x < x0 + d.fw; x++) {
      if (!this.canBuild(x, y)) return false;
      if (!d.walk && this.animalOn(x, y)) return false;
    }
    return true;
  }
  private putDecor(k: string, x0: number, y0: number): Decor {
    const d = DECOR[k], dec: Decor = { id: this.nextId++, k, x: x0, y: y0, pop: 0 };
    for (let y = y0; y < y0 + d.fh; y++) for (let x = x0; x < x0 + d.fw; x++) { this.decorAt[y * MAP_W + x] = dec.id; if (!d.walk) this.decorBlock[y * MAP_W + x] = 1; }
    this.decors.push(dec); this.version++;
    return dec;
  }
  decorAtTile(tx: number, ty: number): Decor | null {
    if (tx < 0 || ty < 0 || tx >= MAP_W || ty >= MAP_H) return null;
    const id = this.decorAt[ty * MAP_W + tx];
    return id ? this.decors.find(d => d.id === id) ?? null : null;
  }
  pickupDecor(id: number) {
    const i = this.decors.findIndex(d => d.id === id); if (i < 0) return;
    const dec = this.decors[i], d = DECOR[dec.k];
    for (let y = dec.y; y < dec.y + d.fh; y++) for (let x = dec.x; x < dec.x + d.fw; x++) { this.decorAt[y * MAP_W + x] = 0; this.decorBlock[y * MAP_W + x] = 0; }
    this.decors.splice(i, 1); this.inv[dec.k] = (this.inv[dec.k] || 0) + 1;
    this.version++;
  }

  // ---------- 存檔 ----------
  snapshot() {
    return {
      coins: Math.floor(this.coins), feed: this.feed, trough: +this.trough.toFixed(2), inv: { ...this.inv }, playTime: Math.floor(this.playTime),
      toys: this.toys.map(t => ({ k: t.k, x: Math.floor(t.x), y: Math.floor(t.y) })),
      decor: this.decors.map(d => ({ k: d.k, x: d.x, y: d.y })),
      animals: this.animals.filter(a => a.mode !== 'leave').map(a => ({ kind: a.kind, name: a.name, x: +a.x.toFixed(2), y: +a.y.toFixed(2), sat: +a.sat.toFixed(1), size: +a.size.toFixed(3) })),
    };
  }

  restore(s: Omit<ReturnType<WorldState['snapshot']>, 'decor'> & { decor?: { k: string; x: number; y: number }[] }) {
    this.coins = s.coins; this.feed = s.feed; this.trough = Math.min(TROUGH_CAP, s.trough); this.playTime = s.playTime;
    this.inv = {}; for (const [k, n] of Object.entries(s.inv)) if ((ITEM[k] || DECOR[k]) && n > 0) this.inv[k] = n;
    for (const d of s.decor ?? []) {
      if (!DECOR[d.k]) continue;
      if (this.fits(d.k, d.x, d.y)) this.putDecor(d.k, d.x, d.y);
      else this.inv[d.k] = (this.inv[d.k] || 0) + 1;   // 放不下（地圖改版）就收回儲藏室
    }
    for (const d of this.decors) d.pop = 1;
    for (const t of s.toys) {
      if (!ITEM[t.k]) continue;
      this.inv[t.k] = (this.inv[t.k] || 0) + 1;
      if (!this.placeToy(t.k, t.x, t.y)) { /* 放不下就留在儲藏室 */ }
    }
    for (const t of this.toys) t.pop = 1;
    this.animals.length = 0;
    for (const a of s.animals) {
      if (!ANIMAL[a.kind]) continue;
      const added = this.addAnimal(a.kind, a, { name: a.name, sat: Math.max(1, a.sat), size: a.size, spawn: 1 });
      if (added) { added.x = Math.floor(added.x) + 0.5; added.y = Math.floor(added.y) + 0.5; }
    }
    this.version++;
  }

  /** 第一次進入：一隻熊貓 */
  newGame() { this.addAnimal('panda', { x: 6, y: 6 }, { spawn: 1 }); }
}
