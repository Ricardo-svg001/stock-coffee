import { expect, Page, test } from '@playwright/test';

/* eslint-disable @typescript-eslint/no-explicit-any */
const URL = '/panda';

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
      const g = (window as any).__pp.game, layer = g.scene.objects, p = g.state.animals[0], pv = g.scene['animals'].get(p.id).sprite;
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
  test.setTimeout(1_800_000);   // 軟體模擬的 WebGL 繪製大畫面很慢（桌面尺寸加上建築後更慢）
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

// ---------- 2.0 alpha：商店、物品、餵食、其他動物、對話、音樂 ----------
const game = (page: Page) => page.evaluate(() => {
  const g = (window as any).__pp.game, s = g.state;
  return { coins: s.coins, feed: s.feed, trough: s.trough, animals: s.animals.map((a: any) => a.kind), toys: s.toys.map((t: any) => t.k), inv: { ...s.inv } };
});

test('新玩家：起始 30,000 金幣、一隻熊貓、60 份飼料', async ({ page }) => {
  await boot(page);
  const s = await game(page);
  expect(s.coins).toBe(30000);
  expect(s.animals).toEqual(['panda']);
  expect(s.feed).toBe(60);
  await expect(page.locator('#hCoin')).toHaveText('30,000');
});

test('商店：買動物、玩具、飼料，金幣正確扣除；錢不夠會拒絕', async ({ page }) => {
  await boot(page);
  await page.click('#bShop');
  await page.click('#pTabs button[data-t=animal]');
  await page.click('.card[data-k=rabbit]');                    // 800
  await page.click('#bShop'); await page.click('#pTabs button[data-t=toy]');
  await page.click('.card[data-k=teddy]');                     // 50（常駐商品；精選商品每天換，不適合拿來測）
  await page.click('#pTabs button[data-t=feed]');
  await page.click('.card[data-k=feedL]');                     // 180，飼料 +100
  let s = await game(page);
  expect(s.coins).toBe(30000 - 800 - 50 - 180);
  expect(s.animals).toEqual(['panda', 'rabbit']);
  expect(s.inv).toEqual({ teddy: 1 });
  expect(s.feed).toBe(160);
  const r = await page.evaluate(() => { const st = (window as any).__pp.game.state; st.coins = 100; return st.buy('deer'); });
  expect(r.ok).toBe(false);
  s = await game(page);
  expect(s.animals.length).toBe(2);
});

test('儲藏室：拿出玩具放到草地、收回儲藏室；糧食槽旁邊不能放', async ({ page }) => {
  await boot(page);
  const r = await page.evaluate(() => {
    const st = (window as any).__pp.game.state;
    st.buy('teddy');
    const nearTrough = st.placeToy('teddy', 6, 7);            // 糧食槽在 (6,8)
    let spot: number[] | null = null;
    for (let ty = 3; ty < 11 && !spot; ty++) for (let tx = 3; tx < 11 && !spot; tx++) if (st.isFree(tx, ty) && Math.abs(tx - 6) + Math.abs(ty - 8) > 2) spot = [tx, ty];
    const placed = st.placeToy('teddy', spot![0], spot![1]);
    const blocked = !st.isFree(spot![0], spot![1]);
    const id = st.toys[0].id; st.pickupToy(id);
    return { nearTrough, placed, blocked, back: st.inv.teddy, toys: st.toys.length };
  });
  expect(r.nearTrough).toBe(false);
  expect(r.placed).toBe(true);
  expect(r.blocked).toBe(true);
  expect(r.back).toBe(1);
  expect(r.toys).toBe(0);
});

