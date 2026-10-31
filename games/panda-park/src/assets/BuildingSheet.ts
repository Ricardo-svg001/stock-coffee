import { ImageSource, Rectangle, Texture } from 'pixi.js';
import sheetUrl from './buildings/sheet.webp';
import sheetMeta from './buildings/sheet.json';

interface Frame { x: number; y: number; w: number; h: number; ax: number; ay: number }
const FRAMES = sheetMeta.frames as Record<string, Frame>;
/** 圖集高度（所有建築排成一列，最高的那張就是圖集高度） */
const SHEET_H = Math.max(...Object.values(FRAMES).map(f => f.y + f.h));

/**
 * 使用者提供的建築圖（森林小木屋、橡果蜂蜜小舖），由 tools/build_buildings.py 去背打包成一張 WebP。
 * 一張 GPU 貼圖；落地點（ax, ay）是佔地範圍的中心。
 */
export class BuildingSheet {
  readonly scale = sheetMeta.scale;
  private textures = new Map<string, Texture>();
  private source?: ImageSource;

  async load() {
    const img = new Image();
    img.decoding = 'async'; img.src = sheetUrl;
    await img.decode();
    this.source = new ImageSource({ resource: img, scaleMode: 'linear', autoGenerateMipmaps: true });
    for (const [k, f] of Object.entries(FRAMES)) {
      this.textures.set(k, new Texture({ source: this.source, frame: new Rectangle(f.x, f.y, f.w, f.h), defaultAnchor: { x: f.ax / f.w, y: f.ay / f.h } }));
    }
  }
  has(k: string) { return k in FRAMES; }
  get(k: string) { const t = this.textures.get(k); if (!t) throw new Error(`找不到建築圖 ${k}`); return t; }
  /** 在世界中的大小與落地點（世界像素） */
  worldSize(k: string) { const f = FRAMES[k], s = this.scale; return { w: f.w / s, h: f.h / s, ax: f.ax / s, ay: f.ay / s }; }
  /** 商店頭像（CSS 背景） */
  static iconStyle(k: string, height: number) {
    const f = FRAMES[k]; if (!f) return '';
    const s = height / f.h;
    return `display:inline-block;width:${Math.round(f.w * s)}px;height:${height}px;background:url(${sheetUrl}) ${-f.x * s}px ${-f.y * s}px/auto ${Math.round(SHEET_H * s)}px no-repeat`;
  }
  static has(k: string) { return k in FRAMES; }
  destroy() { for (const t of this.textures.values()) t.destroy(false); this.textures.clear(); this.source?.destroy(); }
}
