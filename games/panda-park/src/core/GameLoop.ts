/**
 * 遊戲循環：requestAnimationFrame 驅動，邏輯以固定步長更新（1/60 秒），畫面每幀繪製一次。
 * 統計資料用固定大小的環狀陣列，不在每幀配置新物件。
 */
export interface LoopHooks { update(dt: number): void; render(): void; frame(interval: number, now: number): void }

const STEP = 1 / 60, MAX_STEPS = 5, RING = 240;

export class GameLoop {
  running = false;
  private raf = 0; private last = 0; private acc = 0;
  readonly intervals = new Float32Array(RING);
  readonly cpu = new Float32Array(RING);
  private i = 0; private n = 0;

  constructor(private hooks: LoopHooks) {}

  start() {
    if (this.running) return;
    this.running = true; this.last = performance.now(); this.acc = 0;
    this.raf = requestAnimationFrame(this.tick);
  }
  stop() { this.running = false; cancelAnimationFrame(this.raf); }

  private tick = (now: number) => {
    if (!this.running) return;
    this.raf = requestAnimationFrame(this.tick);
    const interval = now - this.last; this.last = now;
    const t0 = performance.now();
    this.acc += Math.min(0.1, interval / 1000);
    let steps = 0;
    while (this.acc >= STEP && steps < MAX_STEPS) { this.hooks.update(STEP); this.acc -= STEP; steps++; }
    if (steps === MAX_STEPS) this.acc = 0;   // 太慢時丟掉累積，避免越追越慢
    this.hooks.render();
    const cpu = performance.now() - t0;
    this.intervals[this.i] = interval; this.cpu[this.i] = cpu;
    this.i = (this.i + 1) % RING; if (this.n < RING) this.n++;
    this.hooks.frame(interval, now);
  };

  /** 最近 count 幀的統計（給效能面板用） */
  stats(count = 120) {
    const n = Math.min(count, this.n);
    if (!n) return { fps: 0, avgMs: 0, p95Ms: 0, cpuMs: 0 };
    const tmp = statScratch.length >= n ? statScratch : (statScratch = new Float32Array(RING));
    let sum = 0, cpu = 0;
    for (let k = 0; k < n; k++) { const j = (this.i - 1 - k + RING) % RING; tmp[k] = this.intervals[j]; sum += this.intervals[j]; cpu += this.cpu[j]; }
    const sorted = tmp.subarray(0, n).sort();
    return { fps: 1000 / (sum / n), avgMs: sum / n, p95Ms: sorted[Math.min(n - 1, Math.floor(n * 0.95))], cpuMs: cpu / n };
  }
}
let statScratch = new Float32Array(RING);