test('餵食：肚子餓會去糧食槽吃，飼料減少、飽食度上升、吃飽產生金幣', async ({ page }) => {
  await boot(page);
  const r = await page.evaluate(() => {
    const g = (window as any).__pp.game, st = g.state; g.loop.stop();
    st.buy('cat'); for (const a of st.animals) a.sat = 45;
    const t0 = st.trough, c0 = st.coins; let ate = false;
    for (let i = 0; i < 60 * 30; i++) { st.update(1 / 60); if (st.animals.some((a: any) => a.mode === 'eat')) ate = true; }
    const out = { ate, troughUsed: t0 - st.trough, sats: st.animals.map((a: any) => a.sat), coins: st.coins - c0 };
    g.loop.start(); return out;
  });
  expect(r.ate).toBe(true);
  expect(r.troughUsed).toBeGreaterThan(5);
  for (const v of r.sats) expect(v).toBeGreaterThan(70);
  expect(r.coins).toBeGreaterThan(0);
  // 介面上的倒飼料
  await page.evaluate(() => { (window as any).__pp.game.state.trough = 10; });
  await page.click('#bPour');
  expect((await game(page)).trough).toBe(35);
});

test('點動物：出現對話泡泡與狀態欄（名字、狀態、飽食度、送走）', async ({ page }) => {
  await boot(page);
  const pos = await page.evaluate(() => {
    const g = (window as any).__pp.game, a = g.state.animals[0], v = g.scene['animals'].get(a.id).sprite;
    const b = v.getBounds(); return { x: b.x + b.width / 2, y: b.y + b.height * 0.55 };
  });
  await page.mouse.click(pos.x, pos.y);
  await expect(page.locator('#say')).toBeVisible();
  expect((await page.locator('#say').textContent())!.length).toBeGreaterThan(1);
  const ctx = page.locator('#ctx');
  await expect(ctx).toBeVisible();
  await expect(ctx).toContainText('飽食');
  await expect(ctx.locator('#cRel')).toHaveText('送走');
  await ctx.locator('#cRel').click();
  await expect(ctx.locator('#cRel')).toHaveText('確定送走？');   // 要按兩次才送走
  await ctx.locator('#cRel').click();
  // 離場動畫 0.6 秒（遊戲時間）；軟體模擬的 WebGL 很慢，遊戲時間比實際時間慢，所以等條件成立而不是固定秒數
  await page.waitForFunction(() => (window as any).__pp.game.state.animals.length === 0, null, { timeout: 10_000 });
  expect((await game(page)).animals.length).toBe(0);
});

test('音樂：三首 lofi 曲目，沒有白噪音背景層', async ({ page }) => {
  await boot(page);
  const names = await page.locator('#music button[data-m]').allTextContents();
  expect(names.filter(n => /午後咖啡|竹林小雨|星空夜盤/.test(n)).length).toBe(3);
  const proto = await page.evaluate(() => Object.getOwnPropertyNames(Object.getPrototypeOf((window as any).__pp.game.music)));
  expect(proto.some(n => /ambien/i.test(n))).toBe(false);
});

test('多隻動物下拖曳縮放 300 次：記憶體與貼圖數不持續成長', async ({ page }, info) => {
  test.setTimeout(900_000);
  await boot(page);
  await page.evaluate(() => { const st = (window as any).__pp.game.state; for (const k of ['rabbit', 'cat', 'squirrel', 'fox', 'bear', 'deer', 'rabbit', 'cat', 'panda']) st.buy(k); st.buy('basketball'); });
  await page.waitForTimeout(800);
  const vp = page.viewportSize()!, cx = vp.width / 2, cy = vp.height * 0.15;
  const before = await sceneCounts(page), heap0 = await heapAfterGc(page);
  for (let i = 0; i < 300; i++) {
    if (i % 2 === 0) { await page.mouse.move(cx, cy); await page.mouse.down(); await page.mouse.move(cx + (i % 4 ? 70 : -70), cy + 20, { steps: 3 }); await page.mouse.up(); }
    else if (info.project.name === 'iphone') await pinch(page, cx, vp.height / 2, i % 4 === 1 ? 120 : 200, i % 4 === 1 ? 200 : 120);
    else { await page.mouse.move(cx, vp.height / 2); await page.mouse.wheel(0, i % 4 === 1 ? -120 : 120); }
  }
  await page.waitForTimeout(500);
  const after = await sceneCounts(page), heap1 = await heapAfterGc(page);
  console.log(`[${info.project.name}] 10 animals: heap ${heap0.toFixed(1)} → ${heap1.toFixed(1)} MB, nodes ${before.nodes} → ${after.nodes}, gpu ${before.gpuTextures} → ${after.gpuTextures}`);
  expect(after.nodes).toBe(before.nodes);
  expect(after.gpuTextures).toBeLessThanOrEqual(before.gpuTextures);
  expect(heap1 - heap0).toBeLessThan(5);
});

