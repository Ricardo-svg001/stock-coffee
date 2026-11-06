// 遊戲邏輯（不引用任何渲染程式）。座標以 Tile 為單位，Tile (i,j) 的中心在 (i+0.5, j+0.5)。
// 規則照原版熊貓樂園：飢餓、糧食槽、吃飯、玩具、產生金幣、餓壞離開。
import { mulberry32 } from '../art/paint';
import { BAMBOO_VARIANTS } from '../assets/catalog';
import { ANIMAL_LINES, LineKey, PANDA_LINES, SOUNDS } from '../game/dialogue';
import { ACT_TIME, actText, ANIMAL, DECOR, FEEDS, HOLD_ACTS, ITEM, LAND_STEPS, MAX_ANIMALS, REMOVED_ANIMALS, RIDE_ACTS, START_COINS, START_FEED, TOY_ACT, ToyAct, TROUGH_CAP } from '../game/items';

/** 地圖目前的邊長（可以買土地擴建）與上限；陣列一律以上限為寬度配置，擴建時不用重新配置 */
export const START_SIZE = 12;
export const MAX_SIZE = 20;
const W = MAX_SIZE;
/** 糧食槽的位置（Tile） */
export const TROUGH_TX = 6, TROUGH_TY = 8;

export const HUNGER_RATE = 1 / 8;     // 每秒掉多少飽食度
export const EAT_RATE = 1.4;          // 每秒吃掉多少份飼料
export const SAT_PER_FOOD = 3;        // 一份飼料補多少飽食度
const POUR_AMOUNT = 25;               // 「倒飼料」一次最多倒多少

export type PropKind = 'sapling' | 'flower' | 'tuft' | 'shoot';
/** 地面小點綴（小花、草叢、竹筍、小竹苗）：不擋路、不能收回，每格依座標固定產生 */
export interface Prop { id: number; kind: PropKind; tex: string; x: number; y: number; depthOffset: number; tx: number; ty: number }
/** 地圖預設的水池、櫻花樹（之後都變成一般的地景物件，可以收回） */
export const POND = { x: 7, y: 3 };
const CHERRY_TILES: [number, number, number][] = [[9, 1, 2], [2, 9, 1], [10, 10, 1], [5, 3, 2]];
/** 竹林範圍（地圖後方角落） */
const grove = (tx: number, ty: number) => tx + ty < 7 || (tx < 2 && ty < 9) || (ty < 2 && tx < 9);
/** 每格自己的亂數（地圖擴建後新的格子也固定） */
const tileRng = (tx: number, ty: number, salt = 0) => mulberry32(((tx + 1) * 73856093) ^ ((ty + 1) * 19349663) ^ (salt * 83492791) ^ 20261031);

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
  /** 熊貓正在跟玩具做的動作（'' 表示一般的坐在旁邊）；ph 是這個動作開始後經過的秒數 */
  act: ToyAct | ''; ph: number;
  kicks: number;          // 踢球：這一輪追著球踢了幾次
  once: boolean;          // 這次動作的一次性效果（拆禮物給金幣、聞花打噴嚏）已經發生
}
/** 玩具；被踢的時候從 (fromX, fromY) 滾到 (x, y)，rollT 從 0 跑到 1 */
export interface Toy { id: number; k: string; x: number; y: number; pop: number; fromX: number; fromY: number; rollT: number }
/** 建築與地景：(x, y) 是佔地的起點格（整數），佔 fw×fh 格 */
export interface Decor { id: number; k: string; x: number; y: number; v: number; pop: number }

/** 給畫面的一次性事件（金幣、愛心、提示），由渲染層取走 */
export type FxEvent = { kind: 'coin' | 'heart' | 'crumb'; x: number; y: number; n?: number } | { kind: 'toast'; text: string }
  /** 跟著某隻動物冒出來的小特效：音符、星星、泡泡、Zzz、字（好痛！哈啾！）、閃光；c 是顏色 */
  | { kind: 'spark'; tex: SparkTex; id: number; c?: number };
