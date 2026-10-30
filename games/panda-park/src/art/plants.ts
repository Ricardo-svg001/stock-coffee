// 竹子、石頭、小花、草叢、竹筍：移植自原版。原點在物件落地點，往上畫（y 為負）。
// k：每「原版世界單位」的像素數（原版地台邊長 = 1）。
import { Ctx, ball, col, dk, leaf, lerp, lt, mulberry32, softShadow, TAU } from './paint';

export interface BambooOpts { h: number; bend: number; seed: number; thick?: number }

export function drawBamboo(c: Ctx, k: number, o: BambooOpts) {
  const rr = mulberry32(o.seed), H = o.h * k, w = (o.thick || 0.0105) * k, bend = o.bend * k;
  const X = (y: number) => bend * Math.pow(y / H, 1.7);
  const HW = (y: number) => w * 0.5 * (1 - 0.7 * Math.pow(y / H, 2.6));
  const LEAF = ['#6bb543', '#57a03a', '#86c653', '#4b8f33', '#9bd164'];
  const nodes = [0];
  let y = 0;
  while (y < H * 0.97) { y += k * (0.036 + rr() * 0.01) * ((o.h / 0.38) * 0.5 + 0.5); nodes.push(Math.min(y, H)); }
  type Lf = { a: number; len: number; w: number; col: string; back: boolean };
  const clusters: { sx: number; sy: number; ex: number; ey: number; lv: Lf[] }[] = [];
  for (let i = 2; i < nodes.length - 1; i++) {
    const t = nodes[i] / H; if (t < 0.42) continue;
    const side = i % 2 ? 1 : -1, n = 3 + ((rr() * 3) | 0), tw = k * (0.012 + rr() * 0.014);
    const ta = side > 0 ? -0.5 - rr() * 0.6 : Math.PI + 0.5 + rr() * 0.6;
    const sx = X(nodes[i]), sy = -nodes[i], ex = sx + Math.cos(ta) * tw, ey = sy + Math.sin(ta) * tw;
    const lv: Lf[] = [];
    for (let j = 0; j < n; j++) {
      const a = (side > 0 ? 0.15 : Math.PI - 0.15) + side * (-0.9 + j * (1.5 / n) + rr() * 0.35) + (t > 0.85 ? -side * 0.3 : 0);
      lv.push({ a, len: k * (0.042 + rr() * 0.026) * (1.1 - t * 0.25), w: k * (0.0065 + rr() * 0.003), col: LEAF[(rr() * LEAF.length) | 0], back: rr() < 0.4 });
    }
    clusters.push({ sx, sy, ex, ey, lv });
  }
  const tipY = -H, tipX = X(H);
  const top: Lf[] = [];
  for (let j = 0; j < 4; j++) top.push({ a: -Math.PI / 2 + (j - 1.5) * 0.55 + rr() * 0.2, len: k * (0.03 + rr() * 0.015), w: k * 0.0055, col: LEAF[(rr() * LEAF.length) | 0], back: false });
  const drawCl = (back: boolean) => {
    for (const cl of clusters) {
      c.strokeStyle = '#6f9a3d'; c.lineWidth = k * 0.0018; c.beginPath(); c.moveTo(cl.sx, cl.sy); c.lineTo(cl.ex, cl.ey); c.stroke();
      for (const l of cl.lv) if (l.back === back) leaf(c, cl.ex, cl.ey, l.len, l.a + (back ? 0.12 : 0), l.w, back ? dk(l.col, 0.18) : l.col);
    }
  };
  drawCl(true);
  for (let i = 0; i < nodes.length - 1; i++) {
    const y0 = nodes[i], y1 = nodes[i + 1], steps = 4, L: number[][] = [], Rr: number[][] = [];
    for (let s = 0; s <= steps; s++) { const yy = lerp(y0, y1, s / steps); L.push([X(yy) - HW(yy), -yy]); Rr.push([X(yy) + HW(yy), -yy]); }
    const xc = X((y0 + y1) / 2), hw = HW((y0 + y1) / 2) + 0.5;
    const g = c.createLinearGradient(xc - hw, 0, xc + hw, 0), base = i / nodes.length > 0.6 ? '#8fc957' : '#86bd4f';
    g.addColorStop(0, lt(base, 0.38)); g.addColorStop(0.3, lt(base, 0.12)); g.addColorStop(0.7, col(base)); g.addColorStop(1, dk(base, 0.32));
    c.fillStyle = g; c.beginPath(); c.moveTo(L[0][0], L[0][1]);
    for (const p of L) c.lineTo(p[0], p[1]);
    for (let s = Rr.length - 1; s >= 0; s--) c.lineTo(Rr[s][0], Rr[s][1]);
    c.closePath(); c.fill();
    if (i > 0) {
      const yy = y0, hw2 = HW(yy) * 1.18, xx = X(yy);
      c.fillStyle = lt('#b8dc84', 0.2); c.beginPath(); c.ellipse(xx, -yy, hw2, k * 0.0028, 0, 0, TAU); c.fill();
      c.strokeStyle = dk('#5e8f35', 0.1, 0.8); c.lineWidth = k * 0.0014; c.beginPath();
      c.moveTo(xx - hw2 * 0.95, -yy + k * 0.0026); c.lineTo(xx + hw2 * 0.95, -yy + k * 0.0026); c.stroke();
    }
  }
  c.fillStyle = '#8cc65a'; c.beginPath(); c.moveTo(tipX - HW(H * 0.97), -H * 0.97);
  c.quadraticCurveTo(tipX, -H - k * 0.012, tipX + HW(H * 0.97), -H * 0.97); c.fill();
  for (const l of top) leaf(c, tipX, tipY + k * 0.006, l.len, l.a, l.w, l.col);
  drawCl(false);
  softShadow(c, 0, 0, w * 1.6, w * 0.55, 0.35, [40, 55, 25]);
}