test('動物只有熊貓和 6 隻角色；舊存檔裡已下架的動物會退還金幣', async ({ page }) => {
  await boot(page);
  await page.click('#bShop');
  await page.click('#pTabs button[data-t=animal]');
  const keys = await page.locator('#pBody .card[data-k]').evaluateAll(els => els.map(e => (e as HTMLElement).dataset.k));
  expect(keys).toEqual(['panda', 'rabbit', 'cat', 'squirrel', 'fox', 'bear', 'deer']);
  await expect(page.locator('#pBody')).toContainText('堅果銀行行長');
  await expect(page.locator('#pBody .card[data-k=fox] .pic')).toBeVisible();
  const r = await page.evaluate(() => {
    const st = (window as any).__pp.game.state;
    const snap = st.snapshot(), c0 = snap.coins;
    snap.animals.push({ kind: 'duck', name: '呱呱', x: 4.5, y: 6.5, sat: 80, size: 1 }, { kind: 'deer', name: '小鹿', x: 5.5, y: 6.5, sat: 80, size: 1 });
    st.restore(snap);
    return { kinds: st.animals.map((a: any) => a.kind), refund: st.coins - c0 };
  });
  expect(r.kinds).toContain('deer');
  expect(r.kinds).not.toContain('duck');
  expect(r.refund).toBe(900);
});

test('建築與地景：商店分頁、放置會佔滿多格並擋路、可收回；存檔後重新進入還在', async ({ page }) => {
  await boot(page);
  await page.click('#bShop');
  const tabs = await page.locator('#pTabs button').allTextContents();
  expect(tabs).toEqual(['玩具', '建築', '地景', '動物', '糧食', '土地']);
  await page.click('#pTabs button[data-t=build]');
  await expect(page.locator('#pBody .card[data-k=pavilion]')).toBeVisible();
  await page.click('#pBody .card[data-k=pavilion]');
  await page.click('#pTabs button[data-t=land]');
  for (const k of ['stonepath', 'pond', 'cherry']) await expect(page.locator(`#pBody .card[data-k=${k}]`)).toBeVisible();
  await page.click('#pBody .card[data-k=stonepath]');
  await page.click('#pClose');
  const r = await page.evaluate(() => {
    const g = (window as any).__pp.game, st = g.state;
    // 找一塊 2×2 空地
    let spot: number[] | null = null;
    for (let y = 1; y < 10 && !spot; y++) for (let x = 1; x < 10 && !spot; x++) if ([0, 1].every(dx => [0, 1].every(dy => st.canBuild(x + dx, y + dy) && !st.animals.some((a: any) => Math.floor(a.x) === x + dx && Math.floor(a.y) === y + dy)))) spot = [x, y];
    const d = st.placeDecor('pavilion', spot![0], spot![1]);
    const blocked = [0, 1].every(dx => [0, 1].every(dy => !st.isFree(d.x + dx, d.y + dy)));
    let path: number[] | null = null;
    for (let y = 1; y < 11 && !path; y++) for (let x = 1; x < 11 && !path; x++) if (st.canBuild(x, y)) path = [x, y];
    const p = st.placeDecor('stonepath', path![0], path![1]);
    return { ok: !!d, blocked, pathWalkable: st.isFree(p.x, p.y), inv: { ...st.inv }, n: st.decors.filter((x: any) => x.k === 'pavilion' || x.k === 'stonepath').length, id: d.id };
  });
  expect(r.ok).toBe(true);
  expect(r.blocked).toBe(true);
  expect(r.pathWalkable).toBe(true);
  expect(r.n).toBe(2);
  expect(r.inv).toEqual({});
  await page.evaluate(() => (window as any).__pp.game.persist());
  await page.reload();
  await page.waitForFunction(() => (window as any).__ppReady === true, null, { timeout: 90_000 });
  const after = await page.evaluate(() => { const st = (window as any).__pp.game.state; return st.decors.map((d: any) => d.k).filter((k: string) => k === 'pavilion' || k === 'stonepath').sort(); });
  expect(after).toEqual(['pavilion', 'stonepath']);
  const back = await page.evaluate(() => { const g = (window as any).__pp.game, st = g.state, d = st.decors.find((x: any) => x.k === 'pavilion'); g.pickupDecor(d.id); return { inv: st.inv.pavilion, free: st.isFree(d.x, d.y) }; });
  expect(back).toEqual({ inv: 1, free: true });
});

