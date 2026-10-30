import { Container } from 'pixi.js';
import { AssetManager } from '../assets/AssetManager';
import { buildCatalog } from '../assets/catalog';
import { PerfMonitor } from '../debug/PerfMonitor';
import { Camera } from '../render/Camera';
import { QualityManager } from '../render/QualityManager';
import { Renderer } from '../render/Renderer';
import { SaveSystem } from '../save/SaveSystem';
import { InputSystem } from '../systems/InputSystem';
import { WorldScene } from '../world/WorldScene';
import { WorldState } from '../world/WorldState';
import { GameLoop } from './GameLoop';

export const BUILD = '2.0.0-mvp.1';
const IS_TOUCH = (() => { try { return matchMedia('(pointer:coarse)').matches; } catch { return false; } })();
const IS_IOS = /iP(hone|ad|od)/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

type Progress = (pct: number, label: string) => Promise<void>;

/** 遊戲初始化與生命週期（開場、背景切換、Context 遺失、離開頁面） */
export class Game {
  readonly renderer = new Renderer();
  readonly state = new WorldState();
  readonly saves = new SaveSystem();
  assets!: AssetManager;
  scene!: WorldScene;
  camera!: Camera;
  quality!: QualityManager;
  loop!: GameLoop;
  input!: InputSystem;
  perf!: PerfMonitor;
  private world = new Container();
  private playTime = 0;
  private saveTimer = 0;

  constructor(private host: HTMLElement, private notice: HTMLElement) {}

  async boot(progress: Progress) {
    const dpr = window.devicePixelRatio || 1;
    const touchCap = IS_IOS || IS_TOUCH;
    this.quality = new QualityManager(dpr, touchCap, res => this.applyResolution(res));
    await progress(5, '啟動 WebGL…');
    await this.renderer.init(this.host, this.quality.level, {
      onLost: () => this.onContextLost(), onRestored: () => this.onContextRestored(),
    });

    // 貼圖解析度：iPhone 2 倍、一般螢幕 1.25～2 倍（與渲染倍率無關，之後不再重畫）
    this.assets = new AssetManager(Math.min(2, Math.max(1.25, Math.min(dpr, 2))));
    const steps = buildCatalog(this.assets);
    for (let i = 0; i < steps.length; i++) { await progress(10 + (i / steps.length) * 70, steps[i].label); steps[i].run(); }
    this.assets.finalize();
    await progress(85, '擺放場景…');

    this.scene = new WorldScene(this.state, this.assets);
    this.world.addChild(this.scene.root);
    this.renderer.app.stage.addChild(this.world);
    this.camera = new Camera(this.world);
    const b = this.scene.worldBounds();
    this.camera.setBounds(b.x0, b.y0, b.x1, b.y1);
    this.camera.setView(this.renderer.width, this.renderer.height);
    const c = this.scene.center();
    this.camera.set(c.x, c.y, this.renderer.width < 600 ? 0.72 : 1);

    // 讀存檔（讀完才允許寫入）
    const saved = this.saves.load();
    if (saved) { this.camera.set(saved.camera.x, saved.camera.y, saved.camera.zoom); this.state.restore(saved.panda); this.playTime = saved.playTime; }
    this.saves.markLoaded();

    this.input = new InputSystem(this.renderer.app.canvas, this.camera);
    this.loop = new GameLoop({
      update: dt => { this.state.update(dt); this.playTime += dt; },
      render: () => this.renderFrame(),
      frame: (interval, now) => this.quality.sample(interval, now),
    });
    this.perf = new PerfMonitor(() => this.snapshot());
    this.bindLifecycle();
    await progress(100, '完成！');
    this.renderFrame();
    this.loop.start();
  }

  private renderFrame() {
    this.scene.sync();
    if (this.camera.dirty || this.state.pandaMoved) { this.scene.culling.update(this.camera.viewRect()); this.camera.dirty = false; }
    this.renderer.render();
  }

  private applyResolution(res: number) {
    this.renderer.resize(this.renderer.width, this.renderer.height, res);
  }

  private onResize = () => {
    const { w, h } = this.renderer.measure(this.host);
    if (this.renderer.resize(w, h)) { this.camera.setView(w, h); this.renderFrame(); }
  };

  private bindLifecycle() {
    const ro = new ResizeObserver(this.onResize); ro.observe(this.host);
    window.visualViewport?.addEventListener('resize', this.onResize);
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) { this.loop.stop(); this.persist(); }
      else if (!this.renderer.contextLost) { this.quality.reset(); this.quality.retryCap(); this.loop.start(); }
    });
    window.addEventListener('pagehide', () => this.persist());
    this.saveTimer = window.setInterval(() => this.persist(), 10000);
  }

  private onContextLost() {
    this.loop?.stop();
    this.showNotice('畫面重新連接中…');
    this.quality?.pressure();   // 多半是記憶體壓力，先降一級畫質
  }
  private onContextRestored() {
    this.hideNotice();
    this.quality.reset(); this.quality.retryCap();
    this.camera.dirty = true;
    if (!document.hidden) this.loop.start();
  }

  private showNotice(t: string) { this.notice.textContent = t; this.notice.hidden = false; }
  private hideNotice() { this.notice.hidden = true; }

  /** 完整釋放（離開遊戲或重新初始化時用）：停止循環、移除事件、釋放貼圖與 WebGL */
  destroy() {
    this.persist();
    this.loop?.stop();
    clearInterval(this.saveTimer);
    this.input?.destroy();
    this.perf?.destroy();
    this.assets?.destroy();
    this.renderer.app.destroy(true, { children: true });
  }

  persist() {
    if (!this.camera) return;
    this.saves.save({ camera: { x: this.camera.focusX, y: this.camera.focusY, zoom: this.camera.zoom }, panda: this.state.snapshot(), playTime: Math.floor(this.playTime) });
  }

  snapshot() {
    const s = this.loop?.stats() ?? { fps: 0, avgMs: 0, p95Ms: 0, cpuMs: 0 };
    const mem = (performance as unknown as { memory?: { usedJSHeapSize: number } }).memory;
    return {
      ...s, dpr: this.renderer.resolution, dprCap: this.quality?.cap ?? 0,
      pixels: `${Math.round(this.renderer.width * this.renderer.resolution)}×${Math.round(this.renderer.height * this.renderer.resolution)}`,
      webgl: this.renderer.webglVersion, visible: this.scene?.culling.visible ?? 0, sprites: this.scene?.spriteCount ?? 0,
      atlasMb: this.assets?.stats.mb ?? 0, gpuTextures: this.renderer.gpuTextures,
      heapMb: mem ? mem.usedJSHeapSize / 1048576 : null,
      lost: this.renderer.lostCount, restored: this.renderer.restoredCount, qualityChanges: this.quality?.changes ?? 0,
    };
  }
}
