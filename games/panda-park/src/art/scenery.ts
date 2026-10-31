// 地景：櫻花樹、楓樹、灌木、香蒲、荷花（移植自原版）以及 2.0 新增的池塘、石板路。
// 樹木類的 k 與原版相同（每原版單位多少貼圖像素），原點在落地點。
import { ball, clamp, Ctx, dk, lt, mixc, mulberry32, softShadow, TAU } from './paint';
import { Iso } from './buildings';

function rrPath(c: Ctx, x: number, y: number, w: number, h: number, r: number) {
  c.beginPath(); c.moveTo(x + r, y); c.arcTo(x + w, y, x + w, y + h, r); c.arcTo(x + w, y + h, x, y + h, r);
  c.arcTo(x, y + h, x, y, r); c.arcTo(x, y, x + w, y, r); c.closePath();
}

export interface TreePalette { base: string; dark: string; light: string; dots: [string, string] }
export const CHERRY: TreePalette = { base: '#d77ea4', dark: '#e48bb0', light: '#ffc9de', dots: ['rgba(255,244,248,.9)', 'rgba(255,214,230,.9)'] };
export const MAPLE: TreePalette = { base: '#c94a2c', dark: '#d65a32', light: '#ffb05a', dots: ['rgba(255,226,140,.9)', 'rgba(255,170,90,.9)'] };

/** 原版的櫻花樹（換色板即為楓樹） */
export function drawCherry(c: Ctx, k: number, o: { h: number; seed: number; pal?: TreePalette }) {
  const rr = mulberry32(o.seed), H = o.h * k, pal = o.pal ?? CHERRY;
  const fy = -H * 0.5;
  const g = c.createLinearGradient(-H * 0.05, 0, H * 0.05, 0);
  g.addColorStop(0, '#b07f57'); g.addColorStop(0.45, '#8a5a39'); g.addColorStop(1, '#593621');
  c.fillStyle = g; c.beginPath(); c.moveTo(-H * 0.06, 0); c.quadraticCurveTo(-H * 0.03, -H * 0.05, -H * 0.032, -H * 0.2);
  c.lineTo(-H * 0.022, fy); c.lineTo(H * 0.026, fy); c.lineTo(H * 0.034, -H * 0.2); c.quadraticCurveTo(H * 0.035, -H * 0.05, H * 0.065, 0); c.closePath(); c.fill();
  c.strokeStyle = 'rgba(60,35,20,.35)'; c.lineWidth = k * 0.0016;
  for (let i = 0; i < 4; i++) { c.beginPath(); const xx = -H * 0.02 + i * H * 0.013; c.moveTo(xx, -H * 0.03); c.quadraticCurveTo(xx + H * 0.006, -H * 0.2, xx, fy + H * 0.04); c.stroke(); }
  const br = [[-0.17, -0.72], [0.15, -0.75], [0.02, -0.86], [-0.08, -0.62], [0.2, -0.62]];
  c.strokeStyle = '#6d4328';
  for (const b of br) { c.lineWidth = H * 0.024; c.beginPath(); c.moveTo(0, fy); c.quadraticCurveTo(b[0] * H * 0.5, fy - H * 0.08, b[0] * H, b[1] * H); c.stroke(); }
  const cx = 0, cy = -H * 0.74, rx = H * 0.42, ry = H * 0.3, balls: { x: number; y: number; r: number; z: number }[] = [];
  for (let i = 0; i < 70; i++) { const a = rr() * TAU, rad = Math.sqrt(rr()); balls.push({ x: cx + Math.cos(a) * rx * rad * 0.86, y: cy + Math.sin(a) * ry * rad * 0.86, r: H * (0.075 + rr() * 0.06), z: rr() }); }
  balls.sort((a, b) => (a.y + a.z * H * 0.08) - (b.y + b.z * H * 0.08));
  ball(c, cx + H * 0.02, cy + H * 0.04, rx * 1.02, ry * 1.02, pal.base, 0.1, 0.25);
  const half = (balls.length * 0.45) | 0;
  balls.forEach((b, i) => {
    if (i === half) { c.strokeStyle = '#6d4328'; c.lineWidth = H * 0.016; for (const q of br.slice(0, 3)) { c.beginPath(); c.moveTo(q[0] * H * 0.6, q[1] * H * 0.9); c.lineTo(q[0] * H * 0.95, q[1] * H * 1.02); c.stroke(); } }
    const lf = clamp(0.5 - ((b.x - cx) / rx) * 0.35 - ((b.y - cy) / ry) * 0.45 + b.z * 0.2, 0, 1);
    ball(c, b.x, b.y, b.r, b.r * 0.92, mixc(pal.dark, pal.light, lf), 0.5, 0.28);
  });
  for (let i = 0; i < 90; i++) {
    const a = rr() * TAU, rad = Math.sqrt(rr()), bx = cx + Math.cos(a) * rx * rad * 0.95, by = cy + Math.sin(a) * ry * rad * 0.95 - H * 0.02;
    c.fillStyle = rr() < 0.5 ? pal.dots[0] : pal.dots[1]; c.beginPath(); c.arc(bx, by, k * 0.0016 + rr() * k * 0.0012, 0, TAU); c.fill();
  }
  softShadow(c, 0, 0, H * 0.12, H * 0.035, 0.4, [50, 45, 30]);
}