test('地圖：竹林減半、4×4 大水池（不能走、有錦鯉）與櫻花樹', async ({ page }) => {
  await boot(page);
  const r = await page.evaluate(() => {
    const g = (window as any).__pp.game, st = g.state;
    const count = (k: string) => st.decors.filter((d: any) => d.k === k).length;
    const pond = st.decors.find((d: any) => d.k === 'bigpond');
    const fish = [...g.scene['decors'].values()].flatMap((v: any) => v.fish);
    return { bamboo: count('bamboo'), trees: count('cherry'), pond: pond && [pond.x, pond.y], pondFree: st.isFree(pond.x + 1, pond.y + 1), fish: fish.length, fx: fish.map((f: any) => f.s.x) };
  });
  // 1.0 地圖約 40 株竹子，現在約一半
  expect(r.bamboo).toBeGreaterThan(10);
  expect(r.bamboo).toBeLessThan(26);
  expect(r.trees).toBeGreaterThanOrEqual(3);
  expect(r.pond).toBeTruthy();
  expect(r.pondFree).toBe(false);
  expect(r.fish).toBeGreaterThanOrEqual(5);
  // 魚會游
  await page.waitForTimeout(1500);
  const fx2 = await page.evaluate(() => [...(window as any).__pp.game.scene['decors'].values()].flatMap((v: any) => v.fish).map((f: any) => f.s.x));
  expect(fx2.some((x: number, i: number) => Math.abs(x - r.fx[i]) > 0.5)).toBe(true);
});

test('地圖預設的竹子、石頭、櫻花樹、大水池都能收回儲藏室，再拿出來擺', async ({ page }) => {
  await boot(page);
  const r = await page.evaluate(() => {
    const g = (window as any).__pp.game, st = g.state, out: Record<string, any> = {};
    for (const k of ['bamboo', 'rock', 'cherry', 'bigpond']) {
      const d = st.decors.find((x: any) => x.k === k);
      if (!d) { out[k] = 'missing'; continue; }
      const { x, y } = d; g.pickupDecor(d.id);
      out[k] = { inv: st.inv[k], free: st.isFree(x, y) };
    }
    // 大水池拿出來放回原處
    let placed = null;
    for (let y = 0; y < 9 && !placed; y++) for (let x = 0; x < 9 && !placed; x++) placed = st.placeDecor('bigpond', x, y);
    out.replaced = !!placed;
    return out;
  });
  for (const k of ['bamboo', 'rock', 'cherry', 'bigpond']) expect(r[k]).toEqual({ inv: 1, free: true });
  expect(r.replaced).toBe(true);
  // 點地圖上的竹子會選取並出現「收回儲藏室」
  const pos = await page.evaluate(() => {
    const g = (window as any).__pp.game, d = g.state.decors.find((x: any) => x.k === 'bamboo');
    g.camera.set(g.scene.sx(d.x + 0.5, d.y + 0.5), g.scene.sy(d.x + 0.5, d.y + 0.5), 1); g.renderFrame();
    return g.scene.tileOnScreen(d.x + 0.5, d.y + 0.5);
  });
  await page.evaluate(() => (window as any).__pp.game.loop.stop());
  await page.mouse.click(pos.x, pos.y);
  await page.evaluate(() => (window as any).__pp.game.loop.start());
  await expect(page.locator('#ctx #cPick')).toBeVisible();
});

