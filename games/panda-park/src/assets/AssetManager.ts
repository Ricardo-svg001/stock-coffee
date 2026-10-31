import { CanvasSource, Rectangle, Texture } from 'pixi.js';
import { gradePixels } from '../art/paint';

/**
 * Texture Atlas：開場時用程式把所有美術畫進少數幾張大畫布，各上傳 GPU 一次。
 * - 只用一張「重複使用」的暫存畫布做裁切與調色，畫完就釋放。
 * - 每頁上限 2048×2048（iOS 安全範圍），放不下才開新頁。
 * - 保留每頁的原始畫布：WebGL Context 遺失後，PixiJS 會從它重新上傳。
 */
export interface SpriteSpec {
  name: string;
  /** 暫存畫布大小（貼圖像素） */
  w: number; h: number;
  /** 落地點在暫存畫布中的位置（貼圖像素），也是 Sprite 的 anchor */
  ax: number; ay: number;
  draw: (c: CanvasRenderingContext2D) => void;
  /** 是否裁掉透明邊（地面 Tile 不裁，保持位置精準） */
  trim?: boolean;
  /** 原版的調色參數；null 代表不調色 */
  grade?: [number, number] | null;
  /** 'bottom'：裁切後把落地點設在圖案實際的底部中央（emoji 字型底部有留白，不這樣會浮在半空） */
  anchor?: 'bottom';
}

interface Seg { x: number; y: number; w: number }
interface Page { canvas: HTMLCanvasElement; ctx: CanvasRenderingContext2D; sky: Seg[]; source?: CanvasSource }

const PAGE = 2048, PAD = 2;

export class AssetManager {
  /** 貼圖像素 / 世界像素 */
  readonly scale: number;
  private pages: Page[] = [];
  private frames = new Map<string, { page: number; x: number; y: number; w: number; h: number; ax: number; ay: number }>();
  private textures = new Map<string, Texture>();
  private scratch: HTMLCanvasElement | null = document.createElement('canvas');

  constructor(scale: number) { this.scale = scale; }

  private newPage(): Page {
    const canvas = document.createElement('canvas');
    canvas.width = PAGE; canvas.height = PAGE;
    const ctx = canvas.getContext('2d', { willReadFrequently: false });
    if (!ctx) throw new Error('無法建立貼圖畫布（記憶體不足）');
    const p: Page = { canvas, ctx, sky: [{ x: 0, y: 0, w: PAGE }] };
    this.pages.push(p);
    return p;
  }

  /** 畫一張精靈並放進 Atlas（開場時呼叫） */
  add(spec: SpriteSpec): void {
    const sc = this.scratch!;
    const w = Math.ceil(spec.w), h = Math.ceil(spec.h);
    if (sc.width < w || sc.height < h) { sc.width = Math.max(sc.width, w); sc.height = Math.max(sc.height, h); }
    const x = sc.getContext('2d', { willReadFrequently: true });
    if (!x) throw new Error('無法建立暫存畫布');
    x.setTransform(1, 0, 0, 1, 0, 0); x.clearRect(0, 0, sc.width, sc.height);
    x.save(); x.translate(spec.ax, spec.ay); x.lineCap = 'round'; x.lineJoin = 'round'; spec.draw(x); x.restore();

    let x0 = 0, y0 = 0, x1 = w - 1, y1 = h - 1;
    const img = x.getImageData(0, 0, w, h), d = img.data;
    if (spec.trim !== false) {
      x0 = w; y0 = h; x1 = -1; y1 = -1;
      for (let yy = 0; yy < h; yy++) for (let xx = 0; xx < w; xx++) {
        if (d[(yy * w + xx) * 4 + 3] > 3) { if (xx < x0) x0 = xx; if (xx > x1) x1 = xx; if (yy < y0) y0 = yy; if (yy > y1) y1 = yy; }
      }
      if (x1 < 0) { x0 = y0 = 0; x1 = y1 = 1; }
    }
    if (spec.grade !== null) { const g = spec.grade ?? [1.12, 1.06]; gradePixels(d, g[0], g[1]); }
    x.putImageData(img, 0, 0);

    const fw = x1 - x0 + 1, fh = y1 - y0 + 1;
    if (fw + PAD > PAGE || fh + PAD > PAGE) throw new Error(`精靈 ${spec.name} 太大`);
    const { page, x: px, y: py } = this.slot(fw + PAD, fh + PAD);
    page.ctx.drawImage(sc, x0, y0, fw, fh, px, py, fw, fh);
    const ax = spec.anchor === 'bottom' ? fw / 2 : spec.ax - x0, ay = spec.anchor === 'bottom' ? fh * 0.97 : spec.ay - y0;
    this.frames.set(spec.name, { page: this.pages.indexOf(page), x: px, y: py, w: fw, h: fh, ax, ay });
  }

