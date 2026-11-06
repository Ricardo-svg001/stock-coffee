// 熊貓寶寶：移植自原版（走路、坐著兩種動作）。座標單位是原版的「繪製單位」，
// 熊貓高約 110 單位，原點在腳底。
import { Ctx, ball, cs, mixc, mulberry32, TAU } from './paint';

const PB = '#2c2a34', PB2 = '#3d3a47', PSH = '#cfcad8';
export type Eyes = 'open' | 'blink' | 'happy' | 'sleep';

function whiteBall(c: Ctx, x: number, y: number, rx: number, ry: number) {
  const r = Math.max(rx, ry), g = c.createRadialGradient(x - rx * 0.35, y - ry * 0.42, r * 0.05, x - rx * 0.05, y - ry * 0.08, r * 1.08);
  g.addColorStop(0, '#ffffff'); g.addColorStop(0.5, '#fbf8f1'); g.addColorStop(0.85, '#e6e1e8'); g.addColorStop(1, PSH);
  c.fillStyle = g; c.beginPath(); c.ellipse(x, y, rx, ry, 0, 0, TAU); c.fill();
}
const blackBall = (c: Ctx, x: number, y: number, rx: number, ry: number, rot = 0) => ball(c, x, y, rx, ry, PB2, 0.26, 0.42, rot);

function fur(c: Ctx, cx: number, cy: number, rx: number, ry: number, a0: number, a1: number, n: number, len: number, seed: number) {
  const rr = mulberry32(seed); c.lineCap = 'round';
  for (let i = 0; i < n; i++) {
    const a = a0 + ((a1 - a0) * (i + rr())) / n, da = a + (rr() - 0.5) * 0.6, l = len * (0.55 + rr() * 0.6);
    const px = cx + Math.cos(a) * rx * 0.985, py = cy + Math.sin(a) * ry * 0.985, t = 0.5 + 0.5 * Math.cos(a + 2.3);
    c.strokeStyle = cs(mixc('#dcd7e2', '#ffffff', t * 0.85 + 0.15)); c.lineWidth = len * 0.42;
    c.beginPath(); c.moveTo(px - Math.cos(da) * l * 0.35, py - Math.sin(da) * l * 0.35); c.lineTo(px + Math.cos(da) * l * 0.65, py + Math.sin(da) * l * 0.65); c.stroke();
  }
}
function capsule(c: Ctx, x0: number, y0: number, x1: number, y1: number, w: number, far: boolean) {
  c.lineCap = 'round'; c.strokeStyle = far ? '#22202a' : PB; c.lineWidth = w; c.beginPath(); c.moveTo(x0, y0); c.lineTo(x1, y1); c.stroke();
  c.strokeStyle = far ? 'rgba(80,76,92,.35)' : 'rgba(110,105,125,.55)'; c.lineWidth = w * 0.35;
  c.beginPath(); c.moveTo(x0 - w * 0.18, y0 - w * 0.05); c.lineTo(x1 - w * 0.18, y1 - w * 0.12); c.stroke();
}
function sole(c: Ctx, x: number, y: number, s: number) {
  ball(c, x, y, s, s * 0.9, '#3a3640', 0.2, 0.3);
  c.fillStyle = '#8c7d8a'; c.beginPath(); c.ellipse(x, y + s * 0.15, s * 0.48, s * 0.38, 0, 0, TAU); c.fill();
  for (const d of [-0.45, 0, 0.45]) { c.beginPath(); c.arc(x + d * s, y - s * 0.42 + Math.abs(d) * s * 0.18, s * 0.17, 0, TAU); c.fill(); }
}