test('土地：每次擴建 2 格，上限 20×20，存檔後還是一樣大', async ({ page }) => {
  await boot(page);
  await page.evaluate(() => { (window as any).__pp.game.state.coins = 100000; });
  await page.click('#bShop');
  await page.click('#pTabs button[data-t=landbuy]');
  await page.click('#bLand');
  let r = await page.evaluate(() => { const g = (window as any).__pp.game; return { size: g.state.size, coins: g.state.coins, grass: g.scene['grass'].length }; });
  expect(r).toEqual({ size: 14, coins: 95000, grass: 196 });
  const rest = await page.evaluate(() => { const g = (window as any).__pp.game, out = []; for (let i = 0; i < 4; i++) out.push(g.buyLand().ok); return { out, size: g.state.size, coins: g.state.coins }; });
  expect(rest.out).toEqual([true, true, true, false]);
  expect(rest.size).toBe(20);
  expect(rest.coins).toBe(100000 - 5000 - 10000 - 20000 - 40000);
  // 新土地可以走、可以放東西；四個角都在畫面範圍內（看全島）
  const ok = await page.evaluate(() => { const st = (window as any).__pp.game.state; return st.isFree(19, 19) && st.canBuild(18, 19); });
  expect(ok).toBe(true);
  await page.evaluate(() => (window as any).__pp.game.persist());
  await page.reload();
  await page.waitForFunction(() => (window as any).__ppReady === true, null, { timeout: 90_000 });
  r = await page.evaluate(() => { const g = (window as any).__pp.game; return { size: g.state.size, coins: g.state.coins, grass: g.scene['grass'].length }; });
  expect(r).toEqual({ size: 20, coins: 25000, grass: 400 });
});

test('動物：角色圖拆成部位做動作（走路左右腳輪流、吃飯低頭、眨眼）', async ({ page }) => {
  await boot(page);
  const r = await page.evaluate(() => {
    const g = (window as any).__pp.game, st = g.state; g.loop.stop();
    for (const k of ['rabbit', 'cat', 'squirrel', 'fox', 'bear', 'deer']) st.addAnimal(k);
    g.scene.sync(0);
    const views = [...g.scene['animals'].values()].filter((v: any) => v.rig);
    const out: any = { rigs: views.length, parts: views.map((v: any) => v.rig.root.children.length) };
    const v = views.find((x: any) => x.a.kind === 'fox'), a = v.a, R = v.rig;
    a.mode = 'walk'; a.animT = 0.25; R.pose(a, 0); const s1 = [R['footL'].y, R['footR'].y];
    a.animT = 0.75; R.pose(a, 0); const s2 = [R['footL'].y, R['footR'].y];
    a.mode = 'sit'; R.pose(a, 0); const headSit = R['head'].y;
    a.mode = 'eat'; a.animT = 0.06; R.pose(a, 0); out.eatDown = R['head'].y - headSit;
    a.mode = 'sit'; a.blink = true; R.pose(a, 0); out.blink = R['head'].texture === g.sheet.get('fox_headB');
    const rb = views.find((x: any) => x.a.kind === 'rabbit'); rb.a.mode = 'walk'; rb.a.animT = 0.25; out.hop = rb.rig.pose(rb.a, 0);
    out.steps = [s1, s2]; g.loop.start();
    return out;
  });
  expect(r.rigs).toBe(6);
  for (const n of r.parts) expect(n).toBeGreaterThanOrEqual(4);
  // 左腳抬起時右腳著地，反過來也一樣
  expect(r.steps[0][0]).toBeLessThan(r.steps[0][1]);
  expect(r.steps[1][1]).toBeLessThan(r.steps[1][0]);
  expect(r.eatDown).toBeGreaterThan(1);
  expect(r.blink).toBe(true);
  expect(r.hop).toBeGreaterThan(5);
});

