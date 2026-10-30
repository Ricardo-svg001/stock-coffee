import { Application } from 'pixi.js';

export interface RendererEvents { onLost(): void; onRestored(): void }

/**
 * PixiJS 渲染管理：建立 WebGL 2 渲染器（不行才退回 WebGL 1）、處理視窗大小與 Context 遺失。
 * 不使用 PixiJS 內建的 ticker，由 GameLoop 決定何時繪製。
 */
export class Renderer {
  readonly app = new Application();
  width = 1; height = 1; resolution = 1;
  contextLost = false;
  lostCount = 0; restoredCount = 0;
  webglVersion = 0;

  async init(host: HTMLElement, resolution: number, ev: RendererEvents) {
    this.resolution = resolution;
    const { w, h } = this.measure(host);
    await this.app.init({
      preference: 'webgl', preferWebGLVersion: 2, powerPreference: 'high-performance',
      width: w, height: h, resolution, autoDensity: true, antialias: false,
      backgroundAlpha: 0, autoStart: false, sharedTicker: false, hello: false,
    });
    this.app.ticker.stop();
    this.width = w; this.height = h;
    const canvas = this.app.canvas;
    host.appendChild(canvas);
    const gl = (this.app.renderer as unknown as { gl?: WebGLRenderingContext }).gl;
    this.webglVersion = gl ? (typeof WebGL2RenderingContext !== 'undefined' && gl instanceof WebGL2RenderingContext ? 2 : 1) : 0;
    canvas.addEventListener('webglcontextlost', () => { this.contextLost = true; this.lostCount++; ev.onLost(); });
    canvas.addEventListener('webglcontextrestored', () => { this.contextLost = false; this.restoredCount++; ev.onRestored(); });
  }

  measure(host: HTMLElement) {
    const r = host.getBoundingClientRect();
    return { w: Math.max(1, Math.round(r.width)), h: Math.max(1, Math.round(r.height)) };
  }

  /** 視窗大小或解析度改變：只調整渲染器尺寸，不重建任何場景物件 */
  resize(w: number, h: number, resolution = this.resolution) {
    if (w === this.width && h === this.height && resolution === this.resolution) return false;
    this.width = w; this.height = h; this.resolution = resolution;
    this.app.renderer.resize(w, h, resolution);
    return true;
  }

  render() { if (!this.contextLost) this.app.renderer.render(this.app.stage); }

  /** GPU 上目前管理的貼圖數量（用來檢查有沒有洩漏） */
  get gpuTextures(): number {
    const t = (this.app.renderer as unknown as { texture?: { managedTextures?: unknown[] } }).texture;
    return t?.managedTextures?.length ?? -1;
  }
}
