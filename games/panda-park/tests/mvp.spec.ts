import { expect, Page, test } from '@playwright/test';

/* eslint-disable @typescript-eslint/no-explicit-any */
const URL = '/panda/next/';

async function boot(page: Page) {
  const errors: string[] = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  await page.goto(URL);
  await page.waitForFunction(() => (window as any).__ppReady === true, null, { timeout: 90_000 });
  return errors;
}
const snap = (page: Page) => page.evaluate(() => (window as any).__pp.game.snapshot());
const heapAfterGc = (page: Page) => page.evaluate(async () => {
  for (let i = 0; i < 3; i++) { (window as any).gc?.(); await new Promise(r => setTimeout(r, 50)); }
  return ((performance as any).memory?.usedJSHeapSize ?? 0) / 1048576;
});
const sceneCounts = (page: Page) => page.evaluate(() => {
  const g = (window as any).__pp.game;
  let n = 0; const walk = (c: any) => { n++; for (const ch of c.children) walk(ch); };
  walk(g.renderer.app.stage);
  return { nodes: n, gpuTextures: g.renderer.gpuTextures, sprites: g.scene.spriteCount };
});

/** 把 WebGL 畫面複製出來，回傳畫面中央附近的綠色像素比例（確認真的有畫出草地） */
const greenRatio = (page: Page) => page.evaluate(() => {
  const g = (window as any).__pp.game, src: HTMLCanvasElement = g.renderer.app.canvas;
  g.renderer.render();
  const c = document.createElement('canvas'); c.width = 200; c.height = 200;
  const x = c.getContext('2d')!;
  x.drawImage(src, src.width / 2 - 100, src.height / 2 - 100, 200, 200, 0, 0, 200, 200);
  const d = x.getImageData(0, 0, 200, 200).data; let green = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 200 && d[i + 1] > d[i] + 15 && d[i + 1] > d[i + 2] + 15) green++;
  return green / (d.length / 4);
});

async function pinch(page: Page, cx: number, cy: number, from: number, to: number) {
  const cdp = await page.context().newCDPSession(page);
  const pts = (d: number) => [{ x: cx - d / 2, y: cy, id: 1 }, { x: cx + d / 2, y: cy, id: 2 }];
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: pts(from) });
  for (let i = 1; i <= 4; i++) await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: pts(from + ((to - from) * i) / 4) });
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await cdp.detach();
}

test('初次進入：WebGL 2、場景與熊貓都出現、沒有錯誤', async ({ page }) => {
  const errors = await boot(page);
  const s = await snap(page);
  expect(s.webgl).toBe(2);
  expect(s.sprites).toBeGreaterThan(150);
  expect(s.visible).toBeGreaterThan(0);
  // 視野裁切：放大到最大後，畫面外的物件不可見
  await page.evaluate(() => { const g = (window as any).__pp.game; g.camera.set(g.camera.focusX, g.camera.focusY, g.camera.maxZoom); });
  await page.waitForTimeout(300);
  const zoomed = await snap(page);
  expect(zoomed.visible).toBeLessThan(zoomed.sprites);
  expect(s.atlasMb).toBeLessThanOrEqual(32);
  expect(await greenRatio(page)).toBeGreaterThan(0.3);
  await expect(page.locator('#perf')).toBeVisible();
  expect(errors).toEqual([]);
});

test('遮擋：物件依落地點深度排序，熊貓前後關係正確', async ({ page }) => {
  await boot(page);
  // 讓熊貓走一段時間，期間反覆檢查排序
  for (let i = 0; i < 6; i++) {
    await page.waitForTimeout(700);
    const r = await page.evaluate(() => {
      const g = (window as any).__pp.game, layer = g.scene.objects, pv = g.scene['panda'], p = g.state.panda;
      g.renderer.render();   // PixiJS 在繪製前依 zIndex 排序
      const ch = layer.children, pi = ch.indexOf(pv);
      let wrong = 0;
      for (let i = 0; i < ch.length; i++) {
        if (i === pi) continue;
        if (ch[i].zIndex < pv.zIndex && i > pi) wrong++;   // 深度較小（較後面）卻畫在熊貓之後
        if (ch[i].zIndex > pv.zIndex && i < pi) wrong++;
      }
      const expected = Math.round((p.x + p.y) * 1000) * 4 + Math.round(p.x * 3);
      return { sorted: g.scene.sorter.isSorted(), wrong, pandaDepthOk: pv.zIndex === expected };
    });
    expect(r.pandaDepthOk).toBe(true);
    expect(r.sorted).toBe(true);
    expect(r.wrong).toBe(0);
  }
});