  /**
   * 找位置（Skyline 裝箱）：每頁記錄目前「天際線」，在所有頁面中找最低、最靠左放得下的位置；
   * 小圖會塞進高圖旁邊的空隙。都放不下才開新頁（每頁 16MB，越少越好）。
   */
  private slot(w: number, h: number): { page: Page; x: number; y: number } {
    let best: { page: Page; i: number; x: number; y: number } | null = null;
    for (const page of this.pages) {
      const sky = page.sky;
      for (let i = 0; i < sky.length; i++) {
        const x = sky[i].x; if (x + w > PAGE) break;
        let y = 0, rest = w;
        for (let j = i; rest > 0 && j < sky.length; j++) { y = Math.max(y, sky[j].y); rest -= sky[j].w; }
        if (y + h > PAGE) continue;
        if (!best || y < best.y || (y === best.y && best.page === page && x < best.x)) best = { page, i, x, y };
      }
      if (best) break;   // 前面的頁面放得下就不用後面的頁面
    }
    if (!best) { const page = this.newPage(); best = { page, i: 0, x: 0, y: 0 }; }
    // 更新天際線：新段落蓋掉 [x, x+w)
    const sky = best.page.sky, nx = best.x, nEnd = nx + w, out: Seg[] = [];
    for (const s of sky) {
      const e = s.x + s.w;
      if (e <= nx || s.x >= nEnd) { out.push(s); continue; }
      if (s.x < nx) out.push({ x: s.x, y: s.y, w: nx - s.x });
      if (e > nEnd) out.push({ x: nEnd, y: s.y, w: e - nEnd });
    }
    out.push({ x: nx, y: best.y + h, w });
    out.sort((a, b) => a.x - b.x);
    const merged: Seg[] = [];
    for (const s of out) { const l = merged[merged.length - 1]; if (l && l.y === s.y && l.x + l.w === s.x) l.w += s.w; else merged.push({ ...s }); }
    best.page.sky = merged;
    return { page: best.page, x: best.x, y: best.y };
  }

  /** 全部畫完：建立 GPU 貼圖，釋放暫存畫布 */
  finalize(): void {
    for (const p of this.pages) p.source = new CanvasSource({ resource: p.canvas, scaleMode: 'linear', autoGenerateMipmaps: true });
    for (const [name, f] of this.frames) {
      const src = this.pages[f.page].source!;
      this.textures.set(name, new Texture({ source: src, frame: new Rectangle(f.x, f.y, f.w, f.h), defaultAnchor: { x: f.ax / f.w, y: f.ay / f.h } }));
    }
    if (this.scratch) { this.scratch.width = 0; this.scratch.height = 0; this.scratch = null; }
  }

  /** 把一張精靈轉成小圖（介面上的頭像用，只在開場做一次） */
  snapshotDataUrl(name: string, height: number): string {
    const f = this.frames.get(name); if (!f) return '';
    const c = document.createElement('canvas'), s = height / f.h;
    c.width = Math.ceil(f.w * s); c.height = height;
    c.getContext('2d')!.drawImage(this.pages[f.page].canvas, f.x, f.y, f.w, f.h, 0, 0, c.width, c.height);
    return c.toDataURL('image/png');
  }

  get(name: string): Texture {
    const t = this.textures.get(name);
    if (!t) throw new Error(`找不到貼圖 ${name}`);
    return t;
  }
  has(name: string) { return this.textures.has(name); }

  /** 貼圖在世界中的寬高（世界像素） */
  worldSize(name: string) { const f = this.frames.get(name)!; return { w: f.w / this.scale, h: f.h / this.scale, ax: f.ax / this.scale, ay: f.ay / this.scale }; }

  get stats() {
    const bytes = this.pages.length * PAGE * PAGE * 4;
    return { pages: this.pages.length, sprites: this.frames.size, mb: +(bytes / 1048576).toFixed(1) };
  }

  destroy(): void {
    for (const t of this.textures.values()) t.destroy(false);
    this.textures.clear();
    for (const p of this.pages) { p.source?.destroy(); p.canvas.width = 0; p.canvas.height = 0; }
    this.pages = [];
  }
}
