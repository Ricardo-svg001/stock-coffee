import type { Camera } from '../render/Camera';

/**
 * 觸控與滑鼠：單指（或滑鼠左鍵）拖曳移動視角、雙指捏合縮放、滑鼠滾輪縮放、點一下選取。
 * 旋轉與俯角：雙指扭轉＝旋轉島嶼；雙指一起上下滑＝調整俯角；滑鼠右鍵拖曳（左右轉、上下調俯角）。
 * 雙指手勢在一開始移動時判斷是哪一種，之後整段固定，避免縮放時誤轉。
 * 「點一下」＝單指、移動不到 8 像素、0.35 秒內放開。
 * 指標狀態存在固定的 Map 裡，事件處理不配置新陣列。
 */
export class InputSystem {
  private pts = new Map<number, { x: number; y: number }>();
  private pinchDist = 0; private midX = 0; private midY = 0; private ang = 0;
  /** 雙指手勢模式：未決定、縮放平移、旋轉、俯角 */
  private mode: 'none' | 'zoom' | 'rotate' | 'pitch' = 'none';
  private acc = { d: 0, a: 0, y: 0, x: 0 };
  private orbit = false;
  onRotate: (rad: number) => void = () => {};
  onPitch: (px: number) => void = () => {};
  /** 累計操作次數（測試與效能面板用） */
  pans = 0; zooms = 0; taps = 0;
  private off: (() => void)[] = [];
  private downX = 0; private downY = 0; private downT = 0; private multi = false;
  /** 點一下的回呼（螢幕座標） */
  onTap: (x: number, y: number) => void = () => {};
  /** 任何一次按下（用來解鎖音樂等需要使用者操作的功能） */
  onFirstTouch: () => void = () => {};

  constructor(el: HTMLElement, private cam: Camera) {
    const on = <K extends keyof HTMLElementEventMap>(t: K, f: (e: HTMLElementEventMap[K]) => void, opt?: AddEventListenerOptions) => {
      el.addEventListener(t, f as EventListener, opt); this.off.push(() => el.removeEventListener(t, f as EventListener, opt));
    };
    on('pointerdown', e => {
      el.setPointerCapture?.(e.pointerId);
      if (e.pointerType === 'mouse' && e.button === 2) { this.orbit = true; this.downX = e.clientX; this.downY = e.clientY; this.multi = true; this.pts.set(e.pointerId, { x: e.clientX, y: e.clientY }); return; }
      this.pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (this.pts.size === 1) { this.downX = e.clientX; this.downY = e.clientY; this.downT = performance.now(); this.multi = false; }
      if (this.pts.size === 2) { this.multi = true; this.beginPinch(); }
      this.onFirstTouch();
    });
    on('pointermove', e => {
      const p = this.pts.get(e.pointerId); if (!p) return;
      if (this.orbit) { this.onRotate((e.clientX - p.x) * 0.008); this.onPitch(e.clientY - p.y); p.x = e.clientX; p.y = e.clientY; return; }
      if (this.pts.size === 1 && Math.hypot(e.clientX - this.downX, e.clientY - this.downY) > 8) { this.cam.panBy(e.clientX - p.x, e.clientY - p.y); this.pans++; this.downT = -1e9; }
      p.x = e.clientX; p.y = e.clientY;
      if (this.pts.size === 2) this.movePinch();
    });
    const end = (e: PointerEvent) => {
      if (!this.pts.has(e.pointerId)) return;
      this.pts.delete(e.pointerId);
      if (this.orbit) { this.orbit = false; return; }
      if (e.type === 'pointerup' && this.pts.size === 0 && !this.multi && performance.now() - this.downT < 350 &&
          Math.hypot(e.clientX - this.downX, e.clientY - this.downY) <= 8) { this.taps++; this.onTap(e.clientX, e.clientY); }
      if (this.pts.size === 2) this.beginPinch();
    };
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
    this.ang = Math.atan2(b.y - a.y, b.x - a.x);
    this.mode = 'none'; this.acc.d = this.acc.a = this.acc.y = this.acc.x = 0;
  }
  private movePinch() {
    const [a, b] = this.pair();
    const d = Math.hypot(a.x - b.x, a.y - b.y) || 1, mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
    let da = Math.atan2(b.y - a.y, b.x - a.x) - this.ang;
    if (da > Math.PI) da -= Math.PI * 2; else if (da < -Math.PI) da += Math.PI * 2;
    if (this.mode === 'none') {
      // 先累積一小段，再判斷是哪一種手勢
      const A = this.acc; A.d += Math.abs(d - this.pinchDist); A.a += da; A.y += my - this.midY; A.x += mx - this.midX;
      const twist = Math.abs(A.a) * this.pinchDist * 0.5;
      if (twist > 18 && twist > A.d) this.mode = 'rotate';
      else if (Math.abs(A.y) > 22 && Math.abs(A.y) > A.d * 1.5 && Math.abs(A.y) > Math.abs(A.x) * 1.5) this.mode = 'pitch';
      else if (A.d > 14 || Math.hypot(A.x, A.y) > 30) this.mode = 'zoom';
    }
    if (this.mode === 'zoom') { this.cam.panBy(mx - this.midX, my - this.midY); this.cam.zoomAt(d / this.pinchDist, mx, my); this.zooms++; }
    else if (this.mode === 'rotate') { this.onRotate(da); this.cam.zoomAt(d / this.pinchDist, mx, my); this.zooms++; }
    else if (this.mode === 'pitch') this.onPitch(my - this.midY);
    this.pinchDist = d; this.midX = mx; this.midY = my; this.ang += da;
  }

  destroy() { for (const f of this.off) f(); this.off = []; this.pts.clear(); }
}