export type SparkTex = 'star' | 'note' | 'bubble' | 'zzz' | 'ouch' | 'sneeze' | 'hehe' | 'flash';

const NAMES = ['團團', '圓圓', '湯圓', '糯米', '芝麻', '豆豆', '胖胖', '毛毛', '咕嚕', '小竹', '阿福', '麻糬', '奶茶', '布丁', '飯糰', '可可', '妞妞', '米粒', '丸子', '嘟嘟', '咩咩', '點點', '小筍', '咖啡', '小白', '花生', '芋圓', '豆花', '小橘', '寶寶'];

export class WorldState {
  readonly props: Prop[] = [];
  /** 地形阻擋（竹子、石頭、糧食槽）；玩具另外記在 toyAt */
  readonly blocked = new Uint8Array(W * W);
  /** 每格上的玩具 id（0 表示沒有） */
  readonly toyAt = new Int32Array(W * W);
  /** 每格上的建築／地景 id；decorBlock 代表那一格不能走（石板路可以走） */
  readonly decorAt = new Int32Array(W * W);
  readonly decorBlock = new Uint8Array(W * W);
  readonly decors: Decor[] = [];
  readonly animals: Animal[] = [];
  readonly toys: Toy[] = [];
  readonly fx: FxEvent[] = [];
  coins = START_COINS; feed = START_FEED; trough = 60;
  inv: Record<string, number> = {};
  /** 儲藏室裡地景的樣式（竹子高矮、櫻花樹大小），只在本次遊玩保留 */
  private invV: Record<string, number[]> = {};
  playTime = 0;
  /** 地圖邊長（Tile） */
  size = START_SIZE;
  /** 地圖擴建或地面點綴增加時遞增（渲染層用來補草地） */
  landVersion = 0;
  /** 動物或玩具有增減（渲染層用來同步顯示物件） */
  version = 0;
  musicOn = false;
  private nextId = 1;
  private rng: () => number;
  private warnT = 0;

  constructor(seed = 20261030) {
    this.rng = mulberry32(seed);
    this.addDetails(0, START_SIZE);
    this.blocked[TROUGH_TY * W + TROUGH_TX] = 1;
  }

  // ---------- 地圖 ----------
  /** 補上 [from, to) 範圍新出現的格子的小點綴（擴建時只補外圈） */
  private addDetails(from: number, to: number) {
    for (let ty = 0; ty < to; ty++) for (let tx = 0; tx < to; tx++) {
      if (tx < from && ty < from) continue;
      if (Math.abs(tx - TROUGH_TX) <= 1 && Math.abs(ty - TROUGH_TY) <= 1) continue;
      const R = tileRng(tx, ty), x = tx + 0.5 + (R() - 0.5) * 0.5, y = ty + 0.5 + (R() - 0.5) * 0.5, r = R(), g = grove(tx, ty);
      let kind: PropKind | null = null, tex = '';
      if (g && r < 0.22) { kind = 'sapling'; tex = `sapling${(R() * 3) | 0}`; }
      else if (r < 0.2 || (g && r < 0.3)) {
        const q = R();
        [kind, tex] = q < 0.45 ? ['tuft', `tuft${(R() * 3) | 0}`] : q < 0.85 ? ['flower', `flower${(R() * 3) | 0}`] : ['shoot', `shoot${(R() * 2) | 0}`];
      }
      if (kind) this.props.push({ id: this.props.length, kind, tex, x, y, depthOffset: 0, tx, ty });
    }
    this.landVersion++;
  }

