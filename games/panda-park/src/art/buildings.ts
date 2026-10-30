// 建築（2.0 新增）：以等角投影直接在畫布上手繪，配色延續原版的暖色手繪風格。
// 座標：x、y 以 Tile 為單位（原點為佔地中心），z 為高度（世界像素）；S = 貼圖像素 / 世界像素。
import { ball, Ctx, dk, lt, mulberry32, softShadow, TAU } from './paint';

type V3 = [number, number, number];
export class Iso {
  constructor(readonly c: Ctx, readonly S: number) {}
  x(x: number, y: number) { return (x - y) * 64 * this.S; }
  y(x: number, y: number, z = 0) { return ((x + y) * 32 - z) * this.S; }
  p(v: V3): [number, number] { return [this.x(v[0], v[1]), this.y(v[0], v[1], v[2])]; }
  poly(pts: V3[], fill: string | CanvasGradient, stroke?: string, lw = 1) {
    const c = this.c; c.beginPath();
    pts.forEach((v, i) => { const [a, b] = this.p(v); if (i) c.lineTo(a, b); else c.moveTo(a, b); });
    c.closePath(); c.fillStyle = fill; c.fill();
    if (stroke) { c.strokeStyle = stroke; c.lineWidth = lw * this.S; c.stroke(); }
  }
  line(a: V3, b: V3, stroke: string, lw = 1) {
    const c = this.c, p = this.p(a), q = this.p(b);
    c.strokeStyle = stroke; c.lineWidth = lw * this.S; c.beginPath(); c.moveTo(p[0], p[1]); c.lineTo(q[0], q[1]); c.stroke();
  }
  /** 方塊：畫看得到的三個面（頂面、+y 左前面、+x 右前面），左上打光 */
  box(x0: number, y0: number, x1: number, y1: number, z0: number, z1: number, base: string, o: { top?: string; edge?: string } = {}) {
    const edge = o.edge ?? dk(base, 0.45, 0.35);
    this.poly([[x0, y1, z0], [x1, y1, z0], [x1, y1, z1], [x0, y1, z1]], lt(base, 0.06), edge, 0.6);
    this.poly([[x1, y0, z0], [x1, y1, z0], [x1, y1, z1], [x1, y0, z1]], dk(base, 0.2), edge, 0.6);
    this.poly([[x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], o.top ?? lt(base, 0.22), edge, 0.6);
  }
  /** 地面上的圓（世界半徑 r Tile）＝ 螢幕上的橢圓 */
  ellipse(x: number, y: number, z: number, r: number, fill: string | CanvasGradient) {
    const c = this.c; c.beginPath();
    c.ellipse(this.x(x, y), this.y(x, y, z), r * 64 * Math.SQRT2 * this.S, r * 32 * Math.SQRT2 * this.S, 0, 0, TAU);
    c.fillStyle = fill; c.fill();
  }
  shadow(rx: number, ry: number, a = 0.35) { softShadow(this.c, 0, 0, rx * 64 * this.S, ry * 32 * this.S, a, [40, 55, 30]); }
}

/**
 * 中式屋頂（四角攢尖或歇山的簡化）：四條簷邊向下微彎、四角上翹；ridge 為屋脊半長（0 = 攢尖）。
 * 由後往前畫四個面，前面兩面較亮。
 */
function roof(g: Iso, ex: number, ey: number, z: number, top: number, ridge: number, base: string, o: { lift?: number; cx?: number; cy?: number } = {}) {
  const c = g.c, lift = o.lift ?? 12, cx = o.cx ?? 0, cy = o.cy ?? 0;
  const A: V3 = [cx - ex, cy - ey, z + lift], B: V3 = [cx + ex, cy - ey, z + lift], C: V3 = [cx + ex, cy + ey, z + lift], D: V3 = [cx - ex, cy + ey, z + lift];
  const R0: V3 = [cx - ridge, cy, top], R1: V3 = [cx + ridge, cy, top];
  const sag = (p: V3, q: V3): V3 => [(p[0] + q[0]) / 2, (p[1] + q[1]) / 2, z - lift * 0.9];
  const face = (p: V3, q: V3, ridgePts: V3[], fill: string) => {
    const a = g.p(p), b = g.p(q), m = g.p(sag(p, q));
    c.beginPath(); c.moveTo(a[0], a[1]); c.quadraticCurveTo(m[0], m[1], b[0], b[1]);
    for (const r of ridgePts) { const rr = g.p(r); c.lineTo(rr[0], rr[1]); }
    c.closePath(); c.fillStyle = fill; c.fill();
    c.strokeStyle = dk(base, 0.5, 0.5); c.lineWidth = 0.8 * g.S; c.stroke();
    // 瓦片紋路：從簷邊往屋脊的線
    c.save(); c.clip();
    c.strokeStyle = dk(base, 0.35, 0.35); c.lineWidth = 0.9 * g.S;
    const rp = ridgePts.length === 2 ? ridgePts : [ridgePts[0], ridgePts[0]];
    for (let i = 1; i < 12; i++) {
      const t = i / 12, e = [p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t, z] as V3;
      const r = [rp[1][0] + (rp[0][0] - rp[1][0]) * t, rp[1][1] + (rp[0][1] - rp[1][1]) * t, top] as V3;
      // ridgePts 的順序是 q 那端在前，所以用 1-t 對應
      const a2 = g.p(e), b2 = g.p(r); c.beginPath(); c.moveTo(a2[0], a2[1] + 2 * g.S); c.lineTo(b2[0], b2[1]); c.stroke();
    }
    c.restore();
  };
  // 後面兩面（-y、-x）
  face(B, A, ridge ? [R0, R1] : [R0], dk(base, 0.25));
  face(A, D, [R0], dk(base, 0.15));
  // 前面兩面（+x 右前、+y 左前）
  face(C, B, ridge ? [R1] : [R0], dk(base, 0.05));
  face(D, C, ridge ? [R1, R0] : [R0], lt(base, 0.12));
  // 簷口亮邊與屋脊
  c.strokeStyle = lt(base, 0.5, 0.9); c.lineWidth = 2.2 * g.S;
  for (const [p, q] of [[D, C], [C, B]] as [V3, V3][]) {
    const a = g.p(p), b = g.p(q), m = g.p(sag(p, q));
    c.beginPath(); c.moveTo(a[0], a[1]); c.quadraticCurveTo(m[0], m[1], b[0], b[1]); c.stroke();
  }
  c.strokeStyle = dk(base, 0.55); c.lineWidth = 3 * g.S;
  for (const corner of [B, C, D]) { g.line(corner, ridge ? (corner[0] > cx ? R1 : R0) : R0, dk(base, 0.55), 2.2); }
  if (ridge) g.line(R0, R1, dk(base, 0.6), 4);
  // 翹角的小尖
  for (const p of [B, C, D]) { const [a, b] = g.p(p); c.fillStyle = dk(base, 0.5); c.beginPath(); c.arc(a, b - 1.5 * g.S, 2.2 * g.S, 0, TAU); c.fill(); }
}

const RED = '#c4473a', WOOD = '#a8743f', STONE = '#c9c1b3', TILE = '#4f7f80', GOLD = '#e7b94a';

/** 涼亭（2×2）：石台、四根紅柱、欄杆、青瓦攢尖頂、金色寶頂 */
export function drawPavilion(c: Ctx, S: number) {
  const g = new Iso(c, S);
  g.shadow(1.3, 1.3, 0.3);
  g.box(-0.95, -0.95, 0.95, 0.95, 0, 12, STONE);
  // 石台接縫
  for (let i = -2; i <= 2; i++) g.line([-0.95 + 0.0, 0.95, 6], [0.95, 0.95, 6], dk(STONE, 0.3, 0.25), 0.6), g.line([i * 0.38, 0.95, 0], [i * 0.38, 0.95, 12], dk(STONE, 0.3, 0.25), 0.6);
  // 台階（+y 面中央）
  g.box(-0.28, 0.95, 0.28, 1.12, 0, 6, lt(STONE, 0.05));
  const pillar = (x: number, y: number) => { g.box(x - 0.06, y - 0.06, x + 0.06, y + 0.06, 12, 112, RED); g.box(x - 0.09, y - 0.09, x + 0.09, y + 0.09, 12, 18, STONE); };
  // 地上的石桌
  pillar(-0.7, -0.7); pillar(0.7, -0.7); pillar(-0.7, 0.7);
  g.ellipse(0, 0, 12, 0.32, 'rgba(60,50,40,.18)');
  g.box(-0.08, -0.08, 0.08, 0.08, 12, 34, dk(STONE, 0.1));
  g.ellipse(0, 0, 36, 0.3, lt(STONE, 0.15)); g.ellipse(0, 0, 34, 0.3, STONE); g.ellipse(0, 0, 36, 0.28, lt(STONE, 0.25));
  // 欄杆（後兩側）
  for (const y of [-0.7]) g.box(-0.64, y - 0.02, 0.64, y + 0.02, 30, 34, dk(RED, 0.1));
  g.box(-0.72, -0.64, -0.68, 0.64, 30, 34, dk(RED, 0.1));
  pillar(0.7, 0.7);
  // 前面欄杆（中間留出入口）
  g.box(0.68, -0.64, 0.72, 0.64, 30, 34, RED);
  g.box(-0.64, 0.68, -0.22, 0.72, 30, 34, RED); g.box(0.22, 0.68, 0.64, 0.72, 30, 34, RED);
  // 額枋
  g.box(-0.78, -0.78, 0.78, 0.78, 102, 114, '#8b2f28', { top: '#5e2420' });
  for (let i = 0; i < 7; i++) { const t = -0.7 + i * 0.233; g.line([t, 0.78, 104], [t, 0.78, 112], GOLD, 1); g.line([0.78, t, 104], [0.78, t, 112], GOLD, 1); }
  roof(g, 1.15, 1.15, 114, 184, 0, TILE, { lift: 14 });
  const [tx, ty] = g.p([0, 0, 184]);
  ball(c, tx, ty - 6 * S, 5 * S, 7 * S, GOLD, 0.5, 0.3);
  ball(c, tx, ty - 15 * S, 3 * S, 3.5 * S, GOLD, 0.5, 0.3);
}

/** 竹屋（2×2）：高腳木台、竹牆、門窗、茅草雙坡頂 */
export function drawHut(c: Ctx, S: number) {
  const g = new Iso(c, S), BAM = '#d7b468', THATCH = '#c79a4f';
  g.shadow(1.3, 1.3, 0.3);
  for (const [x, y] of [[-0.8, -0.8], [0.8, -0.8], [-0.8, 0.8], [0.8, 0.8], [0, 0.8], [0.8, 0]]) g.box(x - 0.05, y - 0.05, x + 0.05, y + 0.05, 0, 24, dk(WOOD, 0.1));
  g.box(-0.92, -0.92, 0.92, 0.92, 22, 30, WOOD);
  for (let i = -4; i <= 4; i++) { g.line([i * 0.2, -0.92, 30], [i * 0.2, 0.92, 30], dk(WOOD, 0.3, 0.4), 0.6); }
  // 竹牆
  g.box(-0.72, -0.72, 0.72, 0.72, 30, 96, BAM);
  for (let i = 0; i <= 14; i++) {
    const t = -0.72 + (i / 14) * 1.44;
    g.line([t, 0.72, 30], [t, 0.72, 96], dk(BAM, 0.35, 0.55), 0.8);
    g.line([0.72, t, 30], [0.72, t, 96], dk(BAM, 0.45, 0.55), 0.8);
  }
  for (const z of [44, 82]) { g.line([-0.72, 0.72, z], [0.72, 0.72, z], dk(BAM, 0.5), 1.6); g.line([0.72, -0.72, z], [0.72, 0.72, z], dk(BAM, 0.55), 1.6); }
  // 門（左前面）與窗（右前面）
  g.poly([[-0.3, 0.73, 30], [0.1, 0.73, 30], [0.1, 0.73, 76], [-0.3, 0.73, 76]], '#5b3a22', dk(WOOD, 0.5), 1);
  g.poly([[-0.25, 0.735, 34], [0.05, 0.735, 34], [0.05, 0.735, 72], [-0.25, 0.735, 72]], '#7a4c2b');
  g.poly([[0.73, -0.35, 52], [0.73, 0.15, 52], [0.73, 0.15, 78], [0.73, -0.35, 78]], '#ffe39a', dk(WOOD, 0.5), 1.4);
  g.line([0.735, -0.1, 52], [0.735, -0.1, 78], dk(WOOD, 0.4), 1.2); g.line([0.735, -0.35, 65], [0.735, 0.15, 65], dk(WOOD, 0.4), 1.2);
  // 樓梯
  for (let i = 0; i < 3; i++) g.box(-0.3, 0.92 + i * 0.1, 0.1, 1.02 + i * 0.1, 0, 22 - i * 8, lt(WOOD, 0.1));
  // 山牆（+x 側三角）
  g.poly([[0.72, -0.72, 96], [0.72, 0.72, 96], [0.72, 0, 138]], dk(BAM, 0.15), dk(BAM, 0.5), 0.8);
  // 茅草雙坡頂：屋脊沿 x 軸
  const ex = 1.0, ey = 1.02, ez = 86, rz = 150;
  g.poly([[-ex, -ey, ez], [ex, -ey, ez], [ex, 0, rz], [-ex, 0, rz]], dk(THATCH, 0.25));
  g.poly([[ex, -ey, ez], [ex, 0, rz], [ex + 0.02, 0.02, rz], [ex + 0.02, -ey + 0.02, ez]], dk(THATCH, 0.35));
  g.poly([[-ex, ey, ez], [ex, ey, ez], [ex, 0, rz], [-ex, 0, rz]], lt(THATCH, 0.05), dk(THATCH, 0.45), 1);
  const rr = mulberry32(77);
  for (let i = 0; i < 70; i++) {
    const t = -ex + rr() * 2 * ex, u = rr();
    g.line([t, ey * (1 - u), ez + (rz - ez) * u], [t + 0.02, ey * (1 - u) + 0.12, ez + (rz - ez) * u - 8], rr() < 0.5 ? dk(THATCH, 0.3, 0.6) : lt(THATCH, 0.35, 0.7), 0.9);
  }
  // 簷口的厚度與屋脊
  g.poly([[-ex, ey, ez], [ex, ey, ez], [ex, ey + 0.04, ez - 6], [-ex, ey + 0.04, ez - 6]], dk(THATCH, 0.4));
  g.poly([[ex, -ey, ez], [ex, 0, rz], [ex, ey, ez], [ex + 0.04, ey + 0.04, ez - 6], [ex + 0.04, -ey, ez - 6]], dk(THATCH, 0.5));
  g.poly([[ex - 0.02, -ey + 0.12, ez + 4], [ex - 0.02, 0, rz - 10], [ex - 0.02, ey - 0.12, ez + 4]], '#6e4c2c');
  g.line([-ex, 0, rz], [ex, 0, rz], dk(THATCH, 0.55), 4);
  for (let i = 0; i < 5; i++) { const t = -0.8 + i * 0.4; g.line([t, -0.06, rz - 3], [t, 0.1, rz - 8], dk(WOOD, 0.4), 2.4); }
}

/** 牌樓（沿 x 2 格）：兩根紅柱、雙橫樑、金色匾額、小瓦頂 */
export function drawPaifang(c: Ctx, S: number) {
  const g = new Iso(c, S);
  g.shadow(1.2, 0.6, 0.25);
  const post = (x: number) => {
    g.box(x - 0.13, -0.13, x + 0.13, 0.13, 0, 14, STONE);
    g.box(x - 0.065, -0.065, x + 0.065, 0.065, 14, 128, RED);
  };
  post(-0.78);
  g.box(-0.98, -0.05, 0.98, 0.05, 82, 90, '#8b2f28');
  g.box(-1.02, -0.06, 1.02, 0.06, 112, 124, '#8b2f28');
  // 匾額
  g.poly([[-0.34, 0.07, 90], [0.34, 0.07, 90], [0.34, 0.07, 112], [-0.34, 0.07, 112]], GOLD, dk(GOLD, 0.5), 1.4);
  g.poly([[-0.3, 0.075, 93], [0.3, 0.075, 93], [0.3, 0.075, 109], [-0.3, 0.075, 109]], '#2f4a3a');
  c.save();
  const [ox, oy] = g.p([0, 0.08, 101]);
  c.setTransform(c.getTransform().multiply(new DOMMatrix([64 * S / 64, 32 * S / 64, 0, S, ox, oy])));
  c.font = `900 13px "PingFang TC","Noto Sans CJK TC","Microsoft JhengHei",sans-serif`;
  c.textAlign = 'center'; c.textBaseline = 'middle'; c.fillStyle = '#f6d77a';
  c.fillText('熊貓園', 0, 0);
  c.restore();
  post(0.78);
  // 花紋
  for (let i = 0; i < 9; i++) { const t = -0.95 + i * 0.237; g.line([t, 0.061, 114], [t, 0.061, 122], GOLD, 1.1); }
  roof(g, 1.2, 0.28, 124, 150, 0.75, TILE, { lift: 10 });
}

/** 石燈籠：基座、柱、發光燈室、寶頂 */
export function drawStoneLantern(c: Ctx, S: number) {
  const g = new Iso(c, S), ST = '#bdb5a6';
  g.shadow(0.4, 0.4, 0.35);
  g.box(-0.2, -0.2, 0.2, 0.2, 0, 8, ST);
  g.box(-0.08, -0.08, 0.08, 0.08, 8, 36, ST);
  g.box(-0.16, -0.16, 0.16, 0.16, 36, 42, ST);
  g.box(-0.13, -0.13, 0.13, 0.13, 42, 64, ST);
  g.poly([[-0.07, 0.131, 46], [0.07, 0.131, 46], [0.07, 0.131, 60], [-0.07, 0.131, 60]], '#ffd36b');
  g.poly([[0.131, -0.07, 46], [0.131, 0.07, 46], [0.131, 0.07, 60], [0.131, -0.07, 60]], '#f2b84e');
  const [lx, ly] = g.p([0.1, 0.1, 53]);
  const glow = c.createRadialGradient(lx, ly, 0, lx, ly, 22 * S);
  glow.addColorStop(0, 'rgba(255,220,120,.45)'); glow.addColorStop(1, 'rgba(255,220,120,0)');
  c.fillStyle = glow; c.beginPath(); c.arc(lx, ly, 22 * S, 0, TAU); c.fill();
  roof(g, 0.27, 0.27, 64, 84, 0, '#a59d90', { lift: 5 });
  const [tx, ty] = g.p([0, 0, 84]);
  ball(c, tx, ty - 3 * S, 3.5 * S, 4 * S, '#b2aa9c', 0.5, 0.3);
}

/** 燈籠柱：木柱、橫桿、紅燈籠與流蘇 */
export function drawLanternPost(c: Ctx, S: number) {
  const g = new Iso(c, S);
  g.shadow(0.35, 0.35, 0.35);
  g.box(-0.1, -0.1, 0.1, 0.1, 0, 8, STONE);
  g.box(-0.035, -0.035, 0.035, 0.035, 8, 118, dk(WOOD, 0.15));
  g.box(-0.02, -0.02, 0.36, 0.02, 108, 113, dk(WOOD, 0.2));
  const [hx, hy] = g.p([0.3, 0, 108]);
  c.strokeStyle = '#4a3020'; c.lineWidth = 1 * S; c.beginPath(); c.moveTo(hx, hy); c.lineTo(hx, hy + 10 * S); c.stroke();
  const ly = hy + 24 * S;
  const glow = c.createRadialGradient(hx, ly, 0, hx, ly, 26 * S);
  glow.addColorStop(0, 'rgba(255,140,90,.35)'); glow.addColorStop(1, 'rgba(255,140,90,0)');
  c.fillStyle = glow; c.beginPath(); c.arc(hx, ly, 26 * S, 0, TAU); c.fill();
  ball(c, hx, ly, 11 * S, 13 * S, '#e0463a', 0.45, 0.35);
  c.strokeStyle = 'rgba(120,20,20,.45)'; c.lineWidth = 0.8 * S;
  for (const s of [-0.5, 0, 0.5]) { c.beginPath(); c.ellipse(hx, ly, Math.abs(s) * 11 * S + 0.5, 13 * S, 0, -Math.PI / 2, Math.PI / 2, s < 0); c.stroke(); }
  c.fillStyle = GOLD; c.fillRect(hx - 5 * S, ly - 15 * S, 10 * S, 3.5 * S); c.fillRect(hx - 5 * S, ly + 11.5 * S, 10 * S, 3.5 * S);
  c.strokeStyle = '#d63b2f'; c.lineWidth = 1.2 * S;
  for (const d of [-2, 0, 2]) { c.beginPath(); c.moveTo(hx + d * S, ly + 15 * S); c.lineTo(hx + d * 1.3 * S, ly + 24 * S); c.stroke(); }
}

/** 長椅（沿 x 方向） */
export function drawBench(c: Ctx, S: number) {
  const g = new Iso(c, S), W = '#b9834b';
  g.shadow(0.45, 0.3, 0.3);
  for (const x of [-0.32, 0.32]) { g.box(x - 0.03, -0.12, x + 0.03, -0.09, 0, 40, dk(W, 0.25)); g.box(x - 0.03, 0.09, x + 0.03, 0.12, 0, 18, dk(W, 0.25)); }
  g.box(-0.4, -0.14, 0.4, -0.11, 24, 40, W);
  g.line([-0.4, -0.11, 32], [0.4, -0.11, 32], dk(W, 0.4), 0.8);
  g.box(-0.42, -0.12, 0.42, 0.14, 18, 23, W);
  for (const y of [-0.04, 0.05]) g.line([-0.42, y, 23], [0.42, y, 23], dk(W, 0.35, 0.6), 0.8);
}

/** 遮陽傘桌：圓桌、兩張小凳、紅白條紋傘 */
export function drawParasol(c: Ctx, S: number) {
  const g = new Iso(c, S);
  g.shadow(0.6, 0.6, 0.3);
  const stool = (x: number, y: number) => { g.box(x - 0.02, y - 0.02, x + 0.02, y + 0.02, 0, 14, dk(WOOD, 0.2)); g.ellipse(x, y, 15, 0.09, lt(WOOD, 0.1)); g.ellipse(x, y, 14, 0.09, WOOD); g.ellipse(x, y, 16, 0.085, lt(WOOD, 0.25)); };
  stool(-0.28, 0.1);
  g.box(-0.025, -0.025, 0.025, 0.025, 0, 26, '#8d8d8d');
  g.ellipse(0, 0, 25, 0.24, '#e9e1d2'); g.ellipse(0, 0, 27, 0.24, '#fbf6ec');
  stool(0.12, 0.3);
  g.box(-0.012, -0.012, 0.012, 0.012, 27, 108, '#7a6a58');
  // 傘面：由後往前畫扇形
  const N = 12, r = 0.5, rim = 92, top = 114, segs: { a0: number; a1: number; d: number; i: number }[] = [];
  for (let i = 0; i < N; i++) { const a0 = (i / N) * TAU, a1 = ((i + 1) / N) * TAU, am = (a0 + a1) / 2; segs.push({ a0, a1, d: Math.cos(am) + Math.sin(am), i }); }
  segs.sort((a, b) => a.d - b.d);
  for (const s of segs) {
    const base = s.i % 2 ? '#fbf3e4' : '#e0503f', shade = 0.5 + 0.25 * (Math.cos((s.a0 + s.a1) / 2 - 2.4));
    g.poly([[Math.cos(s.a0) * r, Math.sin(s.a0) * r, rim], [Math.cos(s.a1) * r, Math.sin(s.a1) * r, rim], [0, 0, top]], shade > 0.5 ? lt(base, shade - 0.5) : dk(base, (0.5 - shade) * 0.6), dk(base, 0.4, 0.4), 0.5);
  }
  const [tx, ty] = g.p([0, 0, top]);
  ball(c, tx, ty - 2 * S, 2.5 * S, 2.5 * S, '#f3e5c8', 0.5, 0.3);
}

/** 花圃：木框、土、滿滿的小花 */
export function drawFlowerbed(c: Ctx, S: number, k: number, flowers: (c: Ctx, k: number, seed: number) => void) {
  const g = new Iso(c, S), W = '#a8743f';
  g.shadow(0.55, 0.55, 0.3);
  g.box(-0.42, -0.42, 0.42, 0.42, 0, 9, W, { top: '#6e4a2c' });
  g.poly([[-0.36, -0.36, 9], [0.36, -0.36, 9], [0.36, 0.36, 9], [-0.36, 0.36, 9]], '#5a3d26');
  const pts: [number, number][] = [];
  for (let i = 0; i < 4; i++) for (let j = 0; j < 4; j++) pts.push([-0.27 + i * 0.18, -0.27 + j * 0.18]);
  pts.sort((a, b) => a[0] + a[1] - b[0] - b[1]);
  pts.forEach(([x, y], n) => { c.save(); const [px, py] = g.p([x, y, 9]); c.translate(px, py); flowers(c, k, 900 + n); c.restore(); });
}
