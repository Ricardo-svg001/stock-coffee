import { AssetManager } from './AssetManager';
import { drawBamboo, drawFlowers, drawRock, drawShoot, drawTuft } from '../art/plants';
import { drawPanda, drawPandaShadow, drawPaws, Eyes, Pose } from '../art/panda';
import { drawBubble, drawCoin, drawEmoji, drawFlash, drawGlyph, drawHeart, drawRing, drawSoapBubble, drawStar, drawTrough, drawWord, EMOJI_FONT, TROUGH_LEVELS } from '../art/props';
import { ITEMS } from '../game/items';
import { drawGrassTile } from '../art/terrain';
import { drawBench, drawFlowerbed, drawHut, drawLanternPost, drawPaifang, drawParasol, drawPavilion, drawStoneLantern } from '../art/buildings';
import { drawBush, drawCattail, drawCherry, drawKoi, drawPond, drawStonePath, MAPLE } from '../art/scenery';
import { LEGACY_UNIT, TILE_H, TILE_W } from '../world/iso';

export const GRASS_VARIANTS = 6;
export const BAMBOO_VARIANTS = 6;
export const BAMBOO_HEIGHTS = [0.38, 0.35, 0.32, 0.29, 0.26, 0.23];
export const WALK_FRAMES = 12;
export const SIT_FRAMES = 8;
export const EAT_FRAMES = 8;
export const HUG_FRAMES = 8;
export const SLEEP_FRAMES = 8;
/** 熊貓在原版的大小係數（PANDA_H × size） */
const PANDA_HEIGHT_LEGACY = 0.125 * 0.72;
/** 熊貓繪圖座標（drawPanda）的 1 單位＝多少世界像素（size＝1 時） */
export const PANDA_UNIT = (PANDA_HEIGHT_LEGACY * LEGACY_UNIT) / 110;