  /**
   * 地圖預設的地景：4×4 水池、櫻花樹、竹林（密度是 1.0 版的一半）、小石頭。
   * 它們都是一般的地景物件，可以收回儲藏室、再拿出來擺。
   */
  private addDefaultScenery() {
    const put = (k: string, x: number, y: number, v = 0) => { if (this.fits(k, x, y)) this.putDecor(k, x, y, v); };
    put('bigpond', POND.x, POND.y);
    for (const [tx, ty, v] of CHERRY_TILES) put('cherry', tx, ty, v);
    for (let ty = 0; ty < START_SIZE; ty++) for (let tx = 0; tx < START_SIZE; tx++) {
      const R = tileRng(tx, ty, 1), r = R();
      if (grove(tx, ty) && r < 0.5) {
        const back = 1 - Math.min(1, (tx + ty) / 9);
        put('bamboo', tx, ty, Math.min(BAMBOO_VARIANTS - 1, Math.max(0, Math.round((1 - back) * 4 + R() * 2))));
      } else if (!grove(tx, ty) && r < 0.05) put('rock', tx, ty, (R() * 2) | 0);
    }
    put('bamboo', 11, 2, BAMBOO_VARIANTS - 1); put('bamboo', 4, 10, BAMBOO_VARIANTS - 2);
  }

  /** 買土地：島往外擴 2 格（上限 MAX_SIZE） */
  nextLand() { return LAND_STEPS.find(l => l.size > this.size) ?? null; }
  buyLand(): { ok: boolean; msg: string } {
    const next = this.nextLand();
    if (!next) return { ok: false, msg: `土地已經擴建到上限 ${MAX_SIZE}×${MAX_SIZE} 了` };
    if (this.coins < next.p) return { ok: false, msg: '金幣不夠喔，讓動物吃飽就會賺金幣' };
    this.coins -= next.p;
    this.expandTo(next.size);
    return { ok: true, msg: `🏝️ 島變大了！現在是 ${next.size}×${next.size}` };
  }
  private expandTo(size: number) {
    const from = this.size;
    this.size = Math.min(MAX_SIZE, size);
    this.addDetails(from, this.size);
    this.version++;
  }

  isFree(tx: number, ty: number) {
    if (tx < 0 || ty < 0 || tx >= this.size || ty >= this.size) return false;
    const i = ty * W + tx;
    return !this.blocked[i] && !this.toyAt[i] && !this.decorBlock[i];
  }
  /** 這一格可以放東西（沒有地形、玩具、建築，而且不在糧食槽旁邊） */
  canBuild(tx: number, ty: number) {
    if (tx < 0 || ty < 0 || tx >= this.size || ty >= this.size) return false;
    const i = ty * W + tx;
    if (this.blocked[i] || this.toyAt[i] || this.decorAt[i]) return false;
    return !(Math.abs(tx - TROUGH_TX) <= 1 && Math.abs(ty - TROUGH_TY) <= 1);
  }
  private animalOn(tx: number, ty: number) { return this.animals.some(a => a.mode !== 'leave' && Math.floor(a.x) === tx && Math.floor(a.y) === ty); }

  private nearestFree(tx: number, ty: number): number {
    for (let r = 0; r < this.size; r++) for (let dy = -r; dy <= r; dy++) for (let dx = -r; dx <= r; dx++) {
      if (this.isFree(tx + dx, ty + dy)) return (ty + dy) * W + tx + dx;
    }
    return 0;
  }

  // BFS 用的暫存陣列，重複使用
  private prev = new Int16Array(W * W);
  private queue = new Int16Array(W * W);

  /** 找路（四方向，避開地形與玩具）；回傳由近到遠的 Tile 索引 */
  private findPath(from: number, to: number): number[] {
    const prev = this.prev, q = this.queue;
    prev.fill(-1); prev[from] = from;
    let head = 0, tail = 0; q[tail++] = from;
    while (head < tail) {
      const cur = q[head++]; if (cur === to) break;
      const cx = cur % W, cy = (cur / W) | 0;
      for (let k = 0; k < 4; k++) {
        const nx = cx + (k === 0 ? 1 : k === 1 ? -1 : 0), ny = cy + (k === 2 ? 1 : k === 3 ? -1 : 0);
        if (!this.isFree(nx, ny)) continue;
        const n = ny * W + nx;
        if (prev[n] < 0) { prev[n] = cur; q[tail++] = n; }
      }
    }
    if (prev[to] < 0) return [];
    const path: number[] = [];
    for (let c = to; c !== from; c = prev[c]) path.push(c);
    return path.reverse();
  }