export function drawBush(c: Ctx, k: number, o: { r: number; seed: number }) {
  const rr = mulberry32(o.seed), r = o.r * k, cy = -r * 0.62, balls: { x: number; y: number; r: number }[] = [];
  for (let i = 0; i < 26; i++) { const a = -Math.PI * rr(), rad = Math.sqrt(rr()); balls.push({ x: Math.cos(a) * r * 0.82 * rad, y: cy + Math.sin(a) * r * 0.55 * rad + r * 0.1, r: r * (0.22 + rr() * 0.16) }); }
  balls.sort((a, b) => a.y - b.y);
  softShadow(c, 0, -r * 0.02, r * 1.05, r * 0.28, 0.45, [35, 60, 25]);
  ball(c, 0, cy + r * 0.12, r * 0.95, r * 0.6, '#5ea33f', 0.15, 0.3);
  for (const b of balls) { const lf = clamp(0.55 - (b.x / r) * 0.35 - ((b.y - cy) / r) * 0.6, 0, 1); ball(c, b.x, b.y, b.r, b.r * 0.9, mixc('#4f9637', '#a3d86c', lf), 0.45, 0.3); }
  for (let i = 0; i < 14; i++) { c.fillStyle = rr() < 0.5 ? 'rgba(255,255,255,.85)' : 'rgba(255,236,140,.9)'; const a = -Math.PI * rr(), rad = Math.sqrt(rr()); c.beginPath(); c.arc(Math.cos(a) * r * 0.75 * rad, cy + Math.sin(a) * r * 0.5 * rad, k * 0.0017, 0, TAU); c.fill(); }
}

export function drawCattail(c: Ctx, k: number, o: { seed: number; n?: number }) {
  const rr = mulberry32(o.seed), n = o.n || 4;
  softShadow(c, 0, 0, k * 0.014, k * 0.005, 0.35, [30, 55, 30]);
  for (let i = 0; i < n + 2; i++) {
    const a = -Math.PI / 2 + (rr() - 0.5) * 1.1, L = k * (0.035 + rr() * 0.03);
    c.strokeStyle = rr() < 0.5 ? '#6ea343' : '#89bd56'; c.lineWidth = k * 0.0028;
    c.beginPath(); c.moveTo((rr() - 0.5) * k * 0.006, 0); c.quadraticCurveTo(Math.cos(a) * L * 0.4, Math.sin(a) * L * 0.6, Math.cos(a) * L * 0.9 + (a > -1.57 ? k * 0.006 : -k * 0.006), Math.sin(a) * L); c.stroke();
  }
  for (let i = 0; i < n; i++) {
    const x = (i - (n - 1) / 2) * k * 0.006 + (rr() - 0.5) * k * 0.003, h = k * (0.055 + rr() * 0.035), b = (rr() - 0.5) * k * 0.008;
    c.strokeStyle = '#6f9a3e'; c.lineWidth = k * 0.0016; c.beginPath(); c.moveTo(x, 0); c.quadraticCurveTo(x, -h * 0.6, x + b, -h); c.stroke();
    const hy = -h + k * 0.012, g = c.createLinearGradient(x + b - k * 0.003, 0, x + b + k * 0.003, 0);
    g.addColorStop(0, '#b57a45'); g.addColorStop(1, '#6e4222');
    c.fillStyle = g; rrPath(c, x + b - k * 0.0028, hy - k * 0.009, k * 0.0056, k * 0.018, k * 0.0028); c.fill();
  }
}

export function drawLotus(c: Ctx, r: number) {
  const petal = (a: number, len: number, w: number, base: string) => {
    c.save(); c.rotate(a); const g = c.createLinearGradient(0, 0, 0, -len); g.addColorStop(0, '#fff4f7'); g.addColorStop(1, base); c.fillStyle = g;
    c.beginPath(); c.moveTo(0, 0); c.quadraticCurveTo(-w, -len * 0.5, 0, -len); c.quadraticCurveTo(w, -len * 0.5, 0, 0); c.fill(); c.restore();
  };
  c.save(); c.translate(0, -r * 0.25);
  for (const a of [-1.3, 1.3, -0.7, 0.7]) petal(a, r * 1.05, r * 0.42, '#f28fb4');
  for (const a of [-0.35, 0.35, 0]) petal(a, r * 1.1, r * 0.42, '#ff9fc2');
  c.fillStyle = '#ffd65c'; c.beginPath(); c.ellipse(0, -r * 0.2, r * 0.22, r * 0.1, 0, 0, TAU); c.fill();
  c.restore();
}

