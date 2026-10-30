import { Container } from 'pixi.js';

/**
 * 攝影機：只改變世界容器的位置與縮放，不重建場景。
 * 狀態以「畫面中心對準的世界點 + 縮放」表示，視窗大小改變時畫面不會跳動。
 */
export class Camera {
  focusX = 0; focusY = 0; zoom = 1;
  readonly minZoom = 0.55; readonly maxZoom = 1.8;
  /** 攝影機本幀有沒有變動（給裁切系統判斷要不要重算） */
  dirty = true;
  private viewW = 1; private viewH = 1;
  private bounds = { x0: -1000, y0: -1000, x1: 1000, y1: 1000 };

  constructor(private world: Container) {}

  setView(w: number, h: number) { this.viewW = w; this.viewH = h; this.apply(); }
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
    const b = this.bounds;
    this.focusX = Math.min(b.x1, Math.max(b.x0, this.focusX));
    this.focusY = Math.min(b.y1, Math.max(b.y0, this.focusY));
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
