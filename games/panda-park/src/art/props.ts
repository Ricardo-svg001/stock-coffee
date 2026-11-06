// 糧食槽（移植自原版）、愛心、金幣、肚子餓泡泡、選取光圈。原點在落地點。
import { Ctx, ball, leaf, mulberry32, softShadow, TAU } from './paint';

export function drawTrough(c: Ctx, k: number, level: number) {
  const W = 0.1 * k, H = 0.03 * k, D = 0.023 * k, rr = mulberry32(31);
  softShadow(c, W * 0.06, 0, W * 0.62, D * 0.6, 0.5, [40, 50, 25]);
  for (const s of [-1, 1]) {
    const g = c.createLinearGradient(0, 0, 0, -H); g.addColorStop(0, '#6b4426'); g.addColorStop(1, '#9a6a40');
    c.fillStyle = g; c.fillRect(s * W * 0.42 - k * 0.004, -k * 0.006, k * 0.008, k * 0.006);
  }
  const top = [[-W / 2, -H], [W / 2, -H], [W * 0.46, -H - D], [-W * 0.46, -H - D]];
  const pg = () => { c.beginPath(); top.forEach((p, i) => (i ? c.lineTo(p[0], p[1]) : c.moveTo(p[0], p[1]))); c.closePath(); };
  pg(); c.fillStyle = '#4a2f1b'; c.fill();
  c.save(); pg(); c.clip(); c.fillStyle = '#6d4729'; c.fillRect(-W, -H - D, W * 2, D * 0.45); c.restore();
  if (level > 0) {   // 飼料堆
    const n = Math.round(30 + level * 2.2), mound = D * (0.15 + level * 0.012);
    const cols = ['#9cc45c', '#7fa848', '#b9d070', '#c7a868', '#a58a52', '#d9c98a'];
    const pel: [number, number, number, string][] = [];
    for (let i = 0; i < n; i++) {
      const t = rr() * 2 - 1, x = t * W * 0.44, hgt = mound * (1 - t * t * 0.8);
      pel.push([x, -H - rr() * D * 0.85 - hgt * rr() * 0.9 + D * 0.1, k * (0.0028 + rr() * 0.0018), cols[(rr() * cols.length) | 0]]);
    }
    pel.sort((a, b) => a[1] - b[1]);
    for (const p of pel) ball(c, p[0], p[1], p[2], p[2] * 0.82, p[3], 0.45, 0.35);
    for (let i = 0; i < Math.round(level / 12); i++) leaf(c, (rr() * 2 - 1) * W * 0.35, -H - D * 0.4 - mound * 0.6, k * 0.014, -Math.PI / 2 + (rr() - 0.5) * 1.6, k * 0.003, '#6fb84a');
  }
  const g = c.createLinearGradient(0, -H, 0, 0); g.addColorStop(0, '#e0ae72'); g.addColorStop(0.5, '#c08850'); g.addColorStop(1, '#8d5b33');
  c.fillStyle = g; c.beginPath(); c.moveTo(-W / 2, -H); c.lineTo(W / 2, -H); c.lineTo(W * 0.47, -k * 0.004); c.lineTo(-W * 0.47, -k * 0.004); c.closePath(); c.fill();
  c.strokeStyle = 'rgba(110,65,32,.55)'; c.lineWidth = k * 0.0012;
  for (let i = 1; i < 3; i++) { const y = -H + (H * i) / 3; c.beginPath(); c.moveTo(-W * 0.49, y); c.lineTo(W * 0.49, y); c.stroke(); }
  c.fillStyle = 'rgba(255,235,200,.55)'; c.fillRect(-W / 2, -H, W, k * 0.0025);
  for (const s of [-1, 1]) {
    c.fillStyle = s < 0 ? '#d39c62' : '#8a5a34'; c.beginPath();
    c.moveTo((s * W) / 2, -H); c.lineTo(s * W * 0.46, -H - D); c.lineTo(s * W * 0.43, -H - D + k * 0.004); c.lineTo(s * W * 0.47, -k * 0.004); c.closePath(); c.fill();
  }
  c.fillStyle = '#8cc65a'; c.fillRect(-W * 0.3, -H * 0.62, W * 0.6, k * 0.004);
  c.fillStyle = 'rgba(60,100,40,.6)'; for (const x of [-0.15, 0.12]) c.fillRect(W * x, -H * 0.62, k * 0.0015, k * 0.004);
}
export const troughLevelIdx = (f: number) => (f <= 0 ? 0 : f < 30 ? 1 : f < 55 ? 2 : f < 80 ? 3 : 4);
export const TROUGH_LEVELS = [0, 20, 45, 70, 100];

export function drawHeart(c: Ctx, s: number) {
  c.fillStyle = '#ff8fb1'; c.beginPath(); c.moveTo(0, s * 0.35);
  c.bezierCurveTo(-s * 1.1, -s * 0.35, -s * 0.45, -s * 1.05, 0, -s * 0.45);
  c.bezierCurveTo(s * 0.45, -s * 1.05, s * 1.1, -s * 0.35, 0, s * 0.35); c.fill();
  c.fillStyle = 'rgba(255,255,255,.55)'; c.beginPath(); c.ellipse(-s * 0.38, -s * 0.45, s * 0.16, s * 0.1, -0.6, 0, TAU); c.fill();
}

