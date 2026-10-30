import { Container } from 'pixi.js';
import { AssetManager } from '../assets/AssetManager';
import { buildCatalog } from '../assets/catalog';
import { Music } from '../audio/Music';
import { PerfMonitor } from '../debug/PerfMonitor';
import { ITEM, START_COINS, START_FEED } from '../game/items';
import { Camera } from '../render/Camera';
import { QualityManager } from '../render/QualityManager';
import { Renderer } from '../render/Renderer';
import { SAVE_KEY, SaveSystem } from '../save/SaveSystem';
import { InputSystem } from '../systems/InputSystem';
import { Hud } from '../ui/Hud';
import { WorldScene } from '../world/WorldScene';
import { WorldState } from '../world/WorldState';
import { GameLoop } from './GameLoop';

export const BUILD = '2.0.0-alpha.2';
const IS_TOUCH = (() => { try { return matchMedia('(pointer:coarse)').matches; } catch { return false; } })();
const IS_IOS = /iP(hone|ad|od)/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

type Progress = (pct: number, label: string) => Promise<void>;

/** 遊戲初始化與生命週期（開場、背景切換、Context 遺失、離開頁面），以及介面與遊戲之間的操作 */
export class Game {
  readonly build = BUILD;
  readonly renderer = new Renderer();
  readonly state = new WorldState();
  readonly saves = new SaveSystem();
  readonly music = new Music();
  assets!: AssetManager;
  scene!: WorldScene;
  camera!: Camera;
  quality!: QualityManager;
  loop!: GameLoop;
  input!: InputSystem;
  perf!: PerfMonitor;
  hud!: Hud;
  /** 正在擺放的玩具（儲藏室拿出來的） */
  placing: string | null = null;
  private world = new Container();
  private saveTimer = 0;
  private hudTimer = 0;
  private dt = 0;

  constructor(private host: HTMLElement, private notice: HTMLElement) {}

  async boot(progress: Progress) {
    const dpr = window.devicePixelRatio || 1;
    this.quality = new QualityManager(dpr, IS_IOS || IS_TOUCH, res => this.applyResolution(res));
    await progress(4, '啟動 WebGL…');
    await this.renderer.init(this.host, this.quality.level, {
      onLost: () => this.onContextLost(), onRestored: () => this.onContextRestored(),
    });

    // 貼圖解析度：iPhone 2 倍、一般螢幕 1.25～2 倍（與渲染倍率無關，之後不再重畫）
    this.assets = new AssetManager(Math.min(2, Math.max(1.25, Math.min(dpr, 2))));
    const steps = buildCatalog(this.assets);
    for (let i = 0; i < steps.length; i++) { await progress(8 + (i / steps.length) * 76, steps[i].label); steps[i].run(); }
    this.assets.finalize();
    await progress(88, '擺放場景…');

    // 讀存檔（讀完才允許寫入）；第一次進入給一隻熊貓
    const saved = this.saves.load(START_COINS, START_FEED);
    if (saved) this.state.restore(saved.world); else this.state.newGame();

    this.scene = new WorldScene(this.state, this.assets);
    this.world.addChild(this.scene.root);
    this.renderer.app.stage.addChild(this.world);
    this.camera = new Camera(this.world);
    const b = this.scene.worldBounds();
    this.camera.setBounds(b.x0, b.y0, b.x1, b.y1);
    this.camera.setView(this.renderer.width, this.renderer.height);
    const c = this.scene.center();
    this.camera.set(c.x, c.y, this.renderer.width < 600 ? 0.72 : 1);
    if (saved) this.camera.set(saved.camera.x, saved.camera.y, saved.camera.zoom);
    this.saves.markLoaded();
    if (this.saves.migrated) this.persist();

    this.hud = new Hud(this);
    this.input = new InputSystem(this.renderer.app.canvas, this.camera);
    this.input.onTap = (x, y) => this.onTap(x, y);
    this.input.onFirstTouch = () => { this.music.unlock(); };
    this.loop = new GameLoop({
      update: dt => { this.state.update(dt); this.dt += dt; },
      render: () => this.renderFrame(),
      frame: (interval, now) => this.quality.sample(interval, now),
    });
    this.perf = new PerfMonitor(() => this.snapshot());
    this.bindLifecycle();
    await progress(100, '完成！');
    this.renderFrame();
    this.loop.start();
    this.hud.update(true);
    // 瀏覽器允許的話直接播音樂；被擋住就提示點一下
    window.setTimeout(() => { this.music.unlock(); window.setTimeout(() => { if (this.music.blocked) this.hud.toast('🎵 點一下畫面就會開始播放音樂', 3000); }, 700); }, 300);
  }