test('視角：任意角度旋轉與俯角，點擊位置都對得上；按鈕每次轉 45°；存檔記得視角', async ({ page }) => {
  await boot(page);
  const bad = await page.evaluate(() => {
    const g = (window as any).__pp.game, sc = g.scene; let bad = 0;
    for (const [ang, pit] of [[0, 30], [17, 30], [45, 40], [133, 22], [-100, 55], [200, 30]]) {
      g.setView((ang * Math.PI) / 180, pit);
      for (let y = 0; y < 12; y++) for (let x = 0; x < 12; x++) { const p = sc.tileOnScreen(x + 0.5, y + 0.5), t = sc.tileAt(p.x, p.y); if (!t || t.tx !== x || t.ty !== y) bad++; }
    }
    g.setView(0, 30);
    return bad;
  });
  expect(bad).toBe(0);
  const angleDeg = () => page.evaluate(() => Math.round(((window as any).__pp.game.scene.angle * 180) / Math.PI));
  const idle = () => page.waitForFunction(() => !(window as any).__pp.game.viewBusy, null, { timeout: 20_000 });
  await page.click('#bRotR'); await idle();
  expect(await angleDeg()).toBe(45);
  await page.click('#bRotR'); await idle();
  await page.click('#bRotL'); await idle();
  await page.click('#bRotL'); await idle();
  await page.click('#bRotL'); await idle();
  expect(await angleDeg()).toBe(-45);
  // 俯角：雙指一起往上滑
  const vp = page.viewportSize()!;
  if (vp.width < 600) {
    const cdp = await page.context().newCDPSession(page);
    const pts = (y: number) => [{ x: vp.width / 2 - 60, y, id: 1 }, { x: vp.width / 2 + 60, y, id: 2 }];
    const p0 = await page.evaluate(() => (window as any).__pp.game.scene.pitch);
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: pts(500) });
    for (let i = 1; i <= 8; i++) await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: pts(500 - i * 12) });
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await cdp.detach();
    expect(await page.evaluate(() => (window as any).__pp.game.scene.pitch)).toBeGreaterThan(p0 + 5);
  }
  // 沒有重建場景；物件仍然依深度排好
  const s = await page.evaluate(() => { const g = (window as any).__pp.game; g.renderer.render(); return { sorted: g.scene.sorter.isSorted(), pitch: g.scene.pitch }; });
  expect(s.sorted).toBe(true);
  await page.evaluate(() => (window as any).__pp.game.persist());
  await page.reload();
  await page.waitForFunction(() => (window as any).__ppReady === true, null, { timeout: 90_000 });
  expect(await angleDeg()).toBe(-45);
  expect(await page.evaluate(() => (window as any).__pp.game.scene.pitch)).toBeCloseTo(s.pitch, 1);
  await page.click('#bHome'); await idle();
  expect(await angleDeg()).toBe(0);
  expect(await page.evaluate(() => (window as any).__pp.game.scene.pitch)).toBe(30);
});

test('左上角資訊可以點金幣收起、展開，記得上次的選擇', async ({ page }, info) => {
  await boot(page);
  const box = page.locator('#hudbox');
  const phone = info.project.name === 'iphone';
  // 手機預設收起（只留金幣，不擋效能面板），桌面預設展開
  await expect(box).toHaveClass(phone ? /min/ : /^(?!.*min).*$/);
  await page.click('#hCoinChip');
  await expect(box).toHaveClass(phone ? /^(?!.*min).*$/ : /min/);
  await expect(page.locator('#hTime')).toBeVisible({ visible: phone });
  await page.reload();
  await page.waitForFunction(() => (window as any).__ppReady === true, null, { timeout: 90_000 });
  await expect(page.locator('#hudbox')).toHaveClass(phone ? /^(?!.*min).*$/ : /min/);
});

