import type { Camera } from '../render/Camera';

/**
 * 觸控與滑鼠：單指（或滑鼠左鍵）拖曳移動視角、雙指捏合縮放、滑鼠滾輪縮放。
 * 指標狀態存在固定的 Map 裡，事件處理不配置新陣列。
 */
export class InputSystem {
  private pts = new Map<number, { x: number; y: number }>();
  private pinchDist = 0; private midX = 0; private midY = 0;
  /** 累計操作次數（測試與效能面板用） */
  pans = 0; zooms = 0;
  private off: (() => void)[] = [];

  constructor(el: HTMLElement, private cam: Camera) {
    const on = <K extends keyof HTMLElementEventMap>(t: K, f: (e: HTMLElementEventMap[K]) => void, opt?: AddEventListenerOptions) => {
      el.addEventListener(t, f as EventListener, opt); this.off.push(() => el.removeEventListener(t, f as EventListener, opt));
    };
    on('pointerdown', e => {
      el.setPointerCapture?.(e.pointerId);
      this.pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (this.pts.size === 2) this.beginPinch();
    });
    on('pointermove', e => {
      const p = this.pts.get(e.pointerId); if (!p) return;
      if (this.pts.size === 1) { this.cam.panBy(e.clientX - p.x, e.clientY - p.y); this.pans++; }
      p.x = e.clientX; p.y = e.clientY;
      if (this.pts.size === 2) this.movePinch();
    });
    const end = (e: PointerEvent) => { this.pts.delete(e.pointerId); if (this.pts.size === 2) this.beginPinch(); };
    on('pointerup', end); on('pointercancel', end); on('lostpointercapture', end);
    on('wheel', e => { e.preventDefault(); this.cam.zoomAt(Math.exp(-e.deltaY * 0.0015), e.clientX, e.clientY); this.zooms++; }, { passive: false });
    // iOS Safari 的系統縮放手勢會和遊戲搶，關掉
    on('gesturestart' as keyof HTMLElementEventMap, e => e.preventDefault());
    on('contextmenu', e => e.preventDefault());
  }

  private pair() { const it = this.pts.values(); return [it.next().value!, it.next().value!]; }
  private beginPinch() {
    const [a, b] = this.pair();
    this.pinchDist = Math.hypot(a.x - b.x, a.y - b.y) || 1; this.midX = (a.x + b.x) / 2; this.midY = (a.y + b.y) / 2;
  }
  private movePinch() {
    const [a, b] = this.pair();
    const d = Math.hypot(a.x - b.x, a.y - b.y) || 1, mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
    this.cam.panBy(mx - this.midX, my - this.midY);
    this.cam.zoomAt(d / this.pinchDist, mx, my);
    this.pinchDist = d; this.midX = mx; this.midY = my; this.zooms++;
  }

  destroy() { for (const f of this.off) f(); this.off = []; this.pts.clear(); }
}
