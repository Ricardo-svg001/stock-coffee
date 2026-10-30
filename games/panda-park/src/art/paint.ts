// 從原版熊貓樂園移植的繪圖工具（配色、打光、陰影保持一致）。
// 只在開場產生 Texture Atlas 時使用，遊戲進行中不會呼叫。

export type Ctx = CanvasRenderingContext2D;
export type RGB = [number, number, number];

export const TAU = Math.PI * 2;
export const clamp = (x: number, a: number, b: number) => (x < a ? a : x > b ? b : x);
export const lerp = (a: number, b: number, t: number) => a + (b - a) * t;
export const smooth = (a: number, b: number, x: number) => {
  const t = clamp((x - a) / (b - a), 0, 1);
  return t * t * (3 - 2 * t);
};

export function mulberry32(seed: number): () => number {
  let a = seed;
  return () => {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const hexCache = new Map<string, RGB>();
export function hx(h: string | RGB): RGB {
  if (Array.isArray(h)) return h;
  const hit = hexCache.get(h);
  if (hit) return hit;
  if (h[0] === 'r') {   // 'rgb(…)' 或 'rgba(…)'：原版的背面竹葉會傳這種格式進來
    const m = h.match(/[\d.]+/g) || ['0', '0', '0'];
    const c: RGB = [+m[0], +m[1], +m[2]];
    hexCache.set(h, c);
    return c;
  }
  const s = h.replace('#', '');
  const c: RGB = [parseInt(s.slice(0, 2), 16), parseInt(s.slice(2, 4), 16), parseInt(s.slice(4, 6), 16)];
  hexCache.set(h, c);
  return c;
}
export function cs(c: RGB, a?: number): string {
  return a === undefined || a >= 1
    ? `rgb(${c[0] | 0},${c[1] | 0},${c[2] | 0})`
    : `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`;
}
export function mixc(a: string | RGB, b: string | RGB, t: number): RGB {
  const x = hx(a), y = hx(b);
  return [x[0] + (y[0] - x[0]) * t, x[1] + (y[1] - x[1]) * t, x[2] + (y[2] - x[2]) * t];
}
const WHITE: RGB = [255, 253, 246];
const DARK: RGB = [34, 30, 46];
export const lt = (h: string | RGB, t: number, a?: number) => cs(mixc(h, WHITE, t), a);
export const dk = (h: string | RGB, t: number, a?: number) => cs(mixc(h, DARK, t), a);
export const col = (h: string | RGB, a?: number) => cs(hx(h), a);

/** 左上打光的徑向漸層球體 */
export function ball(c: Ctx, x: number, y: number, rx: number, ry: number, base: string | RGB, hl = 0.42, dkA = 0.32, rot = 0) {
  const r = Math.max(rx, ry);
  const g = c.createRadialGradient(x - rx * 0.36, y - ry * 0.42, r * 0.04, x - rx * 0.08, y - ry * 0.1, r * 1.1);
  g.addColorStop(0, lt(base, hl)); g.addColorStop(0.45, col(base)); g.addColorStop(1, dk(base, dkA));
  c.fillStyle = g; c.beginPath(); c.ellipse(x, y, rx, ry, rot, 0, TAU); c.fill();
}

export function softShadow(c: Ctx, x: number, y: number, rx: number, ry: number, a: number, colr: RGB = [38, 62, 30]) {
  if (rx <= 0 || ry <= 0) return;
  c.save(); c.translate(x, y); c.scale(1, ry / rx);
  const g = c.createRadialGradient(0, 0, 0, 0, 0, rx);
  g.addColorStop(0, cs(colr, a)); g.addColorStop(0.55, cs(colr, a * 0.55)); g.addColorStop(1, cs(colr, 0));
  c.fillStyle = g; c.beginPath(); c.arc(0, 0, rx, 0, TAU); c.fill(); c.restore();
}

/** 一次性調色：輕微提高對比與飽和度（與原版相同參數） */
export function gradePixels(d: Uint8ClampedArray, sat = 1.12, con = 1.06) {
  for (let i = 0; i < d.length; i += 4) {
    if (d[i + 3] === 0) continue;
    let r = d[i], g = d[i + 1], b = d[i + 2];
    const l = 0.299 * r + 0.587 * g + 0.114 * b;
    r = l + (r - l) * sat; g = l + (g - l) * sat; b = l + (b - l) * sat;
    d[i] = (r - 128) * con + 128; d[i + 1] = (g - 128) * con + 128; d[i + 2] = (b - 128) * con + 128;
  }
}

export function leaf(c: Ctx, x: number, y: number, len: number, a: number, w: number, base: string | RGB) {
  const tx = x + Math.cos(a) * len, ty = y + Math.sin(a) * len, nx = -Math.sin(a) * w, ny = Math.cos(a) * w;
  const mx = x + Math.cos(a) * len * 0.38, my = y + Math.sin(a) * len * 0.38;
  const g = c.createLinearGradient(x, y, tx, ty);
  g.addColorStop(0, dk(base, 0.12)); g.addColorStop(0.5, lt(base, 0.12)); g.addColorStop(1, lt(base, 0.3));
  c.fillStyle = g; c.beginPath(); c.moveTo(x, y);
  c.quadraticCurveTo(mx + nx, my + ny, tx, ty); c.quadraticCurveTo(mx - nx, my - ny, x, y); c.fill();
  c.strokeStyle = lt(base, 0.4, 0.45); c.lineWidth = w * 0.18; c.beginPath(); c.moveTo(x, y);
  c.lineTo(lerp(x, tx, 0.85), lerp(y, ty, 0.85)); c.stroke();
}