function pandaHead(c: Ctx, cx: number, cy: number, r: number, turn: number, eyes: Eyes, seed: number, mouth: 'smile' | 'open' = 'smile') {
  for (const s of [-1, 1]) {
    const far = s * turn < 0, k = far ? 1 - Math.abs(turn) * 0.25 : 1;
    const ex = cx + s * r * 0.72 * (1 - s * turn * 0.18) + turn * r * 0.1, ey = cy - r * 0.7;
    blackBall(c, ex, ey, r * 0.31 * k, r * 0.29);
    ball(c, ex - s * r * 0.05, ey + r * 0.04, r * 0.15 * k, r * 0.13, '#57525f', 0.2, 0.3);
  }
  whiteBall(c, cx, cy, r * 1.07, r * 0.95);
  fur(c, cx, cy, r * 1.07, r * 0.95, -Math.PI * 1.05, Math.PI * 0.05, 70, r * 0.085, seed);
  const mx = cx + turn * r * 0.36, my = cy + r * 0.34;
  const mg = c.createRadialGradient(mx - r * 0.08, my - r * 0.08, r * 0.02, mx, my, r * 0.36);
  mg.addColorStop(0, 'rgba(255,255,255,1)'); mg.addColorStop(1, 'rgba(255,255,255,0)');
  c.fillStyle = mg; c.beginPath(); c.ellipse(mx, my, r * 0.36, r * 0.25, 0, 0, TAU); c.fill();
  for (const s of [-1, 1]) {
    const far = s * turn < 0, k = far ? 1 - Math.abs(turn) * 0.42 : 1 + Math.abs(turn) * 0.05;
    const px = cx + s * r * 0.37 * (1 - s * turn * 0.28) + turn * r * 0.24, py = cy + r * 0.07;
    c.save(); c.translate(px, py);
    const g = c.createRadialGradient(-r * 0.06, -r * 0.1, r * 0.02, 0, 0, r * 0.34);
    g.addColorStop(0, '#4a4654'); g.addColorStop(1, '#26242d'); c.fillStyle = g;
    c.beginPath(); c.ellipse(0, 0, r * 0.2 * k, r * 0.25, -s * 0.55, 0, TAU); c.fill();
    c.beginPath(); c.ellipse(s * r * 0.07 * k, r * 0.1, r * 0.16 * k, r * 0.17, -s * 0.55, 0, TAU); c.fill();
    const ex = -s * r * 0.01 * k, ey = -r * 0.025, er = r * 0.118 * Math.min(1, k + 0.12);
    if (eyes === 'open') {
      c.fillStyle = '#625c6b'; c.beginPath(); c.ellipse(ex, ey, er * 1.12 * Math.min(1, k + 0.1), er * 1.12, 0, 0, TAU); c.fill();
      const ig = c.createRadialGradient(ex - er * 0.2, ey - er * 0.3, er * 0.1, ex, ey, er);
      ig.addColorStop(0, '#3b2b30'); ig.addColorStop(1, '#0c090e');
      c.fillStyle = ig; c.beginPath(); c.ellipse(ex, ey, er * Math.min(1, k + 0.1), er, 0, 0, TAU); c.fill();
      c.fillStyle = '#fff'; c.beginPath(); c.arc(ex - er * 0.3, ey - er * 0.34, er * 0.4, 0, TAU); c.fill();
      c.beginPath(); c.arc(ex + er * 0.35, ey + er * 0.32, er * 0.16, 0, TAU); c.fill();
    } else {
      c.strokeStyle = '#a49eae'; c.lineWidth = r * 0.05; c.lineCap = 'round'; c.beginPath();
      if (eyes === 'happy') { c.moveTo(ex - er * 0.85, ey + er * 0.25); c.quadraticCurveTo(ex, ey - er * 0.9, ex + er * 0.85, ey + er * 0.25); }
      else { c.moveTo(ex - er * 0.9, ey - er * 0.05); c.quadraticCurveTo(ex, ey + er * (eyes === 'sleep' ? 0.75 : 0.6), ex + er * 0.9, ey - er * 0.05); }
      c.stroke();
    }
    c.restore();
  }
  for (const s of [-1, 1]) {
    const far = s * turn < 0, k = far ? 1 - Math.abs(turn) * 0.45 : 1;
    const bx = cx + s * r * 0.62 * (1 - s * turn * 0.3) + turn * r * 0.2, by = cy + r * 0.38;
    const g = c.createRadialGradient(bx, by, 0, bx, by, r * 0.17 * k + r * 0.03);
    g.addColorStop(0, 'rgba(255,150,165,.75)'); g.addColorStop(1, 'rgba(255,150,165,0)');
    c.fillStyle = g; c.beginPath(); c.ellipse(bx, by, r * 0.2 * k + r * 0.03, r * 0.13, 0, 0, TAU); c.fill();
  }
  const nx = mx, ny = cy + r * 0.26;
  c.fillStyle = '#2b2830'; c.beginPath(); c.moveTo(nx - r * 0.085, ny - r * 0.03);
  c.quadraticCurveTo(nx, ny - r * 0.075, nx + r * 0.085, ny - r * 0.03); c.quadraticCurveTo(nx + r * 0.03, ny + r * 0.07, nx, ny + r * 0.075);
  c.quadraticCurveTo(nx - r * 0.03, ny + r * 0.07, nx - r * 0.085, ny - r * 0.03); c.fill();
  c.fillStyle = 'rgba(255,255,255,.55)'; c.beginPath(); c.ellipse(nx - r * 0.03, ny - r * 0.03, r * 0.025, r * 0.014, 0, 0, TAU); c.fill();
  c.strokeStyle = '#4a3f4a'; c.lineWidth = r * 0.035; c.lineCap = 'round';
  c.beginPath(); c.moveTo(nx, ny + r * 0.07); c.lineTo(nx, ny + r * 0.1); c.stroke();
  if (mouth === 'open') {
    c.fillStyle = '#a8505c'; c.beginPath(); c.ellipse(nx, ny + r * 0.17, r * 0.06, r * 0.055, 0, 0, TAU); c.fill();
    c.fillStyle = '#ff9aa8'; c.beginPath(); c.ellipse(nx, ny + r * 0.19, r * 0.035, r * 0.025, 0, 0, TAU); c.fill();
  } else {
    c.beginPath(); c.arc(nx - r * 0.06, ny + r * 0.1, r * 0.06, 0.1, Math.PI - 0.3); c.stroke();
    c.beginPath(); c.arc(nx + r * 0.06, ny + r * 0.1, r * 0.06, 0.3, Math.PI - 0.1); c.stroke();
  }
}