test('連續拖曳與縮放 500 次：記憶體與貼圖數不持續成長', async ({ page }, info) => {
  test.setTimeout(900_000);   // 軟體模擬的 WebGL 繪製大畫面很慢
  const errors = await boot(page);
  const vp = page.viewportSize()!, cx = vp.width / 2, cy = vp.height / 2;
  const before = await sceneCounts(page), heap0 = await heapAfterGc(page);
  const touch = info.project.name === 'iphone';
  for (let i = 0; i < 500; i++) {
    if (i % 2 === 0) {
      const dx = (i % 4 === 0 ? 1 : -1) * 80;
      await page.mouse.move(cx, cy); await page.mouse.down();
      await page.mouse.move(cx + dx, cy + dx / 3, { steps: 3 }); await page.mouse.up();
    } else if (touch) {
      await pinch(page, cx, cy, i % 4 === 1 ? 120 : 200, i % 4 === 1 ? 200 : 120);
    } else {
      await page.mouse.move(cx, cy); await page.mouse.wheel(0, i % 4 === 1 ? -120 : 120);
    }
  }
  await page.waitForTimeout(500);
  const after = await sceneCounts(page), heap1 = await heapAfterGc(page), s = await snap(page);
  const input = await page.evaluate(() => { const g = (window as any).__pp.game; return { pans: g.input.pans, zooms: g.input.zooms, zoom: g.camera.zoom }; });
  console.log(`[${info.project.name}] heap ${heap0.toFixed(1)} → ${heap1.toFixed(1)} MB, nodes ${before.nodes} → ${after.nodes}, gpu textures ${before.gpuTextures} → ${after.gpuTextures}, pans ${input.pans}, zooms ${input.zooms}`);
  expect(input.zooms).toBeGreaterThan(200);
  expect(after.nodes).toBe(before.nodes);
  expect(after.gpuTextures).toBeLessThanOrEqual(before.gpuTextures);
  expect(heap1 - heap0).toBeLessThan(5);
  expect(s.dpr).toBeGreaterThanOrEqual(1);
  expect(errors).toEqual([]);
});

test('WebGL Context 遺失後可以恢復，畫面重新畫出草地', async ({ page }) => {
  const errors = await boot(page);
  await page.evaluate(() => {
    const gl = (window as any).__pp.game.renderer.app.renderer.gl as WebGLRenderingContext;
    (window as any).__lose = gl.getExtension('WEBGL_lose_context');
    (window as any).__lose.loseContext();
  });
  await page.waitForFunction(() => (window as any).__pp.game.renderer.contextLost === true);
  await expect(page.locator('#notice')).toBeVisible();
  await page.evaluate(() => (window as any).__lose.restoreContext());
  await page.waitForFunction(() => (window as any).__pp.game.renderer.restoredCount === 1, null, { timeout: 10_000 });
  await page.waitForTimeout(800);
  const s = await snap(page);
  expect(s.lost).toBe(1); expect(s.restored).toBe(1);
  expect(await page.evaluate(() => (window as any).__pp.game.loop.running)).toBe(true);
  await expect(page.locator('#notice')).toBeHidden();
  expect(await greenRatio(page)).toBeGreaterThan(0.3);
  expect(errors.filter(e => !/context/i.test(e))).toEqual([]);
});

test('切到背景會暫停並存檔，回前景繼續', async ({ page }) => {
  await boot(page);
  await page.evaluate(() => {
    Object.defineProperty(document, 'hidden', { get: () => true, configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  expect(await page.evaluate(() => (window as any).__pp.game.loop.running)).toBe(false);
  expect(await page.evaluate(() => localStorage.getItem('pandaPark2.v1'))).not.toBeNull();
  await page.evaluate(() => {
    Object.defineProperty(document, 'hidden', { get: () => false, configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  expect(await page.evaluate(() => (window as any).__pp.game.loop.running)).toBe(true);
});

test('存檔：重新進入保留視角；載入中離開不會蓋掉存檔', async ({ page }) => {
  await boot(page);
  await page.evaluate(() => { const g = (window as any).__pp.game; g.camera.set(200, 300, 1.3); g.persist(); });
  const saved = await page.evaluate(() => localStorage.getItem('pandaPark2.v1'));
  void saved;
  // 換頁時前一頁正常存檔一次；之後新頁面還在載入中就離開，存檔不可被改寫
  await page.goto(URL, { waitUntil: 'commit' });
  const baseline = await page.evaluate(() => localStorage.getItem('pandaPark2.v1'));
  const stillLoading = await page.evaluate(() => (window as any).__ppReady !== true);
  await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  expect(stillLoading).toBe(true);
  expect(await page.evaluate(() => localStorage.getItem('pandaPark2.v1'))).toBe(baseline);
  await page.waitForFunction(() => (window as any).__ppReady === true, null, { timeout: 90_000 });
  const cam = await page.evaluate(() => { const c = (window as any).__pp.game.camera; return { z: c.zoom }; });
  expect(cam.z).toBeCloseTo(1.3, 2);
  // 壞掉的存檔不會讓遊戲當掉
  await page.evaluate(() => localStorage.setItem('pandaPark2.v1', '{"v":1,"camera":"壞掉'));
  await page.reload();
  await page.waitForFunction(() => (window as any).__ppReady === true, null, { timeout: 90_000 });
});

test('畫質管理：持續偏慢會降級，恢復流暢後會升回上限', async ({ page }) => {
  await boot(page);
  const r = await page.evaluate(() => {
    const g = (window as any).__pp.game, q = g.quality, out: number[] = [];
    g.loop.stop();                                  // 用模擬的幀間隔驅動
    let t = performance.now();
    const feed = (ms: number, sec: number) => { for (let k = 0; k < (sec * 1000) / ms; k++) { t += ms; q.sample(ms, t); } out.push(q.level); };
    const cap = q.cap;
    feed(40, 5);                                    // 25 FPS
    feed(40, 5);
    const low = q.level;
    feed(16.7, 12);                                 // 回到 60 FPS
    feed(16.7, 12); feed(16.7, 12); feed(16.7, 12);
    g.loop.start();
    return { cap, low, final: q.level, res: g.renderer.resolution, out };
  });
  expect(r.low).toBeLessThan(r.cap);
  expect(r.final).toBe(r.cap);
  expect(r.res).toBe(r.cap);
});