test('縮放：可以縮小到整座島放進畫面', async ({ page }) => {
  await boot(page);
  await page.click('#bFit');
  const r = await page.evaluate(() => {
    const g = (window as any).__pp.game, w = g.renderer.width, h = g.renderer.height, sc = g.scene;
    const corners = [[0, 0], [12, 0], [0, 12], [12, 12]].map(([x, y]) => sc.tileOnScreen(x, y));
    return { zoom: g.camera.zoom, min: g.camera.minZoom, inside: corners.every((p: any) => p.x >= 0 && p.x <= w && p.y >= 0 && p.y <= h) };
  });
  expect(r.zoom).toBeCloseTo(r.min, 5);
  expect(r.inside).toBe(true);
});

test('天氣：晴天、日落、月夜、銀河、雷雨都能切換，島上色調跟著變，存檔記得', async ({ page }) => {
  const errors = await boot(page);
  const names = await page.locator('#weather button').allTextContents();
  for (const n of ['自動', '晴天', '日落', '月夜', '銀河', '雷雨']) expect(names.some(x => x.includes(n))).toBe(true);
  const tints: Record<string, number> = {};
  for (const k of ['day', 'sunset', 'moon', 'galaxy', 'storm']) {
    await page.click('#bWeather');
    await page.click(`#weather button[data-w=${k}]`);
    tints[k] = await page.evaluate(() => (window as any).__pp.game.world.tint);
  }
  expect(new Set(Object.values(tints)).size).toBe(5);
  const rain = await page.evaluate(() => (window as any).__pp.game.weather['rain'].filter((r: any) => r.s.visible).length);
  expect(rain).toBeGreaterThan(50);
  // 天空畫在島後面的 2D 畫布，已經畫好（不是空白）
  const sky = await page.evaluate(() => { const c = document.getElementById('sky') as HTMLCanvasElement; const d = c.getContext('2d')!.getImageData(c.width / 2, 2, 1, 1).data; return { w: c.width, a: d[3] }; });
  expect(sky.w).toBeGreaterThan(100);
  expect(sky.a).toBe(255);
  await page.evaluate(() => (window as any).__pp.game.persist());
  await page.reload();
  await page.waitForFunction(() => (window as any).__ppReady === true, null, { timeout: 90_000 });
  expect(await page.evaluate(() => (window as any).__pp.game.weather.mode)).toBe('storm');
  expect(errors).toEqual([]);
});

test('新建築：森林小木屋（2×2）與橡果蜂蜜小舖（3×3）用提供的圖，可放置、擋路、收回', async ({ page }) => {
  await boot(page);
  await page.evaluate(() => { (window as any).__pp.game.state.coins = 20000; });
  await page.click('#bShop');
  await page.click('#pTabs button[data-t=build]');
  for (const k of ['cabin', 'acornshop']) {
    await expect(page.locator(`#pBody .card[data-k=${k}] .pic`)).toBeVisible();
    await page.click(`#pBody .card[data-k=${k}]`);
  }
  await page.click('#pClose');
  const r = await page.evaluate(() => {
    const g = (window as any).__pp.game, st = g.state, out: any = {};
    for (const [k, n] of [['cabin', 2], ['acornshop', 3]] as [string, number][]) {
      let d = null;
      for (let y = 0; y < 12 - n && !d; y++) for (let x = 0; x < 12 - n && !d; x++) d = st.placeDecor(k, x, y);
      if (!d) { out[k] = 'no room'; continue; }
      let blocked = 0; for (let y = d.y; y < d.y + n; y++) for (let x = d.x; x < d.x + n; x++) if (!st.isFree(x, y)) blocked++;
      g.scene.sync(0);
      const v = g.scene['decors'].get(d.id);
      out[k] = { blocked, fromSheet: v.sprite.texture === g.buildings.get(k) };
    }
    return out;
  });
  expect(r.cabin).toEqual({ blocked: 4, fromSheet: true });
  expect(r.acornshop).toEqual({ blocked: 9, fromSheet: true });
  const back = await page.evaluate(() => { const g = (window as any).__pp.game, st = g.state, d = st.decors.find((x: any) => x.k === 'acornshop'); g.pickupDecor(d.id); return st.inv.acornshop; });
  expect(back).toBe(1);
});