/** t：動作循環 0–1 */
export type Pose = 'walk' | 'sit' | 'eat' | 'hug' | 'sleep';
export function drawPanda(c: Ctx, pose: Pose, t: number, eyes: Eyes) {
  const p = t * TAU;
  if (pose === 'sleep') {
    // 趴著睡（照原版）：身體貼地、隨呼吸起伏，前腳墊在下巴
    const br = 1 + 0.03 * Math.sin(p);
    for (const s of [-1, 1]) blackBall(c, s * 28, -9, 11, 8, s * 0.3);
    whiteBall(c, 0, -15, 34, 16 * br);
    fur(c, 0, -15, 34, 16 * br, Math.PI * 1.0, Math.PI * 2.0, 40, 2.5, 13);
    c.save(); c.beginPath(); c.ellipse(0, -15, 34, 16 * br, 0, 0, TAU); c.clip(); c.fillStyle = PB; c.beginPath(); c.ellipse(0, -26, 26, 10, 0, 0, TAU); c.fill(); c.restore();
    for (const s of [-1, 1]) blackBall(c, s * 13, -6, 11, 6.5, 0);
    c.save(); c.translate(0, -27 + Math.sin(p) * 0.6); c.rotate(0.1); pandaHead(c, 0, 0, 26, 0, 'sleep', 9); c.restore();
    return;
  }
  if (pose === 'walk') {
    const bob = -(1 - Math.cos(2 * p)) * 0.9;
    const leg = (x: number, ph: number, far: boolean) => {
      const sw = Math.sin(p + ph), lift = Math.max(0, Math.cos(p + ph)) * 3.2;
      const fx = x + sw * 5.5, fy = -4.5 - lift;
      capsule(c, x, -17 + bob, fx, fy, far ? 13 : 14.5, far);
      ball(c, fx + 1.6, fy + 0.8, 7.4, 5, far ? '#232129' : PB2, 0.18, 0.35);
    };
    leg(20, Math.PI, true); leg(-14, 0, true);
    whiteBall(c, -2, -22 + bob, 30, 18.5);
    fur(c, -2, -22 + bob, 30, 18.5, Math.PI * 0.82, Math.PI * 1.75, 44, 2.6, 7);
    ball(c, -31, -27 + bob, 5.5, 5, '#f4f0ea', 0.5, 0.25);
    c.save(); c.beginPath(); c.ellipse(-2, -22 + bob, 30, 18.5, 0, 0, TAU); c.clip();
    const g = c.createRadialGradient(10, -32 + bob, 2, 14, -22 + bob, 24);
    g.addColorStop(0, '#4b4756'); g.addColorStop(1, '#25232c'); c.fillStyle = g;
    c.beginPath(); c.ellipse(15, -21 + bob, 11, 24, 0.32, 0, TAU); c.fill(); c.restore();
    leg(16, 0, false); leg(-19, Math.PI, false);
    pandaHead(c, 25, -41 + bob * 1.3, 25, 0.5, eyes, 3);
  } else {
    const br = 1 + 0.014 * Math.sin(p), eat = pose === 'eat', hug = pose === 'hug';
    const chew = eat ? Math.sin(p * 2) : 0, hb = eat ? chew * 1.1 : 0;
    whiteBall(c, 0, -29, 28, 28 * br);
    fur(c, 0, -29, 28, 28 * br, Math.PI * 0.55, Math.PI * 2.45, 60, 2.6, 11);
    const bg = c.createRadialGradient(3, -23, 1, 2, -22, 19);
    bg.addColorStop(0, 'rgba(255,255,255,.95)'); bg.addColorStop(1, 'rgba(255,255,255,0)');
    c.fillStyle = bg; c.beginPath(); c.ellipse(2, -22, 18, 17, 0, 0, TAU); c.fill();
    c.save(); c.beginPath(); c.ellipse(0, -29, 27, 28 * br, 0, 0, TAU); c.clip();
    c.fillStyle = PB; c.beginPath(); c.ellipse(0, -50, 27, 9, 0, 0, TAU); c.fill(); c.restore();
    for (const s of [-1, 1]) { capsule(c, s * 17, -15, s * 21, -7, 15, false); sole(c, s * 21, -8, 7.2); }
    if (hug) {
      // 抱東西：手臂往前圈，手掌另外畫在抱著的東西前面（drawPaws）
      for (const s of [-1, 1]) capsule(c, s * 21, -46, s * 13, -35, 13.5, false);
      pandaHead(c, 0, -66 + Math.sin(p) * 0.8, 29, 0, eyes, 5);
    } else if (!eat) {
      for (const s of [-1, 1]) { capsule(c, s * 20, -45, s * 14, -31, 13.5, false); ball(c, s * 13, -29, 7.6, 7, PB2, 0.25, 0.35); }
      pandaHead(c, 0, -66, 29, 0, eyes, 5);
    } else {
      // 啃竹筍：頭隨咀嚼上下動，雙手捧著竹筍（照原版）
      pandaHead(c, 0, -66 + hb, 29, 0, eyes, 5, chew > 0 ? 'open' : 'smile');
      c.save(); c.translate(0, -38 + hb * 0.6); c.rotate(-0.12 + chew * 0.04);
      const H = 26, W = 11, g = c.createLinearGradient(-W / 2, 0, W / 2, 0);
      g.addColorStop(0, '#f2cb86'); g.addColorStop(0.5, '#d59c55'); g.addColorStop(1, '#9a6634');
      c.fillStyle = g; c.beginPath(); c.moveTo(-W / 2, 8); c.quadraticCurveTo(-W * 0.6, -H * 0.35, 0, -H * 0.55);
      c.quadraticCurveTo(W * 0.6, -H * 0.35, W / 2, 8); c.closePath(); c.fill();
      c.strokeStyle = 'rgba(120,70,30,.55)'; c.lineWidth = 0.9;
      for (let i = 0; i < 3; i++) { c.beginPath(); c.moveTo(-W * 0.5 + i, 4 - i * 6); c.quadraticCurveTo(0, -2 - i * 6, W * 0.5 - i, 4 - i * 6); c.stroke(); }
      c.fillStyle = '#a5c45a'; c.beginPath(); c.moveTo(-2, -H * 0.48); c.quadraticCurveTo(0, -H * 0.62, 2, -H * 0.48); c.fill();
      c.restore();
      for (const s of [-1, 1]) { capsule(c, s * 20, -45, s * 9, -36 + hb * 0.5, 13, false); ball(c, s * 7.5, -36 + hb * 0.5, 7.2, 6.6, PB2, 0.25, 0.35); }
    }
  }
}

/** 手掌：畫在熊貓抱著（both）或拉著線（one）的東西前面；座標系和 drawPanda 一樣 */
export function drawPaws(c: Ctx, which: 'both' | 'one') {
  if (which === 'both') for (const s of [-1, 1]) ball(c, s * 12, -33, 7, 6.4, PB2, 0.25, 0.35);
  else ball(c, 12, -36, 6.6, 6, PB2, 0.25, 0.35);
}

/** 熊貓腳下的影子（另外一張貼圖，畫在地面層之上、物件層之下） */
export function drawPandaShadow(c: Ctx, w: number, h: number) {
  const g = c.createRadialGradient(0, 0, 0, 0, 0, w);
  g.addColorStop(0, 'rgba(30,50,25,.42)'); g.addColorStop(0.6, 'rgba(30,50,25,.2)'); g.addColorStop(1, 'rgba(30,50,25,0)');
  c.save(); c.scale(1, h / w); c.fillStyle = g; c.beginPath(); c.arc(0, 0, w, 0, TAU); c.fill(); c.restore();
}
