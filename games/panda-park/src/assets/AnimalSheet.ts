import { ImageSource, Rectangle, Texture } from 'pixi.js';
import sheetUrl from './animals/sheet.webp';
import sheetMeta from './animals/sheet.json';

/** 部位在圖集中的位置、轉軸（px, py：圖集像素）與在動物身上的位置（ox, oy：世界像素，原點是兩腳中間的地面） */
export interface PartFrame { x: number; y: number; w: number; h: number; px: number; py: number; ox: number; oy: number }
/** 每隻動物的尺寸（世界像素）：身高、半寬、頭頂高度（負值） */
export interface AnimalMeta { H: number; half: number; top: number; eyeY: number }

const FRAMES = sheetMeta.frames as unknown as Record<string, PartFrame & AnimalMeta>;
export const SHEET_URL = sheetUrl;
export const SHEET_SCALE = sheetMeta.scale;
export const SHEET_SIZE = { w: 1024, h: 0 };

/**
 * 6 隻角色動物的部位圖集（tools/build_animals.py 產生）：一張 WebP，上傳成一個 GPU 貼圖。
 * 圖集是世界大小的 3 倍，放大看也清楚；用 mipmap 縮小時不閃爍。
 */
export class AnimalSheet {
  private textures = new Map<string, Texture>();
  private source!: ImageSource;

  async load() {
    const img = new Image();
    img.decoding = 'async';
    img.src = sheetUrl;
    await img.decode();
    SHEET_SIZE.w = img.naturalWidth; SHEET_SIZE.h = img.naturalHeight;
    this.source = new ImageSource({ resource: img, scaleMode: 'linear', autoGenerateMipmaps: true });
    for (const [name, f] of Object.entries(FRAMES)) {
      if (name.endsWith('_meta')) continue;
      this.textures.set(name, new Texture({ source: this.source, frame: new Rectangle(f.x, f.y, f.w, f.h), defaultAnchor: { x: f.px / f.w, y: f.py / f.h } }));
    }
  }

  get(name: string): Texture {
    const t = this.textures.get(name); if (!t) throw new Error(`找不到動物部位 ${name}`);
    return t;
  }
  has(name: string) { return this.textures.has(name); }
  frame(name: string): PartFrame | undefined { return FRAMES[name]; }
  meta(kind: string): AnimalMeta { return FRAMES[`${kind}_meta`]; }
  /** 這隻動物有沒有角色圖（熊貓沒有） */
  static hasKind(kind: string) { return !!FRAMES[`${kind}_meta`]; }
  /** 商店、狀態欄用的頭像（CSS 背景） */
  static iconStyle(kind: string, height: number) {
    const f = FRAMES[`${kind}_icon`]; if (!f) return '';
    const s = height / f.h, sw = SHEET_SIZE.w || 1024;
    return `display:inline-block;width:${Math.round(f.w * s)}px;height:${height}px;background:url(${sheetUrl}) ${-f.x * s}px ${-f.y * s}px/${sw * s}px auto no-repeat`;
  }

  destroy() { for (const t of this.textures.values()) t.destroy(false); this.textures.clear(); this.source?.destroy(); }
}