/** 荷葉（貼在水面上的橢圓，缺一角） */
function lilyPad(c: Ctx, x: number, y: number, r: number, rot: number, flower: boolean) {
  c.save(); c.translate(x, y); c.scale(1, 0.5); c.rotate(rot);
  c.fillStyle = 'rgba(20,60,50,.25)'; c.beginPath(); c.arc(r * 0.08, r * 0.15, r, 0.25, TAU - 0.05); c.lineTo(0, 0); c.fill();
  const g = c.createRadialGradient(-r * 0.3, -r * 0.3, 0, 0, 0, r);
  g.addColorStop(0, '#9bd36a'); g.addColorStop(1, '#4c9a3c');
  c.fillStyle = g; c.beginPath(); c.arc(0, 0, r, 0.3, TAU); c.lineTo(0, 0); c.closePath(); c.fill();
  c.strokeStyle = 'rgba(40,90,40,.4)'; c.lineWidth = r * 0.05;
  for (let i = 0; i < 6; i++) { const a = 0.6 + i * 0.95; c.beginPath(); c.moveTo(0, 0); c.lineTo(Math.cos(a) * r * 0.85, Math.sin(a) * r * 0.85); c.stroke(); }
  c.restore();
  if (flower) { c.save(); c.translate(x + r * 0.1, y - r * 0.1); drawLotus(c, r * 0.6); c.restore(); }
}

/**
 * 池塘（貼在地面）：以世界座標畫一個不規則的圓形水面再投影成等角，
 * 外圈土石岸、內圈由淺到深的水色、反光、荷葉。radius 以 Tile 為單位（中心為原點）。
 */
export function drawPond(c: Ctx, S: number, radius: number, seed: number, pads: number) {
  const g = new Iso(c, S), rr = mulberry32(seed), N = 48, wob: number[] = [];
  for (let i = 0; i < N; i++) wob.push(1 + (rr() - 0.5) * 0.12);
  for (let p = 0; p < 2; p++) for (let i = 0; i < N; i++) wob[i] = (wob[(i + N - 1) % N] + wob[i] * 2 + wob[(i + 1) % N]) / 4;
  const shape = (r: number) => {
    c.beginPath();
    for (let i = 0; i <= N; i++) { const a = (i / N) * TAU, w = wob[i % N], [x, y] = g.p([Math.cos(a) * r * w, Math.sin(a) * r * w, 0]); if (i) c.lineTo(x, y); else c.moveTo(x, y); }
    c.closePath();
  };
  const R = radius;
  c.fillStyle = 'rgba(70,90,50,.25)'; shape(R * 1.04); c.fill();
  c.fillStyle = '#b9a98c'; shape(R * 0.98); c.fill();
  // 岸邊石頭
  for (let i = 0; i < 26; i++) {
    const a = (i / 26) * TAU + rr() * 0.1, w = wob[Math.floor((a / TAU) * N) % N], [x, y] = g.p([Math.cos(a) * R * 0.9 * w, Math.sin(a) * R * 0.9 * w, 0]);
    const s = (5 + rr() * 6) * S * Math.min(1.4, R);
    ball(c, x, y - s * 0.2, s * 1.2, s * 0.7, rr() < 0.5 ? '#c9c2b6' : '#a9a294', 0.45, 0.35);
  }
  const [cx, cy] = g.p([0, 0, 0]);
  const wg = c.createRadialGradient(cx - 20 * S, cy - 10 * S, 0, cx, cy, R * 90 * S);
  wg.addColorStop(0, '#5aa6c4'); wg.addColorStop(0.6, '#4b93b3'); wg.addColorStop(1, '#3f7f9c');
  c.fillStyle = '#8ccbd6'; shape(R * 0.8); c.fill();
  c.fillStyle = wg; shape(R * 0.74); c.fill();
  // 反光與水波
  c.strokeStyle = 'rgba(255,255,255,.45)'; c.lineWidth = 1.6 * S;
  for (let i = 0; i < 5 + R * 3; i++) {
    const a = rr() * TAU, d = Math.sqrt(rr()) * R * 0.55, [x, y] = g.p([Math.cos(a) * d, Math.sin(a) * d, 0]);
    const w = (10 + rr() * 16) * S; c.beginPath(); c.ellipse(x, y, w, w * 0.22, 0, Math.PI * 1.1, Math.PI * 1.9); c.stroke();
  }
  c.fillStyle = 'rgba(255,255,255,.25)'; c.beginPath(); c.ellipse(cx - R * 30 * S, cy - R * 8 * S, R * 22 * S, R * 5 * S, -0.1, 0, TAU); c.fill();
  for (let i = 0; i < pads; i++) {
    const a = rr() * TAU, d = (0.25 + rr() * 0.35) * R, [x, y] = g.p([Math.cos(a) * d, Math.sin(a) * d, 0]);
    lilyPad(c, x, y, (9 + rr() * 6) * S, rr() * TAU, i % 3 === 0);
  }
}

