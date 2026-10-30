import { Container } from 'pixi.js';

/**
 * 攝影機：只改變世界容器的位置與縮放，不重建場景。
 * 狀態以「畫面中心對準的世界點 + 縮放」表示，視窗大小改變時畫面不會跳動。
 */
export class Camera {
  focusX = 0; focusY = 0; zoom = 1;
  /** 最小縮放會依螢幕大小調整到「整座島都放得進畫面」 */
  minZoom = 0.55; readonly maxZoom = 1.8;
  private island = { x0: -800, y0: -400, x1: 800, y1: 400 };
  /** 攝影機本幀有沒有變動（給裁切系統判斷要不要重算） */
  dirty = true;
  private viewW = 1; private viewH = 1;
  private bounds = { x0: -1000, y0: -1000, x1: 1000, y1: 1000 };

  constructor(private world: Container) {}

  setView(w: number, h: number) { this.viewW = w; this.viewH = h; this.updateMinZoom(); this.apply(); }
  /** 整座島的範圍（世界像素） */
  setIsland(x0: number, y0: number, x1: number, y1: number) { this.island = { x0, y0, x1, y1 }; this.updateMinZoom(); this.apply(); }
  /** 剛好看到整座島的縮放（左右上下各留一點邊） */
  fitZoom() {
    const i = this.island;
    return Math.min(this.viewW / ((i.x1 - i.x0) * 1.06), (this.viewH - 150) / ((i.y1 - i.y0) * 1.06));
  }
  private updateMinZoom() {
    this.minZoom = Math.max(0.15, Math.min(0.55, this.fitZoom()));
    if (this.zoom < this.minZoom) this.zoom = this.minZoom;
  }
  /** 看全島：縮到最小並置中 */
  fitIsland() {
    const i = this.island;
    this.zoom = this.minZoom; this.focusX = (i.x0 + i.x1) / 2; this.focusY = (i.y0 + i.y1) / 2 + 30 / this.zoom; this.apply();
  }
  /** 焦點可移動的範圍（世界像素） */
  setBounds(x0: number, y0: number, x1: number, y1: number) { this.bounds = { x0, y0, x1, y1 }; this.apply(); }

  panBy(dxScreen: number, dyScreen: number) {
    this.focusX -= dxScreen / this.zoom; this.focusY -= dyScreen / this.zoom; this.apply();
  }

  /** 以螢幕上某一點為中心縮放（捏合、滾輪） */
  zoomAt(factor: number, sx: number, sy: number) {
    const z1 = this.zoom, z2 = Math.min(this.maxZoom, Math.max(this.minZoom, z1 * factor));
    if (z2 === z1) return;
    // 縮放前後，手指下的世界點保持不動
    const wx = this.focusX + (sx - this.viewW / 2) / z1, wy = this.focusY + (sy - this.viewH / 2) / z1;
    this.zoom = z2;
    this.focusX = wx - (sx - this.viewW / 2) / z2; this.focusY = wy - (sy - this.viewH / 2) / z2;
    this.apply();
  }

  set(focusX: number, focusY: number, zoom: number) {
    this.focusX = focusX; this.focusY = focusY; this.zoom = Math.min(this.maxZoom, Math.max(this.minZoom, zoom)); this.apply();
  }

  private apply() {
    // 拉得越遠，焦點能移動的範圍越小（縮到最小時島嶼保持在畫面中央附近）
    const b = this.bounds, hw = this.viewW / 2 / this.zoom, hh = this.viewH / 2 / this.zoom;
    const cx = (b.x0 + b.x1) / 2, cy = (b.y0 + b.y1) / 2;
    const rx = Math.max(0, (b.x1 - b.x0) / 2 - hw * 0.5), ry = Math.max(0, (b.y1 - b.y0) / 2 - hh * 0.5);
    this.focusX = Math.min(cx + rx, Math.max(cx - rx, this.focusX));
    this.focusY = Math.min(cy + ry, Math.max(cy - ry, this.focusY));
    this.world.scale.set(this.zoom);
    this.world.position.set(Math.round((this.viewW / 2 - this.focusX * this.zoom) * 2) / 2, Math.round((this.viewH / 2 - this.focusY * this.zoom) * 2) / 2);
    this.dirty = true;
  }

  /** 目前看得到的世界範圍（世界像素），margin 是螢幕像素 */
  viewRect(margin = 64) {
    const z = this.zoom, hw = (this.viewW / 2 + margin) / z, hh = (this.viewH / 2 + margin) / z;
    return { x0: this.focusX - hw, y0: this.focusY - hh, x1: this.focusX + hw, y1: this.focusY + hh };
  }
}