  private renderFrame() {
    const dt = this.dt; this.dt = 0;
    this.state.musicOn = this.music.playing;
    this.scene.sync(dt);
    // 一次性事件：提示文字交給介面，其餘（金幣、愛心）由場景處理
    const fx = this.state.fx;
    if (fx.length) { for (const e of fx) if (e.kind === 'toast') this.hud.toast(e.text, 2600); fx.length = 0; }
    this.scene.culling.update(this.camera.viewRect()); this.camera.dirty = false;
    this.renderer.render();
    this.hud.updateSay();
  }

  // ---------- 操作 ----------
  private onTap(x: number, y: number) {
    this.hud.hideHint();
    const hit = this.scene.hitTest(x, y);
    if (this.placing) {
      if (hit.kind === 'tile' && this.state.placeToy(this.placing, hit.tx, hit.ty)) {
        const it = ITEM[this.placing]; this.placing = null;
        this.hud.toast(`${it.e} ${it.n} 放好了`); this.persist();
      } else this.hud.toast('這裡放不下，換個空草地吧');
      this.hud.update(true); return;
    }
    if (hit.kind === 'animal') { this.scene.selected = { kind: 'animal', id: hit.id }; this.state.talk(hit.id); this.hud.showSay(hit.id); }
    else if (hit.kind === 'toy') this.scene.selected = { kind: 'toy', id: hit.id };
    else if (hit.kind === 'trough') { const r = this.pour(); this.hud.toast(r.msg); this.scene.selected = null; }
    else this.scene.selected = null;
    this.hud.update(true);
  }

  buy(k: string) { const r = this.state.buy(k); if (r.ok) this.persist(); return r; }
  pour() { const r = this.state.pour(); if (r.ok) this.persist(); return r; }
  startPlacing(k: string) { this.placing = k; this.scene.selected = null; this.hud.toast('在草地上點一下放置', 2200); this.hud.update(true); }
  cancelPlacing() { this.placing = null; this.hud.update(true); }
  pickupToy(id: number) {
    const t = this.state.toys.find(x => x.id === id); this.state.pickupToy(id); this.scene.selected = null;
    if (t) this.hud.toast(`${ITEM[t.k].n} 收回儲藏室了`); this.persist(); this.hud.update(true);
  }
  release(id: number) {
    const a = this.state.animals.find(x => x.id === id); this.state.release(id); this.scene.selected = null;
    if (a) this.hud.toast(`${a.name}回家了，謝謝你的照顧`); this.persist(); this.hud.update(true);
  }
  setMusic(n: number) { this.music.play(n); this.hud.refreshMusic(); }
  resetGame() {
    try { localStorage.removeItem(SAVE_KEY); } catch { /* 忽略 */ }
    this.saves.loaded = false;   // 重新載入前不再寫入
    location.reload();
  }

  // ---------- 生命週期 ----------
  private applyResolution(res: number) { this.renderer.resize(this.renderer.width, this.renderer.height, res); }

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
    this.saveTimer = window.setInterval(() => this.persist(), 8000);
    this.hudTimer = window.setInterval(() => this.hud.update(), 250);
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
    clearInterval(this.saveTimer); clearInterval(this.hudTimer);
    this.input?.destroy();
    this.perf?.destroy();
    this.assets?.destroy();
    this.renderer.app.destroy(true, { children: true });
  }

  persist() {
    if (!this.camera) return;
    this.saves.save({ camera: { x: this.camera.focusX, y: this.camera.focusY, zoom: this.camera.zoom }, world: this.state.snapshot() });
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
