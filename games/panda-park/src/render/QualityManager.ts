/**
 * 動態畫質：依實際 FPS 調整渲染解析度倍率（DPR）。
 * - 上限：iPhone／觸控裝置 2，桌面 min(裝置 DPR, 2)。
 * - 連續 2 個 2 秒區間平均低於 45 FPS → 降一級（最低 1）。
 * - 連續 4 個區間（8 秒）穩定 ≥ 56 FPS → 升一級；升級後 10 秒內又變慢，退回並等 60 秒才再試。
 *   因此不會永久停在低畫質。
 * 貼圖解析度與倍率無關，調整倍率不會重新產生任何貼圖或場景。
 */
const STEPS = [2, 1.75, 1.5, 1.25, 1];

export class QualityManager {
  readonly cap: number;
  level: number;
  changes = 0;
  private sum = 0; private frames = 0; private windowStart = 0;
  private lowWins = 0; private highWins = 0;
  private lastUpAt = -1e9; private holdUntil = 0;

  constructor(deviceDpr: number, isTouch: boolean, private apply: (res: number) => void) {
    const max = isTouch ? 2 : Math.min(2, deviceDpr);
    this.cap = Math.max(1, Math.min(deviceDpr, max));
    this.level = this.cap;
  }

  /** 每幀呼叫，interval 是兩幀間隔（毫秒） */
  sample(interval: number, now: number) {
    if (interval <= 0 || interval > 250) return;   // 切到背景回來的長間隔不列入
    if (this.frames === 0) this.windowStart = now;
    this.sum += interval; this.frames++;
    if (now - this.windowStart < 2000) return;
    const fps = 1000 / (this.sum / this.frames);
    this.sum = 0; this.frames = 0;
    if (fps < 45) { this.lowWins++; this.highWins = 0; }
    else if (fps >= 56) { this.highWins++; this.lowWins = 0; }
    else { this.lowWins = 0; this.highWins = 0; }

    if (this.lowWins >= 2) {
      this.lowWins = 0;
      if (now - this.lastUpAt < 10000) this.holdUntil = now + 60000;   // 剛升級就變慢：先別再升
      this.step(+1);
    } else if (this.highWins >= 4 && now >= this.holdUntil && this.level < this.cap) {
      this.highWins = 0; this.lastUpAt = now; this.step(-1);
    }
  }

  /** 記憶體壓力（例如 WebGL Context 遺失）時主動降一級 */
  pressure() { this.step(+1); }
  /** 回到前景或 Context 恢復後，給一次回到上限的機會 */
  retryCap() { this.holdUntil = 0; }

  private step(dir: 1 | -1) {
    const opts = STEPS.filter(v => v <= this.cap + 1e-6);
    let i = opts.findIndex(v => Math.abs(v - this.level) < 1e-6); if (i < 0) i = 0;
    const j = Math.min(opts.length - 1, Math.max(0, i + dir));
    if (opts[j] === this.level) return;
    this.level = opts[j]; this.changes++;
    this.apply(this.level);
  }

  reset() { this.sum = 0; this.frames = 0; this.lowWins = 0; this.highWins = 0; }
}