export function drawCoin(c: Ctx, r: number) {
  const g = c.createRadialGradient(-r * 0.3, -r * 0.35, r * 0.1, 0, 0, r);
  g.addColorStop(0, '#ffe9a6'); g.addColorStop(0.6, '#f6b73c'); g.addColorStop(1, '#d9901c');
  c.fillStyle = g; c.beginPath(); c.arc(0, 0, r, 0, TAU); c.fill();
  c.fillStyle = 'rgba(255,255,255,.95)'; c.font = `800 ${r * 1.15}px sans-serif`; c.textAlign = 'center'; c.textBaseline = 'middle'; c.fillText('$', 0, r * 0.06);
}

/** 頭上的「肚子餓」泡泡：crit＝快餓壞了（紅框） */
export function drawBubble(c: Ctx, s: number, crit: boolean, emojiFont: string) {
  c.shadowColor = 'rgba(90,60,40,.25)'; c.shadowBlur = s * 0.13; c.shadowOffsetY = s * 0.03;
  c.fillStyle = crit ? '#ffe3df' : '#ffffff';
  c.beginPath(); c.arc(0, -s * 0.62, s / 2 - s * 0.1, 0, TAU); c.fill();
  c.beginPath(); c.moveTo(-s * 0.13, -s * 0.2); c.lineTo(0, 0); c.lineTo(s * 0.13, -s * 0.2); c.fill();
  c.shadowColor = 'transparent';
  if (crit) { c.strokeStyle = '#e46a5f'; c.lineWidth = s * 0.07; c.beginPath(); c.arc(0, -s * 0.62, s / 2 - s * 0.12, 0, TAU); c.stroke(); }
  c.font = `${s * 0.5}px ${emojiFont}`; c.textAlign = 'center'; c.textBaseline = 'middle'; c.fillText('🎋', 0, -s * 0.6);
}

/** 選取光圈（畫在地上，等角橢圓） */
export function drawRing(c: Ctx, rx: number, ry: number, lw: number) {
  c.strokeStyle = 'rgba(255,255,255,.95)'; c.lineWidth = lw; c.setLineDash([lw * 2.2, lw * 2.2]);
  c.beginPath(); c.ellipse(0, 0, rx, ry, 0, 0, TAU); c.stroke(); c.setLineDash([]);
}

export const EMOJI_FONT = '"Apple Color Emoji","Segoe UI Emoji","Noto Color Emoji",sans-serif';

/** emoji 精靈：原點在底部中央 */
export function drawEmoji(c: Ctx, e: string, px: number) {
  c.font = `${px}px ${EMOJI_FONT}`; c.textAlign = 'center'; c.textBaseline = 'bottom'; c.fillText(e, 0, 0);
}

/** 玩耍特效（白色為主，畫面上再染色）：星星、音符、泡泡、Zzz、字、閃光；原點在中心 */
export function drawStar(c: Ctx, r: number) {
  c.fillStyle = '#ffffff'; c.beginPath();
  for (let i = 0; i < 8; i++) { const a = (i * Math.PI) / 4 - Math.PI / 2, rr = i % 2 ? r * 0.38 : r; c.lineTo(Math.cos(a) * rr, Math.sin(a) * rr); }
  c.closePath(); c.fill();
}
export function drawGlyph(c: Ctx, g: string, px: number, col = '#ffffff') {
  c.font = `800 ${px}px "Avenir Next","PingFang TC","Noto Sans CJK TC",sans-serif`; c.textAlign = 'center'; c.textBaseline = 'middle';
  c.lineWidth = px * 0.16; c.strokeStyle = 'rgba(255,255,255,.9)'; c.strokeText(g, 0, 0);
  c.fillStyle = col; c.fillText(g, 0, 0);
}
export function drawSoapBubble(c: Ctx, r: number) {
  const g = c.createRadialGradient(-r * 0.3, -r * 0.3, r * 0.1, 0, 0, r);
  g.addColorStop(0, 'rgba(255,255,255,.15)'); g.addColorStop(0.75, 'rgba(200,235,255,.35)'); g.addColorStop(1, 'rgba(160,210,255,.8)');
  c.fillStyle = g; c.beginPath(); c.arc(0, 0, r, 0, TAU); c.fill();
  c.fillStyle = 'rgba(255,255,255,.9)'; c.beginPath(); c.ellipse(-r * 0.38, -r * 0.4, r * 0.22, r * 0.13, -0.7, 0, TAU); c.fill();
}
/** 字的小泡泡（好痛！、哈啾！） */
export function drawWord(c: Ctx, t: string, px: number, col: string) {
  c.font = `800 ${px}px "PingFang TC","Noto Sans CJK TC",sans-serif`;
  const w = c.measureText(t).width + px * 0.9, h = px * 1.5;
  c.shadowColor = 'rgba(90,60,40,.25)'; c.shadowBlur = px * 0.3; c.shadowOffsetY = px * 0.08;
  c.fillStyle = '#ffffff'; c.beginPath(); c.roundRect(-w / 2, -h / 2, w, h, h / 2); c.fill();
  c.shadowColor = 'transparent';
  c.fillStyle = col; c.textAlign = 'center'; c.textBaseline = 'middle'; c.fillText(t, 0, px * 0.05);
}
export function drawFlash(c: Ctx, r: number) {
  const g = c.createRadialGradient(0, 0, 0, 0, 0, r);
  g.addColorStop(0, 'rgba(255,255,255,1)'); g.addColorStop(0.35, 'rgba(255,255,240,.8)'); g.addColorStop(1, 'rgba(255,255,220,0)');
  c.fillStyle = g; c.beginPath(); c.arc(0, 0, r, 0, TAU); c.fill();
}