/** 每個步驟是一批精靈；回傳步驟清單讓開場可以逐步更新進度條 */
export function buildCatalog(am: AssetManager): { label: string; run: () => void }[] {
  const S = am.scale, k = LEGACY_UNIT * S;           // 原版繪圖的 k（每原版單位多少貼圖像素）
  const tw = TILE_W * S, th = TILE_H * S, bleed = 1.5;
  const steps: { label: string; run: () => void }[] = [];

  steps.push({ label: '鋪草地…', run: () => {
    for (let i = 0; i < GRASS_VARIANTS; i++) {
      am.add({ name: `grass${i}`, w: tw + 8, h: th + 8, ax: (tw + 8) / 2, ay: (th + 8) / 2, trim: false,
        draw: c => drawGrassTile(c, tw, th, 100 + i * 17, bleed, { flowers: i % 3, pebbles: (i + 1) % 3 }) });
    }
  } });

  steps.push({ label: '種竹子…', run: () => {
    for (let i = 0; i < BAMBOO_VARIANTS; i++) {
      const h = BAMBOO_HEIGHTS[i], W = 0.2 * k, H = (h + 0.07) * k;
      am.add({ name: `bamboo${i}`, w: W, h: H, ax: W / 2, ay: H - 0.03 * k,
        draw: c => drawBamboo(c, k, { h, bend: (i % 2 ? 1 : -1) * (0.012 + i * 0.003), seed: 100 + i }) });
    }
    for (let i = 0; i < 3; i++) {
      const W = 0.12 * k, H = 0.16 * k;
      am.add({ name: `sapling${i}`, w: W, h: H, ax: W / 2, ay: H - 0.03 * k,
        draw: c => drawBamboo(c, k, { h: 0.08 + i * 0.025, bend: 0.004, seed: 200 + i, thick: 0.007 }) });
    }
  } });

  steps.push({ label: '蓋涼亭和竹屋…', run: () => {
    // 建築：尺寸是世界像素 × S，落地點（佔地中心）在 (ax, ay)
    const b = (name: string, w: number, h: number, ay: number, draw: (c: CanvasRenderingContext2D) => void) =>
      am.add({ name, w: w * S, h: h * S, ax: (w * S) / 2, ay: ay * S, grade: [1.06, 1.04], draw });
    b('decor_pavilion', 640, 320, 235, c => drawPavilion(c, S));
    b('decor_hut', 580, 290, 210, c => drawHut(c, S));
    b('decor_paifang', 260, 250, 195, c => drawPaifang(c, S));
    b('decor_stonelantern', 90, 120, 100, c => drawStoneLantern(c, S));
    b('decor_lanternpost', 130, 160, 140, c => drawLanternPost(c, S));
    b('decor_bench', 130, 70, 52, c => drawBench(c, S));
    b('decor_parasol', 150, 160, 130, c => drawParasol(c, S));
    b('decor_flowerbed', 130, 90, 50, c => drawFlowerbed(c, S, k * 0.75, (cc, kk, seed) => drawFlowers(cc, kk, { seed, n: 3 })));
  } });

  steps.push({ label: '挖池塘、種櫻花…', run: () => {
    const g = (name: string, w: number, h: number, draw: (c: CanvasRenderingContext2D) => void) =>
      am.add({ name, w: w * S, h: h * S, ax: (w * S) / 2, ay: (h * S) / 2, trim: false, draw });
    g('decor_pond', 290, 150, c => drawPond(c, S, 1.42, 31, 6));
    g('decor_bigpond', 400, 206, c => drawPond(c, S, 1.98, 47, 10));
    // 錦鯉：三種花色
    const koi: [string, string][] = [['#ff8a3d', '#fff6ec'], ['#fff6ec', '#e8432f'], ['#f7c844', '#fff2c2']];
    koi.forEach(([b, sp], i) => am.add({ name: `koi${i}`, w: 30 * S, h: 14 * S, ax: 15 * S, ay: 7 * S, grade: null, trim: false, draw: c => drawKoi(c, 26 * S, b, sp) }));
    g('decor_stonepath', 136, 72, c => drawStonePath(c, S, 12));
    const tree = (name: string, h: number, seed: number, maple: boolean) => {
      const W = (h / 0.27) * 0.34 * k, H = (h / 0.27) * 0.33 * k;
      am.add({ name, w: W, h: H, ax: W / 2, ay: H - (h / 0.27) * 0.02 * k, draw: c => drawCherry(c, k, { h, seed, pal: maple ? MAPLE : undefined }) });
    };
    tree('decor_cherry', 0.2, 5, false);
    tree('decor_maple', 0.2, 9, true);
    const small = (name: string, ww: number, hh: number, ay: number, draw: (c: CanvasRenderingContext2D) => void) =>
      am.add({ name, w: ww * k, h: hh * k, ax: (ww * k) / 2, ay: ay * k, draw });
    small('decor_bush', 0.1, 0.08, 0.06, c => drawBush(c, k, { r: 0.035, seed: 61 }));
    small('decor_boulder', 0.1, 0.07, 0.05, c => drawRock(c, k, { r: 0.028, two: true, col: '#b7b3a6' }));
    small('rock0', 0.05, 0.04, 0.028, c => drawRock(c, k, { r: 0.012 }));
    small('rock1', 0.06, 0.04, 0.028, c => drawRock(c, k, { r: 0.014, two: true, col: '#bdb6ae' }));
    for (let i = 0; i < 3; i++) small(`cattail${i}`, 0.07, 0.11, 0.1, c => drawCattail(c, k, { seed: 300 + i, n: 3 + i }));
  } });

  steps.push({ label: '擺石頭和小花…', run: () => {
    const small = (name: string, ww: number, hh: number, draw: (c: CanvasRenderingContext2D) => void) =>
      am.add({ name, w: ww * k, h: hh * k, ax: (ww * k) / 2, ay: hh * k * 0.7, draw });
    for (let i = 0; i < 3; i++) small(`flower${i}`, 0.05, 0.04, c => drawFlowers(c, k, { seed: 400 + i, n: 4 + i }));
    for (let i = 0; i < 3; i++) small(`tuft${i}`, 0.03, 0.04, c => drawTuft(c, k, { seed: 500 + i, n: 6 + i * 2, h: 0.014 + i * 0.004 }));
    for (let i = 0; i < 2; i++) small(`shoot${i}`, 0.03, 0.05, c => drawShoot(c, k, { h: 0.024 + i * 0.006 }));
  } });

  steps.push({ label: '叫醒熊貓寶寶…', run: () => {
    // 原版熊貓高 110 繪製單位 → 換算成貼圖像素
    const unit = (PANDA_HEIGHT_LEGACY * LEGACY_UNIT * S) / 110;
    const W = 170 * unit, H = 150 * unit;
    const frame = (name: string, pose: Pose, t: number, eyes: Eyes) =>
      am.add({ name, w: W, h: H, ax: 85 * unit, ay: 140 * unit, grade: [1.06, 1.04],
        draw: c => { c.scale(unit, unit); drawPanda(c, pose, t, eyes); } });
    for (let i = 0; i < WALK_FRAMES; i++) frame(`walk${i}`, 'walk', i / WALK_FRAMES, 'open');
    for (let i = 0; i < SIT_FRAMES; i++) frame(`sit${i}`, 'sit', i / SIT_FRAMES, 'open');
    frame('sitBlink', 'sit', 0, 'blink');
    for (let i = 0; i < EAT_FRAMES; i++) frame(`eat${i}`, 'eat', i / EAT_FRAMES, i >= EAT_FRAMES / 2 ? 'happy' : 'open');
    for (let i = 0; i < HUG_FRAMES; i++) frame(`hug${i}`, 'hug', i / HUG_FRAMES, 'happy');
    for (let i = 0; i < SLEEP_FRAMES; i++) frame(`sleep${i}`, 'sleep', i / SLEEP_FRAMES, 'sleep');
    // 手掌：和熊貓同一個座標系，疊在抱著的東西前面
    for (const w of ['both', 'one'] as const) am.add({ name: w === 'both' ? 'pawsHug' : 'pawOne', w: W, h: H, ax: 85 * unit, ay: 140 * unit, grade: [1.06, 1.04],
      draw: c => { c.scale(unit, unit); drawPaws(c, w); } });
    const sw = 40 * unit, sh = 14 * unit;
    am.add({ name: 'pandaShadow', w: sw * 2 + 4, h: sh * 2 + 4, ax: sw + 2, ay: sh + 2, grade: null,
      draw: c => drawPandaShadow(c, sw, sh) });
  } });
  steps.push({ label: '擺好糧食槽…', run: () => {
    const W = 0.14 * k, H = 0.1 * k;
    TROUGH_LEVELS.forEach((lv, i) => am.add({ name: `trough${i}`, w: W, h: H, ax: W / 2, ay: H - 0.02 * k, draw: c => drawTrough(c, k, lv) }));
    // 小圖示：愛心、金幣、肚子餓泡泡、選取光圈（尺寸是世界像素 × S）
    am.add({ name: 'heart', w: 24 * S, h: 24 * S, ax: 12 * S, ay: 12 * S, grade: null, draw: c => drawHeart(c, 9 * S) });
    am.add({ name: 'coin', w: 24 * S, h: 24 * S, ax: 12 * S, ay: 12 * S, grade: null, draw: c => drawCoin(c, 9 * S) });
    for (const crit of [false, true]) am.add({ name: crit ? 'bubbleCrit' : 'bubble', w: 36 * S, h: 40 * S, ax: 18 * S, ay: 38 * S, grade: null,
      draw: c => drawBubble(c, 34 * S, crit, EMOJI_FONT) });
    // 玩耍特效
    am.add({ name: 'fx_star', w: 20 * S, h: 20 * S, ax: 10 * S, ay: 10 * S, grade: null, draw: c => drawStar(c, 8 * S) });
    am.add({ name: 'fx_note', w: 22 * S, h: 26 * S, ax: 11 * S, ay: 13 * S, grade: null, draw: c => drawGlyph(c, '♪', 20 * S) });
    am.add({ name: 'fx_zzz', w: 22 * S, h: 24 * S, ax: 11 * S, ay: 12 * S, grade: null, draw: c => drawGlyph(c, 'z', 18 * S, '#7d8cc4') });
    am.add({ name: 'fx_bubble', w: 20 * S, h: 20 * S, ax: 10 * S, ay: 10 * S, grade: null, draw: c => drawSoapBubble(c, 8 * S) });
    am.add({ name: 'fx_flash', w: 40 * S, h: 40 * S, ax: 20 * S, ay: 20 * S, grade: null, draw: c => drawFlash(c, 18 * S) });
    am.add({ name: 'fx_ouch', w: 80 * S, h: 30 * S, ax: 40 * S, ay: 15 * S, grade: null, draw: c => drawWord(c, '好痛！', 13 * S, '#d0604f') });
    am.add({ name: 'fx_sneeze', w: 80 * S, h: 30 * S, ax: 40 * S, ay: 15 * S, grade: null, draw: c => drawWord(c, '哈啾！', 13 * S, '#6b5440') });
    am.add({ name: 'fx_hehe', w: 70 * S, h: 30 * S, ax: 35 * S, ay: 15 * S, grade: null, draw: c => drawWord(c, '嘿嘿', 13 * S, '#6b5440') });
    am.add({ name: 'ring', w: 70 * S, h: 38 * S, ax: 35 * S, ay: 19 * S, grade: null, trim: false, draw: c => drawRing(c, 32 * S, 16 * S, 2.2 * S) });
  } });

  steps.push({ label: '準備玩具…', run: () => {
    for (const it of ITEMS) {
      const px = Math.max(24, Math.round(it.h * k * 1.05));
      am.add({ name: `toy_${it.k}`, w: px * 1.7, h: px * 1.7, ax: px * 0.85, ay: px * 1.45, anchor: 'bottom', draw: c => drawEmoji(c, it.e, px) });
    }
  } });

  return steps;
}
