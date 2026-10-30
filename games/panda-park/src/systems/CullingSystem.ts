import type { Container } from 'pixi.js';

/** 一個可被裁切的顯示物件，以及它在世界中的外框（世界像素） */
export interface Cullable { view: Container; x0: number; y0: number; x1: number; y1: number }

/**
 * 視野裁切：完全在畫面外的物件設為不可見，不送進 GPU。
 * 靜態物件只在攝影機移動時重算；動態物件（動物）每幀更新自己的外框。
 */
export class CullingSystem {
  private items: Cullable[] = [];
  visible = 0;

  add(c: Cullable) { this.items.push(c); }
  remove(c: Cullable) { const i = this.items.indexOf(c); if (i >= 0) this.items.splice(i, 1); }

  update(r: { x0: number; y0: number; x1: number; y1: number }) {
    let n = 0;
    const items = this.items;
    for (let i = 0; i < items.length; i++) {
      const c = items[i];
      const on = c.x1 >= r.x0 && c.x0 <= r.x1 && c.y1 >= r.y0 && c.y0 <= r.y1;
      if (c.view.visible !== on) c.view.visible = on;
      if (on) n++;
    }
    this.visible = n;
  }

  get total() { return this.items.length; }
}
