import type { Container } from 'pixi.js';
import { depthOf } from '../world/iso';

/**
 * 深度排序：以物件落地點的世界 x+y 決定前後（越大越前面）。
 * 大型物件可傳入 offset 調整排序基準點。只有深度真的改變時才觸發重新排序。
 */
export class DepthSorter {
  constructor(private layer: Container) { layer.sortableChildren = true; }

  set(view: Container, x: number, y: number, offset = 0) {
    const z = depthOf(x, y, offset);
    if (view.zIndex !== z) view.zIndex = z;   // PixiJS 只在 zIndex 改變時標記需要排序
  }

  /** 開發驗證用：確認子物件已依深度排好 */
  isSorted(): boolean {
    const ch = this.layer.children;
    for (let i = 1; i < ch.length; i++) if (ch[i - 1].zIndex > ch[i].zIndex) return false;
    return true;
  }
}