  private tileOf(a: { x: number; y: number }) { return Math.floor(a.y) * W + Math.floor(a.x); }

  /** 走到目標格旁邊的空格（吃飯、玩玩具用） */
  private pathBeside(a: Animal, tx: number, ty: number): number[] | null {
    const from = this.tileOf(a), opts = [[1, 0], [-1, 0], [0, 1], [0, -1]];
    for (let i = opts.length - 1; i > 0; i--) { const j = (this.rng() * (i + 1)) | 0; [opts[i], opts[j]] = [opts[j], opts[i]]; }
    for (const [dx, dy] of opts) {
      const nx = tx + dx, ny = ty + dy;
      if (!this.isFree(nx, ny)) continue;
      const to = ny * W + nx;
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
      x: (t % W) + 0.5, y: Math.floor(t / W) + 0.5, size: 0.92 + Math.random() * 0.14,
      mode: 'sit', path: [], timer: 1 + Math.random() * 2, facing: Math.random() < 0.5 ? 1 : -1,
      animT: Math.random(), blinkT: 1 + Math.random() * 3, blink: false,
      sat: 80, coinT: 4 + Math.random() * 8, dirX: 1, dirY: 0, toyId: 0, spawn: 0, leave: 0, talk: null, talkN: 0, talkT: 0, seekT: 0, act: '', ph: 0, kicks: 0, once: false,
      ...extra,
    };
    this.animals.push(a); this.version++;
    return a;
  }
  /** 新動物出生的格子：中央附近、可以走、而且還沒有其他動物站著（避免一次買很多隻時疊在一起） */
  private spawnTile(): number {
    const taken = new Set<number>();
    for (const a of this.animals) if (a.mode !== 'leave') taken.add(Math.floor(a.y) * W + Math.floor(a.x));
    for (let r = 1; r <= 5; r++) {
      const cands: number[] = [];
      const c = (this.size / 2) | 0;
      for (let ty = c - r; ty <= c + r; ty++) for (let tx = c - r; tx <= c + r; tx++) {
        if (tx < 1 || ty < 1 || tx >= this.size - 1 || ty >= this.size - 1) continue;
        const i = ty * W + tx;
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
    a.toyId = 0; a.act = ''; a.kicks = 0;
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
        if (!this.isFree(tx, ty) || tx < 1 || ty < 1 || tx >= this.size - 1 || ty >= this.size - 1) continue;
        const p = this.findPath(from, ty * W + tx);
        if (p.length >= 2) { a.path = p; a.mode = 'walk'; return; }
      }
    }
    a.mode = 'sit'; a.timer = 2 + this.rng() * 3;
  }

