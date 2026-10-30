/**
 * 基礎效能監控：DOM 面板（不用 PixiJS 文字，避免一直產生新貼圖），每 0.5 秒更新一次。
 * 預設收合成一個 FPS 小標籤，點一下展開；網址加上 #perf 預設展開。
 */
export interface PerfSnapshot {
  fps: number; avgMs: number; p95Ms: number; cpuMs: number;
  dpr: number; dprCap: number; pixels: string; webgl: number;
  visible: number; sprites: number; atlasMb: number; gpuTextures: number;
  heapMb: number | null; lost: number; restored: number; qualityChanges: number;
}

export class PerfMonitor {
  private el = document.createElement('div');
  private timer = 0;
  collapsed: boolean;

  constructor(private read: () => PerfSnapshot) {
    this.collapsed = !location.hash.includes('perf');
    const s = this.el.style;
    s.cssText = 'position:fixed;top:calc(62px + env(safe-area-inset-top));right:calc(12px + env(safe-area-inset-right));z-index:4;' +
      'padding:6px 9px;border-radius:10px;background:rgba(40,32,26,.72);color:#f6efe2;font:11px/1.45 ui-monospace,Menlo,monospace;' +
      'white-space:pre;pointer-events:auto;cursor:pointer;-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px);font-variant-numeric:tabular-nums';
    this.el.id = 'perf';
    this.el.addEventListener('click', () => { this.collapsed = !this.collapsed; this.draw(); });
    document.body.appendChild(this.el);
    this.timer = window.setInterval(() => this.draw(), 500);
    this.draw();
  }

  private draw() {
    const p = this.read();
    if (this.collapsed) { this.el.textContent = `${p.fps.toFixed(0)} FPS`; return; }
    this.el.textContent =
      `FPS      ${p.fps.toFixed(1)}\n` +
      `幀時間   ${p.avgMs.toFixed(1)} ms（p95 ${p.p95Ms.toFixed(1)}）\n` +
      `CPU/幀   ${p.cpuMs.toFixed(2)} ms\n` +
      `解析度   ${p.dpr}x（上限 ${p.dprCap}x）${p.pixels}\n` +
      `WebGL    ${p.webgl || '—'}\n` +
      `Sprite   ${p.visible}/${p.sprites} 可見\n` +
      `貼圖     Atlas ${p.atlasMb} MB・GPU ${p.gpuTextures} 張\n` +
      `JS 記憶體 ${p.heapMb === null ? '（Safari 不提供）' : p.heapMb.toFixed(1) + ' MB'}\n` +
      `Context  遺失 ${p.lost}・恢復 ${p.restored}\n` +
      `畫質調整 ${p.qualityChanges} 次`;
  }

  destroy() { clearInterval(this.timer); this.el.remove(); }
}
