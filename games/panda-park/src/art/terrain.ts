// 等角地面 Tile 與地台側面，配色與筆觸取自原版的草地紋理（genGroundTex）。
// 原點在 Tile 中心；tw、th 是 Tile 在貼圖中的寬高（像素）。
import { Ctx, col, mulberry32, TAU } from './paint';

const MOT = ['#9fd26a', '#6faa45', '#a9d878', '#7cba4e', '#b5dd82', '#5f9c3c', '#92c95f'];
const GR = ['#4f8d34', '#5f9e3d', '#6daa44', '#7ab64d', '#88c158', '#96cb62', '#a5d46e', '#b3dc7a', '#c2e386'];

function diamond(c: Ctx, tw: number, th: number, grow: number) {
  const hw = tw / 2 + grow, hh = th / 2 + grow / 2;
  c.beginPath(); c.moveTo(0, -hh); c.lineTo(hw, 0); c.lineTo(0, hh); c.lineTo(-hw, 0); c.closePath();
}

/** 草地 Tile：bleed 是往外多畫的像素，避免相鄰 Tile 間出現細縫 */
export function drawGrassTile(c: Ctx, tw: number, th: number, seed: number, bleed: number, opts: { flowers?: number; pebbles?: number } = {}) {
  const rr = mulberry32(seed), R = (a: number, b: number) => a + (b - a) * rr();
  c.save(); diamond(c, tw, th, bleed); c.clip();
  c.fillStyle = '#86c158'; c.fillRect(-tw, -th, tw * 2, th * 2);
  const g = c.createLinearGradient(-tw / 2, -th / 2, tw / 2, th / 2);
  g.addColorStop(0, 'rgba(255,255,210,.10)'); g.addColorStop(1, 'rgba(10,50,10,.06)'); c.fillStyle = g; c.fillRect(-tw, -th, tw * 2, th * 2);
  // 斑駁色塊（對比壓低，讓 Tile 拼起來不會出現格線感）
  for (let i = 0; i < 26; i++) {
    const px = R(-tw / 2, tw / 2), py = R(-th / 2, th / 2), r = tw * R(0.05, 0.16), cc = MOT[(rr() * MOT.length) | 0];
    const gg = c.createRadialGradient(px, py, 0, px, py, r); gg.addColorStop(0, col(cc, R(0.12, 0.26))); gg.addColorStop(1, col(cc, 0));
    c.fillStyle = gg; c.fillRect(px - r, py - r, 2 * r, 2 * r);
  }
  // 草葉短筆觸
  c.lineCap = 'round';
  const strokes = (n: number, lw: number, alpha: number, lenK: number) => {
    for (let ci = 0; ci < GR.length; ci++) {
      c.strokeStyle = GR[ci]; c.globalAlpha = alpha; c.lineWidth = lw; c.beginPath();
      for (let i = 0; i < n / GR.length; i++) {
        const px = R(-tw / 2, tw / 2), py = R(-th / 2, th / 2), len = tw * R(0.03, 0.07) * lenK, a = -Math.PI / 2 + R(-0.7, 0.7);
        c.moveTo(px, py); c.lineTo(px + Math.cos(a) * len, py + Math.sin(a) * len);
      }
      c.stroke();
    }
    c.globalAlpha = 1;
  };
  strokes(260, tw * 0.011, 0.55, 1); strokes(140, tw * 0.009, 0.75, 0.8);
  // 小花
  for (let i = 0; i < (opts.flowers ?? 3); i++) {
    const px = R(-tw / 3, tw / 3), py = R(-th / 3, th / 3), r = tw * R(0.012, 0.02);
    const cc = ['#ffffff', '#fff2a0', '#ffd0e0', '#e2d4ff'][(rr() * 4) | 0];
    for (let p = 0; p < 5; p++) { const a = (p / 5) * TAU; c.fillStyle = cc; c.beginPath(); c.arc(px + Math.cos(a) * r, py + Math.sin(a) * r * 0.6, r * 0.75, 0, TAU); c.fill(); }
    c.fillStyle = '#ffc33d'; c.beginPath(); c.arc(px, py, r * 0.55, 0, TAU); c.fill();
  }
  // 小石子
  for (let i = 0; i < (opts.pebbles ?? 2); i++) {
    const px = R(-tw / 3, tw / 3), py = R(-th / 3, th / 3), r = tw * R(0.01, 0.022);
    c.fillStyle = 'rgba(70,80,50,.3)'; c.beginPath(); c.ellipse(px + r * 0.4, py + r * 0.3, r, r * 0.6, 0, 0, TAU); c.fill();
    const gg = c.createRadialGradient(px - r * 0.4, py - r * 0.4, 0, px, py, r); gg.addColorStop(0, '#f1ece2'); gg.addColorStop(1, '#a8a196');
    c.fillStyle = gg; c.beginPath(); c.ellipse(px, py, r, r * 0.6, 0, 0, TAU); c.fill();
  }
  c.restore();
}

const STRATA: [number, string][] = [[0, '#4e6a2c'], [0.06, '#5b3e26'], [0.12, '#6c4a2f'], [0.38, '#7f573a'], [0.62, '#946848'], [0.85, '#8a5f40'], [1, '#5f3f2a']];

/** 地台側面（分層土壤）。side：'L' 是沿左下邊、'R' 是沿右下邊；depth 是厚度（像素） */
export function drawEdge(c: Ctx, tw: number, th: number, depth: number, side: 'L' | 'R', seed: number) {
  const hw = tw / 2, hh = th / 2, s = side === 'L' ? -1 : 1;
  // 側面四邊形：Tile 下緣的一條邊，往下延伸 depth
  const quad = (t0: number, t1: number) => {
    c.beginPath();
    c.moveTo(s * hw, t0 * depth); c.lineTo(0, hh + t0 * depth); c.lineTo(0, hh + t1 * depth); c.lineTo(s * hw, t1 * depth); c.closePath();
  };
  for (let i = 0; i < STRATA.length - 1; i++) { c.fillStyle = STRATA[i][1]; quad(STRATA[i][0], Math.min(1, STRATA[i + 1][0] + 0.01)); c.fill(); }
  // 左面受光、右面背光（光從左上來）
  c.fillStyle = side === 'L' ? 'rgba(255,230,190,.10)' : 'rgba(20,10,5,.22)'; quad(0, 1); c.fill();
  // 草皮唇邊與小石子
  c.fillStyle = '#5d9a3b'; quad(0, 0.09); c.fill();
  const rr = mulberry32(seed);
  for (let i = 0; i < 3; i++) {
    const t = rr(), h = 0.25 + rr() * 0.6, r = tw * (0.012 + rr() * 0.014);
    const x = s * hw * (1 - t), y = hh * t + h * depth;
    c.fillStyle = 'rgba(40,25,15,.25)'; c.beginPath(); c.ellipse(x + r * 0.2, y + r * 0.3, r, r * 0.7, 0, 0, TAU); c.fill();
    c.fillStyle = rr() < 0.5 ? '#b6a690' : '#c79a6b'; c.beginPath(); c.ellipse(x, y, r, r * 0.7, 0, 0, TAU); c.fill();
  }
}