  /** 沿路徑前進一步；回傳 true 表示到達 */
  private step(a: Animal, dt: number): boolean {
    const next = a.path[0];
    if (next === undefined) return true;
    const ntx = next % W, nty = Math.floor(next / W);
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
          if (this.step(a, dt)) {
            // 踢球追過去，結果球滾到別的地方（又被別隻踢走）：重新走過去
            if (Math.abs(Math.floor(a.x) - Math.floor(toy.x)) + Math.abs(Math.floor(a.y) - Math.floor(toy.y)) !== 1) { this.choose(a); break; }
            this.startPlay(a, toy);
          }
          break;
        }
        case 'play': {
          a.animT = (a.animT + dt * 0.6) % 1; a.timer -= dt; a.ph += dt;
          const toy = this.toys.find(t => t.id === a.toyId);
          if (!toy) { this.choose(a); break; }
          if (a.act) this.updatePlay(a, toy, dt);
          else if (this.rng() < dt * 0.9) this.fx.push({ kind: 'heart', x: a.x, y: a.y });
          if (a.mode === 'play' && a.timer <= 0) this.choose(a);
          break;
        }
      }
    }
    for (const t of this.toys) if (t.rollT < 1) t.rollT = Math.min(1, t.rollT + dt / 0.7);
    if (removed) {
      for (let i = this.animals.length - 1; i >= 0; i--) if (this.animals[i].mode === 'leave' && this.animals[i].leave >= 1) this.animals.splice(i, 1);
      this.version++;
    }
    this.warnT -= dt;
    if (this.trough <= 0 && this.warnT < 0 && this.animals.some(a => a.sat < 50 && a.mode !== 'leave')) {
      this.warnT = 25; this.fx.push({ kind: 'toast', text: '糧食槽空了！快幫動物們倒飼料' });
    }
  }

  // ---------- 跟玩具互動 ----------
  /** 走到玩具旁邊：熊貓依玩具決定動作（踢、抱、戴、坐、睡、洗澡、演奏…） */
  private startPlay(a: Animal, toy: Toy) {
    const chase = a.act === 'kick' && a.kicks > 0;
    a.mode = 'play'; a.ph = 0; a.once = false;
    this.faceTo(a, toy.x, toy.y);
    let act: ToyAct = TOY_ACT[toy.k] ?? 'admire';
    // 抱著的、坐上去的同一時間只能一隻，其他熊貓在旁邊欣賞
    if ((HOLD_ACTS.has(act) || RIDE_ACTS.has(act)) && this.animals.some(o => o !== a && o.mode === 'play' && o.toyId === toy.id && o.act === act)) act = 'admire';
    if (toy.k === 'bathtub' && this.animals.some(o => o !== a && o.mode === 'play' && o.toyId === toy.id && o.act === 'bath')) act = 'admire';
    a.act = act; if (!chase) a.kicks = 0;
    a.timer = ACT_TIME[act] ?? 4 + this.rng() * 3;
    if (act === 'kick') this.kickToy(a, toy);
    if (act === 'ouch') this.spark(a, 'ouch');
  }

  /** 踢一下：球往熊貓面對的方向滾一格（前面有東西就原地彈一下） */
  private kickToy(a: Animal, toy: Toy) {
    const dx = Math.sign(Math.floor(toy.x) - Math.floor(a.x)), dy = Math.sign(Math.floor(toy.y) - Math.floor(a.y));
    const ox = Math.floor(toy.x), oy = Math.floor(toy.y), nx = ox + dx, ny = oy + dy;
    toy.fromX = toy.x; toy.fromY = toy.y; toy.rollT = 0;
    if ((dx || dy) && this.canBuild(nx, ny) && !this.animalOn(nx, ny)) {
      this.toyAt[oy * W + ox] = 0; this.toyAt[ny * W + nx] = toy.id;
      toy.x = nx + 0.5; toy.y = ny + 0.5;
    }
  }

  private spark(a: Animal, tex: SparkTex, c?: number) { this.fx.push({ kind: 'spark', tex, id: a.id, c }); }

  private updatePlay(a: Animal, toy: Toy, dt: number) {
    const R = this.rng, p = (rate: number) => R() < dt * rate;
    switch (a.act) {
      case 'kick':
        if (p(2)) this.spark(a, 'star', 0xffe27a);
        if (toy.rollT >= 1 && a.ph > 0.9 && a.kicks < 2) {
          a.kicks++;
          const path = this.pathBeside(a, Math.floor(toy.x), Math.floor(toy.y));
          if (path === null) break;
          if (path.length) { a.path = path; a.mode = 'goPlay'; break; }   // 追過去再踢一次
          this.kickToy(a, toy); a.ph = 0; a.timer = Math.max(a.timer, 1.5);
        }
        break;
      case 'float': case 'seat': case 'ride': if (p(0.8)) this.fx.push({ kind: 'heart', x: a.x, y: a.y }); break;
      case 'bed': if (p(1.1)) this.spark(a, 'zzz'); break;
      case 'bath': if (p(7)) this.spark(a, 'bubble'); break;
      case 'hug':
        if (p(toy.k === 'teddy' || toy.k === 'bouquet' ? 1.6 : 0.5)) this.fx.push({ kind: 'heart', x: a.x, y: a.y });
        if (toy.k === 'camera' && p(0.6)) this.spark(a, 'flash');
        if (toy.k === 'gift' && a.ph > 2 && !a.once) { a.once = true; this.coins += 20; this.fx.push({ kind: 'coin', x: a.x, y: a.y, n: 20 }); }
        break;
      case 'wear':
        if (p(2.5)) this.spark(a, 'star', 0xfff2a8);
        if (toy.k === 'headphone' && p(1.8)) this.spark(a, 'note', 0x7d86d8);
        break;
      case 'music': if (p(3.5)) this.spark(a, 'note', [0x7d86d8, 0xe88fb0, 0x6fae5a][(R() * 3) | 0]); break;
      case 'screen':   // 電視、電腦的畫面自己會動；跟機器人玩才冒星星，看卡通偶爾笑出來
        if (toy.k === 'robot') { if (p(2)) this.spark(a, 'star', 0xbfe8ff); }
        else if (toy.k === 'tv' && p(0.25)) this.spark(a, 'hehe');
        break;
      case 'sniff':
        if (p(3)) this.spark(a, 'star', 0xfff6a0);
        if (a.ph > 2.2 && !a.once) { a.once = true; if (R() < 0.4) this.spark(a, 'sneeze'); }
        break;
      case 'enter': if (a.ph > 0.5 && a.timer > 0.5 && p(0.7)) this.spark(a, R() < 0.5 ? 'note' : 'hehe', 0x6b5440); break;
      case 'beam': if (p(5)) this.spark(a, 'star', 0xc9f4ff); break;
      case 'admire':
        if (p(2.5)) this.spark(a, 'star', toy.k === 'diamond' ? 0xbfe8ff : 0xfff2a8);
        if (p(0.5)) this.fx.push({ kind: 'heart', x: a.x, y: a.y });
        break;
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
      case 'play': return toy ? (a.act ? actText(a.act, toy.k) : `玩${ITEM[toy.k].n}`) : '玩耍';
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
    else if (a.mode === 'play' && a.act === 'bed') line = pick('sleep');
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
    if (decor?.noSale) return { ok: false, msg: `${decor.n}目前沒有販售` };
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
    const toy: Toy = { id: this.nextId++, k, x: tx + 0.5, y: ty + 0.5, pop: 0, fromX: tx + 0.5, fromY: ty + 0.5, rollT: 1 };
    this.toys.push(toy); this.toyAt[ty * W + tx] = toy.id;
    this.inv[k]--; if (this.inv[k] <= 0) delete this.inv[k];
    this.version++;
    return true;
  }

  pickupToy(id: number) {
    const i = this.toys.findIndex(t => t.id === id); if (i < 0) return;
    const t = this.toys[i];
    this.toyAt[Math.floor(t.y) * W + Math.floor(t.x)] = 0;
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
      const dec = this.putDecor(k, x0, y0, this.invV[k]?.pop() ?? 0);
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
  private putDecor(k: string, x0: number, y0: number, v = 0): Decor {
    const d = DECOR[k], dec: Decor = { id: this.nextId++, k, x: x0, y: y0, v, pop: 0 };
    for (let y = y0; y < y0 + d.fh; y++) for (let x = x0; x < x0 + d.fw; x++) { this.decorAt[y * W + x] = dec.id; if (!d.walk) this.decorBlock[y * W + x] = 1; }
    this.decors.push(dec); this.version++;
    return dec;
  }
  decorAtTile(tx: number, ty: number): Decor | null {
    if (tx < 0 || ty < 0 || tx >= this.size || ty >= this.size) return null;
    const id = this.decorAt[ty * W + tx];
    return id ? this.decors.find(d => d.id === id) ?? null : null;
  }
  pickupDecor(id: number) {
    const i = this.decors.findIndex(d => d.id === id); if (i < 0) return;
    const dec = this.decors[i], d = DECOR[dec.k];
    for (let y = dec.y; y < dec.y + d.fh; y++) for (let x = dec.x; x < dec.x + d.fw; x++) { this.decorAt[y * W + x] = 0; this.decorBlock[y * W + x] = 0; }
    this.decors.splice(i, 1); this.inv[dec.k] = (this.inv[dec.k] || 0) + 1;
    if (dec.v) (this.invV[dec.k] ??= []).push(dec.v);   // 收回時記住樣式（竹子高矮、樹的大小），再拿出來還是同一株
    this.version++;
  }

  // ---------- 存檔 ----------
  snapshot() {
    return {
      coins: Math.floor(this.coins), feed: this.feed, trough: +this.trough.toFixed(2), inv: { ...this.inv }, playTime: Math.floor(this.playTime),
      toys: this.toys.map(t => ({ k: t.k, x: Math.floor(t.x), y: Math.floor(t.y) })),
      decor: this.decors.map(d => (d.v ? { k: d.k, x: d.x, y: d.y, v: d.v } : { k: d.k, x: d.x, y: d.y })),
      size: this.size, mapV: 2,
      animals: this.animals.filter(a => a.mode !== 'leave').map(a => ({ kind: a.kind, name: a.name, x: +a.x.toFixed(2), y: +a.y.toFixed(2), sat: +a.sat.toFixed(1), size: +a.size.toFixed(3) })),
    };
  }

  restore(s: Omit<ReturnType<WorldState['snapshot']>, 'decor' | 'size' | 'mapV'> & { decor?: { k: string; x: number; y: number; v?: number }[]; size?: number; mapV?: number }) {
    if (s.size && s.size > this.size) this.expandTo(Math.min(MAX_SIZE, s.size - (s.size % 2)));
    this.coins = s.coins; this.feed = s.feed; this.trough = Math.min(TROUGH_CAP, s.trough); this.playTime = s.playTime;
    this.inv = {}; for (const [k, n] of Object.entries(s.inv)) if ((ITEM[k] || DECOR[k]) && n > 0) this.inv[k] = n;
    for (const t of s.toys) {
      if (!ITEM[t.k]) continue;
      this.inv[t.k] = (this.inv[t.k] || 0) + 1;
      if (!this.placeToy(t.k, t.x, t.y)) { /* 放不下就留在儲藏室 */ }
    }
    for (const t of this.toys) t.pop = 1;
    for (const d of s.decor ?? []) {
      if (!DECOR[d.k]) continue;
      if (this.fits(d.k, d.x, d.y)) this.putDecor(d.k, d.x, d.y, d.v ?? 0);
      else this.inv[d.k] = (this.inv[d.k] || 0) + 1;   // 放不下（地圖改版）就收回儲藏室
    }
    // 舊存檔（地圖上的竹子、水池還不是地景物件）：補上預設地景，放不下的地方跳過
    if (!s.mapV) { this.addDefaultScenery(); this.version++; }
    for (const d of this.decors) d.pop = 1;
    this.animals.length = 0;
    let refund = 0; const gone: string[] = [];
    for (const a of s.animals) {
      if (!ANIMAL[a.kind]) {
        const r = REMOVED_ANIMALS[a.kind];   // 已下架的動物：退還當初的價格
        if (r) { refund += r.p; gone.push(r.n); }
        continue;
      }
      const added = this.addAnimal(a.kind, a, { name: a.name, sat: Math.max(1, a.sat), size: a.size, spawn: 1 });
      if (added) { added.x = Math.floor(added.x) + 0.5; added.y = Math.floor(added.y) + 0.5; }
    }
    if (refund) {
      this.coins += refund;
      this.fx.push({ kind: 'toast', text: `${[...new Set(gone)].join('、')}已經回到森林，退還 ${refund.toLocaleString('en-US')} 金幣` });
    }
    this.version++;
  }

  /** 第一次進入：一隻熊貓 */
  newGame() { this.addDefaultScenery(); for (const d of this.decors) d.pop = 1; this.addAnimal('panda', { x: 6, y: 6 }, { spawn: 1 }); }
}