/** 石板路（貼在地面的一格）：幾塊大小不一的扁平石板 */
export function drawStonePath(c: Ctx, S: number, seed: number) {
  const g = new Iso(c, S), rr = mulberry32(seed);
  const stones: [number, number, number][] = [[-0.2, -0.18, 0.2], [0.2, -0.15, 0.17], [-0.15, 0.22, 0.18], [0.22, 0.22, 0.19], [0.02, 0.02, 0.14]];
  for (const [x, y, r] of stones) {
    const N = 7, pts: [number, number, number][] = [];
    for (let i = 0; i < N; i++) { const a = (i / N) * TAU + rr() * 0.4, rad = r * (0.8 + rr() * 0.3); pts.push([x + Math.cos(a) * rad, y + Math.sin(a) * rad, 0]); }
    g.poly(pts.map(p => [p[0] + 0.02, p[1] + 0.03, -2] as [number, number, number]), 'rgba(60,70,40,.3)');
    g.poly(pts.map(p => [p[0], p[1], 2] as [number, number, number]), dk('#a69e91', 0.1));
    const base = rr() < 0.5 ? '#d6cfc2' : '#cbc3b5';
    g.poly(pts.map(p => [x + (p[0] - x) * 0.92, y + (p[1] - y) * 0.92, 3] as [number, number, number]), base);
    const [hx, hy] = g.p([x - r * 0.25, y - r * 0.25, 3]);
    c.fillStyle = lt(base, 0.4, 0.6); c.beginPath(); c.ellipse(hx, hy, r * 30 * S, r * 12 * S, 0, 0, TAU); c.fill();
  }
}

/** 錦鯉（從上往下看，朝右），原點在魚身中心 */
export function drawKoi(c: Ctx, L: number, base: string, spot: string) {
  c.save();
  c.fillStyle = 'rgba(20,50,70,.18)'; c.beginPath(); c.ellipse(L * 0.06, L * 0.1, L * 0.42, L * 0.14, 0, 0, TAU); c.fill();
  // 尾巴與鰭
  c.fillStyle = lt(base, 0.25, 0.85); c.beginPath(); c.moveTo(-L * 0.3, 0); c.quadraticCurveTo(-L * 0.52, -L * 0.2, -L * 0.6, -L * 0.18); c.quadraticCurveTo(-L * 0.48, 0, -L * 0.6, L * 0.18); c.quadraticCurveTo(-L * 0.52, L * 0.2, -L * 0.3, 0); c.fill();
  for (const s of [-1, 1]) { c.beginPath(); c.ellipse(L * 0.08, s * L * 0.12, L * 0.1, L * 0.05, s * 0.6, 0, TAU); c.fill(); }
  // 身體
  const g = c.createLinearGradient(0, -L * 0.12, 0, L * 0.12); g.addColorStop(0, lt(base, 0.3)); g.addColorStop(0.5, base); g.addColorStop(1, lt(base, 0.15));
  c.fillStyle = g; c.beginPath(); c.moveTo(L * 0.4, 0); c.bezierCurveTo(L * 0.35, -L * 0.15, -L * 0.15, -L * 0.14, -L * 0.34, 0); c.bezierCurveTo(-L * 0.15, L * 0.14, L * 0.35, L * 0.15, L * 0.4, 0); c.fill();
  c.fillStyle = spot;
  for (const [x, y, r] of [[0.15, -0.02, 0.07], [-0.08, 0.03, 0.06], [-0.22, -0.01, 0.04]]) { c.beginPath(); c.ellipse(L * x, L * y, L * r, L * r * 0.7, 0, 0, TAU); c.fill(); }
  c.fillStyle = '#2b211d'; for (const s of [-1, 1]) { c.beginPath(); c.arc(L * 0.3, s * L * 0.055, L * 0.02, 0, TAU); c.fill(); }
  c.restore();
}