export function drawRock(c: Ctx, k: number, o: { r: number; two?: boolean; col?: string }) {
  const r = o.r * k;
  softShadow(c, r * 0.1, 0, r * 1.2, r * 0.38, 0.45, [40, 50, 35]);
  ball(c, 0, -r * 0.42, r, r * 0.62, o.col || '#c2bcb4', 0.5, 0.38);
  if (o.two) ball(c, r * 0.85, -r * 0.25, r * 0.5, r * 0.35, o.col || '#c2bcb4', 0.5, 0.38);
}

export function drawFlowers(c: Ctx, k: number, o: { seed: number; n?: number }) {
  const rr = mulberry32(o.seed), n = o.n || 4, cols = ['#ffffff', '#fff3a8', '#ffd1e1', '#d9c9ff'];
  for (let i = 0; i < n; i++) {
    const x = (rr() - 0.5) * k * 0.03, y = (rr() - 0.5) * k * 0.008, h = k * (0.008 + rr() * 0.012);
    const cl = cols[(rr() * cols.length) | 0], fr = k * (0.0035 + rr() * 0.0015);
    c.strokeStyle = '#5f9a3c'; c.lineWidth = k * 0.0012; c.beginPath(); c.moveTo(x, y); c.lineTo(x + (rr() - 0.5) * k * 0.003, y - h); c.stroke();
    for (let p = 0; p < 5; p++) { const a = (p / 5) * TAU; ball(c, x + Math.cos(a) * fr * 0.55, y - h + Math.sin(a) * fr * 0.4, fr * 0.45, fr * 0.38, cl, 0.4, 0.15); }
    ball(c, x, y - h, fr * 0.32, fr * 0.28, '#ffc23d', 0.4, 0.2);
  }
}

export function drawTuft(c: Ctx, k: number, o: { seed: number; n?: number; h?: number }) {
  const rr = mulberry32(o.seed), n = o.n || 8, h = (o.h || 0.018) * k;
  for (let i = 0; i < n; i++) {
    const x = (i - (n - 1) / 2) * k * 0.0022 + (rr() - 0.5) * k * 0.002;
    const a = -Math.PI / 2 + (x / (k * 0.01)) * 0.5 + (rr() - 0.5) * 0.3, L = h * (0.6 + rr() * 0.5);
    const ex = x + Math.cos(a) * L, ey = Math.sin(a) * L, g = c.createLinearGradient(x, 0, ex, ey);
    g.addColorStop(0, '#4d8c33'); g.addColorStop(1, rr() < 0.5 ? '#a6d870' : '#8cc95a');
    c.fillStyle = g; c.beginPath(); c.moveTo(x - k * 0.0016, 0);
    c.quadraticCurveTo(x + (ex - x) * 0.4, ey * 0.5, ex, ey); c.quadraticCurveTo(x + (ex - x) * 0.5, ey * 0.45, x + k * 0.0016, 0); c.fill();
  }
}

export function drawShoot(c: Ctx, k: number, o: { h: number }) {
  const H = o.h * k, W = H * 0.42;
  softShadow(c, W * 0.1, 0, W * 0.9, W * 0.28, 0.45, [50, 45, 25]);
  const g = c.createLinearGradient(-W / 2, 0, W / 2, 0);
  g.addColorStop(0, '#f0c983'); g.addColorStop(0.5, '#d59c55'); g.addColorStop(1, '#9a6634');
  c.fillStyle = g; c.beginPath(); c.moveTo(-W / 2, -H * 0.04);
  c.quadraticCurveTo(-W * 0.55, -H * 0.5, 0, -H); c.quadraticCurveTo(W * 0.55, -H * 0.5, W / 2, -H * 0.04);
  c.quadraticCurveTo(0, H * 0.03, -W / 2, -H * 0.04); c.fill();
  for (let i = 0; i < 4; i++) {
    const y = -H * (0.12 + i * 0.2), ww = W * (0.5 - i * 0.1), s = i % 2 ? 1 : -1;
    const gg = c.createLinearGradient(-ww, y, ww, y); gg.addColorStop(0, '#e7b46a'); gg.addColorStop(1, '#a8703a'); c.fillStyle = gg;
    c.beginPath(); c.moveTo(-ww * 1.02, y + H * 0.02);
    c.quadraticCurveTo(s * ww * 0.2, y - H * 0.08, s * ww * 0.4, y - H * 0.2);
    c.quadraticCurveTo(s * ww * 0.6, y - H * 0.05, ww * 1.02, y + H * 0.02);
    c.quadraticCurveTo(0, y + H * 0.06, -ww * 1.02, y + H * 0.02); c.fill();
    c.strokeStyle = 'rgba(110,65,30,.5)'; c.lineWidth = k * 0.0012; c.stroke();
  }
  c.fillStyle = '#a5c45a'; c.beginPath(); c.moveTo(-W * 0.08, -H * 0.86); c.quadraticCurveTo(0, -H * 1.08, W * 0.08, -H * 0.86); c.fill();
}
