// 動物（2.0）：可愛風格手繪，大頭、圓眼睛、腮紅，跟熊貓同一種畫風。
// 每隻動物拆成幾個部位（身體、頭、眨眼的頭、腳、尾巴），由 AnimalRig 組起來做走路、吃飯、呼吸、搖尾巴等動作。
// 座標單位：1 = 動物的身高（朝右站，地面 y = 0，往上是負的）。每個部位以自己的轉軸為原點作畫。
import { ball, Ctx, dk, lt, TAU } from './paint';

export type Gait = 'walk' | 'hop' | 'waddle' | 'crawl';
export type Box = [number, number, number, number];
export interface Part { box: Box; draw: (c: Ctx) => void }
export interface RigSpec {
  k: string;
  gait: Gait;
  bird: boolean;
  /** 身體中心、脖子（頭的轉軸）、尾巴根部、腳的髖關節（前、後；鳥只有一對） */
  body: [number, number]; neck: [number, number]; tail: [number, number] | null;
  hips: number[]; hipY: number;
  /** 頭頂高度（泡泡位置）、半寬（點擊範圍） */
  top: number; half: number;
  parts: { body: Part; head: Part; headB: Part; leg: Part; tail?: Part };
}

// ---------- 共用小工具 ----------
function eye(c: Ctx, x: number, y: number, r: number, blink: boolean) {
  if (blink) {
    c.strokeStyle = '#3a2a22'; c.lineWidth = r * 0.45; c.lineCap = 'round';
    c.beginPath(); c.arc(x, y - r * 0.2, r * 0.8, 0.25 * Math.PI, 0.75 * Math.PI); c.stroke();
    return;
  }
  c.fillStyle = '#2b211d'; c.beginPath(); c.ellipse(x, y, r * 0.82, r, 0, 0, TAU); c.fill();
  c.fillStyle = 'rgba(120,90,80,.55)'; c.beginPath(); c.ellipse(x, y + r * 0.45, r * 0.55, r * 0.4, 0, 0, TAU); c.fill();
  c.fillStyle = '#fff'; c.beginPath(); c.arc(x + r * 0.28, y - r * 0.38, r * 0.36, 0, TAU); c.fill();
  c.beginPath(); c.arc(x - r * 0.3, y + r * 0.3, r * 0.16, 0, TAU); c.fill();
}
function cheek(c: Ctx, x: number, y: number, r: number) {
  const g = c.createRadialGradient(x, y, 0, x, y, r);
  g.addColorStop(0, 'rgba(255,128,140,.55)'); g.addColorStop(1, 'rgba(255,128,140,0)');
  c.fillStyle = g; c.beginPath(); c.ellipse(x, y, r, r * 0.7, 0, 0, TAU); c.fill();
}
function capsule(c: Ctx, len: number, w: number, base: string, paw: string | null) {
  const g = c.createLinearGradient(-w / 2, 0, w / 2, 0);
  g.addColorStop(0, lt(base, 0.25)); g.addColorStop(0.5, base); g.addColorStop(1, dk(base, 0.22));
  c.fillStyle = g; c.beginPath();
  c.moveTo(-w / 2, 0); c.lineTo(-w / 2, len - w / 2); c.arc(0, len - w / 2, w / 2, Math.PI, 0, true); c.lineTo(w / 2, 0); c.closePath(); c.fill();
  if (paw) { c.fillStyle = paw; c.beginPath(); c.ellipse(w * 0.08, len - w * 0.32, w * 0.56, w * 0.36, 0, 0, TAU); c.fill(); }
}
function smile(c: Ctx, x: number, y: number, r: number) {
  c.strokeStyle = '#5a3a30'; c.lineWidth = r * 0.22; c.lineCap = 'round';
  c.beginPath(); c.arc(x - r * 0.5, y, r * 0.5, 0.1 * Math.PI, 0.9 * Math.PI); c.stroke();
  c.beginPath(); c.arc(x + r * 0.5, y, r * 0.5, 0.1 * Math.PI, 0.9 * Math.PI); c.stroke();
}

// ---------- 四腳動物 ----------
type Ear = 'point' | 'long' | 'flop' | 'pig' | 'tuft' | 'deer' | 'round' | 'none';
type Snout = 'cat' | 'dog' | 'pig' | 'bunny' | 'deer' | 'sloth' | 'sheep' | 'hedge';
type Tail = 'cat' | 'dog' | 'curl' | 'puff' | 'bushy' | 'deer' | 'nub' | 'none';
interface QuadOpt {
  k: string; gait: Gait; fur: string; belly: string; inner: string; dark?: string;
  ear: Ear; snout: Snout; tail: Tail; mark?: 'tabby' | 'spots' | 'wool' | 'mask' | 'spikes' | 'shell';
  /** 頭半徑、身體半徑、腳長、腳寬、身體高度 */
  hr: number; brx: number; bry: number; leg: number; lw: number; legCol?: string; paw?: string | null;
  muzzle?: string; face?: string;
}

function quadHead(o: QuadOpt, blink: boolean) {
  const r = o.hr, hx = r * 0.55, hy = -r * 0.75;   // 頭的中心相對脖子
  return (c: Ctx) => {
    const fur = o.face ?? o.fur;
    // 後面的耳朵
    const earL = (side: number) => {
      const ex = hx + side * r * 0.42, ey = hy - r * 0.72;
      switch (o.ear) {
        case 'point': case 'deer': {
          const big = o.ear === 'deer' ? 1.3 : 1, sx = side * 0.12;
          c.fillStyle = side < 0 ? dk(fur, 0.12) : fur; c.beginPath();
          c.moveTo(ex - r * 0.3 * big, ey + r * 0.32); c.quadraticCurveTo(ex - r * 0.1 + sx, ey - r * 0.55 * big, ex + r * 0.05 + sx, ey - r * 0.5 * big); c.quadraticCurveTo(ex + r * 0.25, ey - r * 0.1, ex + r * 0.3 * big, ey + r * 0.3); c.fill();
          c.fillStyle = o.inner; c.beginPath();
          c.moveTo(ex - r * 0.16 * big, ey + r * 0.22); c.quadraticCurveTo(ex - r * 0.04 + sx, ey - r * 0.35 * big, ex + r * 0.04 + sx, ey - r * 0.32 * big); c.quadraticCurveTo(ex + r * 0.14, ey, ex + r * 0.17 * big, ey + r * 0.22); c.fill();
          break;
        }
        case 'long': {
          c.save(); c.translate(ex, ey + r * 0.15); c.rotate(side * 0.18 - 0.08);
          ball(c, 0, -r * 0.62, r * 0.22, r * 0.68, side < 0 ? dk(fur, 0.1) : fur, 0.35, 0.2);
          c.fillStyle = o.inner; c.beginPath(); c.ellipse(r * 0.02, -r * 0.6, r * 0.1, r * 0.5, 0, 0, TAU); c.fill();
          c.restore(); break;
        }
        case 'flop': {
          if (side < 0) break;
          c.save(); c.translate(hx - r * 0.55, hy - r * 0.35); c.rotate(0.5);
          ball(c, 0, r * 0.35, r * 0.24, r * 0.48, o.dark ?? dk(fur, 0.3), 0.3, 0.25); c.restore(); break;
        }
        case 'pig': {
          c.fillStyle = side < 0 ? dk(fur, 0.12) : dk(fur, 0.04); c.beginPath();
          c.moveTo(ex - r * 0.25, ey + r * 0.3); c.lineTo(ex + side * r * 0.08, ey - r * 0.25); c.lineTo(ex + r * 0.28, ey + r * 0.25); c.fill(); break;
        }
        case 'tuft': {
          c.fillStyle = side < 0 ? dk(fur, 0.12) : fur; c.beginPath();
          c.moveTo(ex - r * 0.2, ey + r * 0.3); c.quadraticCurveTo(ex - r * 0.05, ey - r * 0.4, ex + r * 0.02, ey - r * 0.55); c.quadraticCurveTo(ex + r * 0.2, ey - r * 0.1, ex + r * 0.22, ey + r * 0.3); c.fill();
          c.fillStyle = o.inner; c.beginPath(); c.ellipse(ex + r * 0.01, ey + r * 0.05, r * 0.08, r * 0.18, 0, 0, TAU); c.fill();
          break;
        }
        case 'round': {
          ball(c, ex - side * r * 0.12, ey + r * 0.22, r * 0.2, r * 0.17, side < 0 ? dk(o.dark ?? fur, 0.1) : (o.dark ?? fur), 0.3, 0.25); break;
        }
      }
    };
    earL(-1);
    if (o.ear === 'flop') earL(1);
    // 頭
    if (o.mark === 'wool') {   // 綿羊：臉在毛球裡
      for (let i = 0; i < 9; i++) { const a = -Math.PI * 0.95 + (i / 8) * Math.PI * 1.1; ball(c, hx + Math.cos(a) * r * 0.85, hy + Math.sin(a) * r * 0.75 - r * 0.05, r * 0.32, r * 0.3, '#fbf8f1', 0.5, 0.18); }
    }
    ball(c, hx, hy, r, r * 0.92, fur, 0.42, 0.25);
    if (o.mark === 'tabby') {
      c.strokeStyle = dk(fur, 0.28, 0.7); c.lineWidth = r * 0.09; c.lineCap = 'round';
      for (const dx of [-0.18, 0, 0.18]) { c.beginPath(); c.moveTo(hx + r * dx, hy - r * 0.88); c.lineTo(hx + r * dx * 1.2, hy - r * 0.6); c.stroke(); }
    }
    if (o.mark === 'mask') {   // 樹懶：淺色臉＋眼周深色條紋
      ball(c, hx + r * 0.12, hy + r * 0.05, r * 0.78, r * 0.62, o.muzzle ?? '#efe2cf', 0.3, 0.1);
      c.fillStyle = '#5b4434';
      for (const ex of [hx - r * 0.12, hx + r * 0.42]) { c.save(); c.translate(ex, hy); c.rotate(-0.35); c.beginPath(); c.ellipse(0, 0, r * 0.26, r * 0.13, 0, 0, TAU); c.fill(); c.restore(); }
    }
    if (o.ear !== 'flop') earL(1);
    // 嘴巴部分
    const mx = hx + r * 0.45, my = hy + r * 0.3;
    switch (o.snout) {
      case 'cat': case 'bunny': {
        ball(c, mx - r * 0.02, my - r * 0.02, r * 0.3, r * 0.2, o.muzzle ?? lt(fur, 0.55), 0.3, 0.08);
        c.fillStyle = o.snout === 'bunny' ? '#ff9fb0' : '#e8798a'; c.beginPath(); c.ellipse(mx + r * 0.05, my - r * 0.1, r * 0.07, r * 0.05, 0, 0, TAU); c.fill();
        smile(c, mx + r * 0.05, my - r * 0.02, r * 0.09); break;
      }
      case 'dog': case 'deer': {
        const L = o.snout === 'deer' ? 0.42 : 0.38;
        ball(c, mx + r * 0.08, my - r * 0.02, r * L, r * 0.24, o.muzzle ?? lt(fur, 0.6), 0.35, 0.1);
        ball(c, mx + r * (L + 0.02), my - r * 0.1, r * 0.12, r * 0.09, '#3b2a24', 0.6, 0.2);
        smile(c, mx + r * 0.2, my + r * 0.04, r * 0.08); break;
      }
      case 'pig': {
        ball(c, mx + r * 0.12, my - r * 0.06, r * 0.26, r * 0.2, lt(fur, 0.2), 0.25, 0.15);
        c.fillStyle = dk(fur, 0.4); for (const dx of [-0.07, 0.09]) { c.beginPath(); c.ellipse(mx + r * (0.12 + dx), my - r * 0.06, r * 0.04, r * 0.07, 0, 0, TAU); c.fill(); }
        break;
      }
      case 'sheep': case 'sloth': {
        c.fillStyle = '#3a2a24'; c.beginPath(); c.ellipse(mx + r * 0.05, my - r * 0.08, r * 0.08, r * 0.06, 0, 0, TAU); c.fill();
        smile(c, mx + r * 0.05, my, r * 0.08); break;
      }
      case 'hedge': {
        ball(c, mx + r * 0.25, my - r * 0.02, r * 0.4, r * 0.2, lt(fur, 0.15), 0.3, 0.12);
        ball(c, mx + r * 0.62, my - r * 0.06, r * 0.1, r * 0.09, '#2e2220', 0.6, 0.2); break;
      }
    }
    // 眼睛（3/4 側臉：兩隻都看得到，靠右）
    eye(c, hx + r * 0.42, hy - r * 0.1, r * 0.15, blink);
    eye(c, hx - r * 0.1, hy - r * 0.12, r * 0.13, blink);
    cheek(c, hx + r * 0.55, hy + r * 0.25, r * 0.17);
    cheek(c, hx - r * 0.25, hy + r * 0.22, r * 0.14);
  };
}

function quadBody(o: QuadOpt) {
  return (c: Ctx) => {
    const rx = o.brx, ry = o.bry;
    if (o.mark === 'wool') {
      for (let i = 0; i < 14; i++) { const a = (i / 14) * TAU; ball(c, Math.cos(a) * rx * 0.85, Math.sin(a) * ry * 0.8 - ry * 0.05, ry * 0.42, ry * 0.4, '#f6f2e8', 0.5, 0.2); }
      ball(c, 0, -ry * 0.05, rx * 0.9, ry * 0.85, '#fbf8f1', 0.45, 0.15);
      for (let i = 0; i < 6; i++) { const a = -2.6 + i * 0.5; ball(c, Math.cos(a) * rx * 0.45, Math.sin(a) * ry * 0.4, ry * 0.3, ry * 0.26, '#fffdf7', 0.5, 0.12); }
      return;
    }
    if (o.mark === 'spikes') {
      for (let i = 0; i < 26; i++) {
        const a = -Math.PI * 1.02 + (i / 25) * Math.PI * 1.04, x = Math.cos(a) * rx * 0.85, y = Math.sin(a) * ry * 0.85;
        c.fillStyle = i % 2 ? dk(o.fur, 0.15) : o.fur; c.beginPath();
        c.moveTo(x - Math.sin(a) * ry * 0.18, y + Math.cos(a) * ry * 0.18); c.lineTo(x + Math.cos(a) * ry * 0.42, y + Math.sin(a) * ry * 0.42); c.lineTo(x + Math.sin(a) * ry * 0.18, y - Math.cos(a) * ry * 0.18); c.fill();
      }
      ball(c, 0, 0, rx, ry, o.fur, 0.3, 0.3);
      c.strokeStyle = lt(o.fur, 0.35, 0.6); c.lineWidth = 0.012;
      for (let i = 0; i < 12; i++) { const a = -Math.PI + 0.2 + (i / 11) * (Math.PI - 0.4); c.beginPath(); c.moveTo(Math.cos(a) * rx * 0.4, Math.sin(a) * ry * 0.4); c.lineTo(Math.cos(a) * rx * 0.92, Math.sin(a) * ry * 0.92); c.stroke(); }
      ball(c, rx * 0.2, ry * 0.45, rx * 0.65, ry * 0.42, o.belly, 0.3, 0.1);
      return;
    }
    if (o.mark === 'shell') {
      ball(c, rx * 0.1, ry * 0.55, rx * 0.95, ry * 0.32, '#e3cf8a', 0.3, 0.2);
      ball(c, 0, 0, rx, ry, o.fur, 0.4, 0.35);
      c.strokeStyle = dk(o.fur, 0.35, 0.8); c.lineWidth = 0.018; c.fillStyle = lt(o.fur, 0.18);
      const hex = (x: number, y: number, s: number) => { c.beginPath(); for (let i = 0; i < 6; i++) { const a = (i / 6) * TAU; c.lineTo(x + Math.cos(a) * s, y + Math.sin(a) * s * 0.75); } c.closePath(); c.fill(); c.stroke(); };
      hex(0, -ry * 0.35, rx * 0.26); hex(-rx * 0.5, -ry * 0.05, rx * 0.22); hex(rx * 0.5, -ry * 0.05, rx * 0.22);
      c.strokeStyle = dk(o.fur, 0.4); c.lineWidth = 0.02; c.beginPath(); c.ellipse(0, ry * 0.25, rx * 0.98, ry * 0.4, 0, 0.05, Math.PI - 0.05); c.stroke();
      return;
    }
    ball(c, 0, 0, rx, ry, o.fur, 0.4, 0.28);
    ball(c, rx * 0.25, ry * 0.35, rx * 0.6, ry * 0.55, o.belly, 0.3, 0.06);
    if (o.mark === 'tabby') {
      c.strokeStyle = dk(o.fur, 0.25, 0.65); c.lineWidth = ry * 0.16; c.lineCap = 'round';
      for (const x of [-0.5, -0.15, 0.2]) { c.beginPath(); c.moveTo(rx * x, -ry * 0.95); c.quadraticCurveTo(rx * (x + 0.08), -ry * 0.4, rx * (x - 0.02), -ry * 0.1); c.stroke(); }
    }
    if (o.mark === 'spots') {
      c.fillStyle = 'rgba(255,250,240,.9)';
      for (const [x, y, s] of [[-0.45, -0.45, 0.13], [-0.1, -0.6, 0.11], [0.25, -0.5, 0.12], [-0.6, -0.1, 0.1], [0.05, -0.25, 0.09]]) { c.beginPath(); c.ellipse(rx * x, ry * y, ry * s * 1.2, ry * s, 0, 0, TAU); c.fill(); }
    }
  };
}

function quadTail(o: QuadOpt): Part | undefined {
  const f = o.fur;
  switch (o.tail) {
    case 'cat': return { box: [-0.36, -0.5, 0.06, 0.08], draw: c => {
      c.strokeStyle = f; c.lineWidth = 0.08; c.lineCap = 'round'; c.beginPath(); c.moveTo(0, 0); c.bezierCurveTo(-0.22, 0.02, -0.3, -0.2, -0.22, -0.42); c.stroke();
      c.strokeStyle = dk(f, 0.25, 0.7); c.lineWidth = 0.08; c.setLineDash([0.04, 0.06]); c.beginPath(); c.moveTo(-0.12, 0.0); c.bezierCurveTo(-0.24, -0.02, -0.29, -0.2, -0.22, -0.42); c.stroke(); c.setLineDash([]);
    } };
    case 'dog': return { box: [-0.25, -0.3, 0.06, 0.06], draw: c => { c.save(); c.rotate(-0.9); ball(c, -0.1, 0, 0.13, 0.06, f, 0.4, 0.25); c.restore(); } };
    case 'curl': return { box: [-0.2, -0.16, 0.04, 0.06], draw: c => { c.strokeStyle = dk(f, 0.1); c.lineWidth = 0.03; c.lineCap = 'round'; c.beginPath(); c.moveTo(0, 0); c.arc(-0.08, -0.04, 0.06, 0.3, 0.3 + TAU * 0.85); c.stroke(); } };
    case 'puff': return { box: [-0.14, -0.12, 0.06, 0.1], draw: c => ball(c, -0.04, -0.01, 0.08, 0.08, o.k === 'sheep' ? '#fbf8f1' : '#ffffff', 0.5, 0.15) };
    case 'bushy': return { box: [-0.5, -0.9, 0.12, 0.12], draw: c => {
      // 松鼠的大尾巴：粗的 S 形，外圈毛茸茸、中間一道亮色
      const path = () => { c.beginPath(); c.moveTo(-0.02, -0.02); c.bezierCurveTo(-0.34, 0.02, -0.38, -0.42, -0.2, -0.6); c.quadraticCurveTo(-0.08, -0.72, 0.03, -0.62); };
      c.lineCap = 'round'; c.lineJoin = 'round';
      c.strokeStyle = dk(f, 0.18); c.lineWidth = 0.27; path(); c.stroke();
      c.strokeStyle = f; c.lineWidth = 0.23; path(); c.stroke();
      c.strokeStyle = lt(f, 0.3); c.lineWidth = 0.09; path(); c.stroke();
      c.strokeStyle = lt(f, 0.55, 0.7); c.lineWidth = 0.02;
      for (let i = 0; i < 9; i++) { const t = i / 8, x = -0.1 - 0.22 * Math.sin(t * 2.6), y = -0.05 - t * 0.55; c.beginPath(); c.moveTo(x - 0.08, y + 0.03); c.lineTo(x - 0.13, y - 0.02); c.stroke(); }
    } };
    case 'deer': return { box: [-0.12, -0.12, 0.04, 0.06], draw: c => { ball(c, -0.04, -0.03, 0.06, 0.07, f, 0.4, 0.2); ball(c, -0.04, -0.01, 0.04, 0.04, '#fffaf0', 0.4, 0.1); } };
    case 'nub': return { box: [-0.1, -0.06, 0.03, 0.06], draw: c => ball(c, -0.03, 0, 0.05, 0.035, o.legCol ?? f, 0.4, 0.2) };
    default: return undefined;
  }
}

function quad(o: QuadOpt): RigSpec {
  const hipY = -o.leg, by = hipY - o.bry * 0.35, bx = 0;
  const neck: [number, number] = [o.brx * 0.6, by - o.bry * 0.45];
  const head = quadHead(o, false), headB = quadHead(o, true), hr = o.hr;
  const hb: Box = [-hr * 1.0, -hr * 2.4, hr * 1.9, hr * 0.4];
  const tail = quadTail(o);
  return {
    k: o.k, gait: o.gait, bird: false,
    body: [bx, by], neck, tail: o.tail === 'none' ? null : [-o.brx * 0.9, by - o.bry * 0.2],
    hips: [o.brx * 0.55, -o.brx * 0.55], hipY,
    top: neck[1] - hr * 1.7 - (o.ear === 'long' ? hr * 1.1 : o.ear === 'point' || o.ear === 'deer' ? hr * 0.45 : 0), half: o.brx + hr,
    parts: {
      body: { box: [-o.brx * 1.5, -o.bry * 1.6, o.brx * 1.5, o.bry * 1.5], draw: quadBody(o) },
      head: { box: hb, draw: head }, headB: { box: hb, draw: headB },
      leg: { box: [-o.lw, -0.02, o.lw * 1.2, o.leg + 0.04], draw: c => capsule(c, o.leg + o.lw * 0.2, o.lw, o.legCol ?? o.fur, o.paw === undefined ? lt(o.legCol ?? o.fur, 0.3) : o.paw) },
      tail,
    },
  };
}

// ---------- 鳥 ----------
interface BirdOpt { k: string; body: string; belly: string; beak: string; legCol: string; hr: number; brx: number; bry: number; leg: number; neck?: number; crest?: boolean; train?: boolean; fluffy?: boolean }
function birdHead(o: BirdOpt, blink: boolean) {
  const r = o.hr, nk = o.neck ?? 0, hx = r * 0.3 + nk * 0.25, hy = -r * 0.7 - nk;
  return (c: Ctx) => {
    if (nk) {   // 天鵝的長脖子（S 形）
      c.strokeStyle = o.body; c.lineCap = 'round'; c.lineWidth = r * 0.62;
      c.beginPath(); c.moveTo(0, r * 0.2); c.bezierCurveTo(-nk * 0.35, -nk * 0.35, nk * 0.5, -nk * 0.55, hx - r * 0.1, hy + r * 0.4); c.stroke();
      c.strokeStyle = lt(o.body, 0.5, 0.6); c.lineWidth = r * 0.18;
      c.beginPath(); c.moveTo(-r * 0.12, r * 0.1); c.bezierCurveTo(-nk * 0.38, -nk * 0.35, nk * 0.42, -nk * 0.55, hx - r * 0.25, hy + r * 0.35); c.stroke();
    }
    if (o.crest) {
      c.strokeStyle = dk(o.body, 0.1); c.lineWidth = r * 0.06;
      for (let i = -2; i <= 2; i++) { const a = -Math.PI / 2 + i * 0.22, ex = hx + Math.cos(a) * r * 1.5, ey = hy + Math.sin(a) * r * 1.5; c.beginPath(); c.moveTo(hx, hy - r * 0.6); c.lineTo(ex, ey); c.stroke(); ball(c, ex, ey, r * 0.1, r * 0.1, '#47c0a8', 0.5, 0.2); }
    }
    if (o.fluffy) for (let i = 0; i < 3; i++) { c.strokeStyle = o.body; c.lineWidth = r * 0.08; c.beginPath(); c.moveTo(hx - r * 0.1 + i * r * 0.12, hy - r * 0.85); c.quadraticCurveTo(hx + i * r * 0.15, hy - r * 1.25, hx + r * 0.15 + i * r * 0.12, hy - r * 1.1); c.stroke(); }
    ball(c, hx, hy, r, r * 0.95, o.body, 0.45, 0.22);
    // 嘴
    c.fillStyle = o.beak; c.beginPath();
    if (o.k === 'duck') { c.ellipse(hx + r * 0.95, hy + r * 0.18, r * 0.42, r * 0.17, 0.05, 0, TAU); }
    else { c.moveTo(hx + r * 0.75, hy - r * 0.05); c.lineTo(hx + r * (o.k === 'swan' ? 1.45 : 1.25), hy + r * 0.12); c.lineTo(hx + r * 0.75, hy + r * 0.32); c.closePath(); }
    c.fill();
    c.strokeStyle = dk(o.beak, 0.35, 0.7); c.lineWidth = r * 0.05; c.beginPath(); c.moveTo(hx + r * 0.78, hy + r * 0.15); c.lineTo(hx + r * (o.k === 'duck' ? 1.3 : 1.15), hy + r * 0.16); c.stroke();
    if (o.k === 'swan') { c.fillStyle = '#2b211d'; c.beginPath(); c.ellipse(hx + r * 0.72, hy + r * 0.05, r * 0.12, r * 0.18, 0, 0, TAU); c.fill(); }
    eye(c, hx + r * 0.38, hy - r * 0.18, r * 0.17, blink);
    eye(c, hx - r * 0.12, hy - r * 0.2, r * 0.14, blink);
    cheek(c, hx + r * 0.45, hy + r * 0.32, r * 0.2);
    cheek(c, hx - r * 0.3, hy + r * 0.25, r * 0.15);
  };
}
function bird(o: BirdOpt): RigSpec {
  const hipY = -o.leg, by = hipY - o.bry * 0.6, nk = o.neck ?? 0, hr = o.hr;
  const neck: [number, number] = [o.brx * 0.55, by - o.bry * 0.55];
  const hb: Box = [-hr * 1.2 - nk * 0.4, -hr * 2.8 - nk * 1.1, hr * 1.9 + nk * 0.4, hr * 0.6];
  const tail: Part | undefined = o.train ? { box: [-0.75, -0.75, 0.1, 0.15], draw: c => {
    // 孔雀的尾羽（收起來的長尾巴）
    for (let i = 0; i < 9; i++) {
      const a = -0.25 - i * 0.11, L = 0.55 + (i % 3) * 0.05, ex = Math.cos(Math.PI + a) * L, ey = Math.sin(Math.PI + a) * L;
      c.strokeStyle = '#3e8c4c'; c.lineWidth = 0.05; c.lineCap = 'round'; c.beginPath(); c.moveTo(0, 0); c.quadraticCurveTo(ex * 0.5, ey * 0.3 + 0.04, ex, ey); c.stroke();
      ball(c, ex, ey, 0.07, 0.055, '#4fb06a', 0.4, 0.2); ball(c, ex, ey, 0.04, 0.035, '#e4b33a', 0.4, 0.2); ball(c, ex, ey, 0.022, 0.02, '#1e4d9e', 0.5, 0.2);
    }
  } } : o.k === 'duck' || o.k === 'swan' ? { box: [-0.18, -0.18, 0.04, 0.06], draw: c => { c.fillStyle = o.body; c.beginPath(); c.moveTo(0.02, 0.03); c.quadraticCurveTo(-0.08, 0, -0.14, -0.14); c.quadraticCurveTo(-0.02, -0.07, 0.02, -0.06); c.fill(); } } : undefined;
  return {
    k: o.k, gait: 'waddle', bird: true,
    body: [0, by], neck, tail: tail ? [-o.brx * 0.85, by - o.bry * 0.25] : null,
    hips: [o.brx * 0.15], hipY,
    top: neck[1] - nk - hr * 1.8 - (o.crest ? hr * 0.6 : 0), half: o.brx + hr * 0.6,
    parts: {
      body: { box: [-o.brx * 1.4, -o.bry * 1.4, o.brx * 1.4, o.bry * 1.4], draw: c => {
        ball(c, 0, 0, o.brx, o.bry, o.body, 0.42, 0.25);
        ball(c, o.brx * 0.3, o.bry * 0.3, o.brx * 0.55, o.bry * 0.55, o.belly, 0.3, 0.06);
        // 翅膀
        c.save(); c.translate(-o.brx * 0.1, -o.bry * 0.05); c.rotate(-0.15);
        ball(c, 0, 0, o.brx * 0.62, o.bry * 0.5, dk(o.body, 0.08), 0.35, 0.25);
        c.strokeStyle = dk(o.body, 0.25, 0.6); c.lineWidth = o.bry * 0.06;
        for (const d of [-0.2, 0.05, 0.3]) { c.beginPath(); c.moveTo(-o.brx * 0.45, o.bry * d); c.quadraticCurveTo(-o.brx * 0.1, o.bry * (d + 0.15), o.brx * 0.3, o.bry * (d + 0.05)); c.stroke(); }
        c.restore();
      } },
      head: { box: hb, draw: birdHead(o, false) }, headB: { box: hb, draw: birdHead(o, true) },
      leg: { box: [-0.08, -0.02, 0.12, o.leg + 0.04], draw: c => {
        c.strokeStyle = o.legCol; c.lineWidth = 0.035; c.lineCap = 'round'; c.beginPath(); c.moveTo(0, 0); c.lineTo(0, o.leg); c.stroke();
        c.fillStyle = o.legCol; c.beginPath(); c.ellipse(0.03, o.leg, 0.065, 0.025, 0, 0, TAU); c.fill();
      } },
      tail,
    },
  };
}

/** 所有動物的部位設定（熊貓除外：熊貓沿用原版逐格動畫） */
export const RIGS: RigSpec[] = [
  bird({ k: 'chick', body: '#ffd84a', belly: '#fff0a6', beak: '#ff9a3c', legCol: '#f08a2a', hr: 0.27, brx: 0.3, bry: 0.25, leg: 0.12, fluffy: true }),
  quad({ k: 'rabbit', gait: 'hop', fur: '#f5f0ea', belly: '#ffffff', inner: '#ffb7c5', ear: 'long', snout: 'bunny', tail: 'puff', hr: 0.24, brx: 0.27, bry: 0.2, leg: 0.12, lw: 0.11, muzzle: '#ffffff', paw: '#fff' }),
  bird({ k: 'duck', body: '#fbfaf4', belly: '#ffffff', beak: '#ffa53a', legCol: '#ff9a2e', hr: 0.24, brx: 0.36, bry: 0.24, leg: 0.12 }),
  quad({ k: 'turtle', gait: 'crawl', fur: '#5f9e48', belly: '#e3cf8a', inner: '#a5d06d', ear: 'none', snout: 'sheep', tail: 'nub', mark: 'shell', face: '#a8d46e', hr: 0.2, brx: 0.4, bry: 0.27, leg: 0.1, lw: 0.11, legCol: '#a5d06d', paw: null }),
  quad({ k: 'hedgehog', gait: 'crawl', fur: '#7a5a3e', belly: '#f2dcb8', inner: '#e6b5a5', ear: 'round', snout: 'hedge', tail: 'none', mark: 'spikes', face: '#f0d9b5', dark: '#d9b993', hr: 0.21, brx: 0.36, bry: 0.27, leg: 0.08, lw: 0.08, legCol: '#d9b993', paw: null }),
  quad({ k: 'cat', gait: 'walk', fur: '#f2a65a', belly: '#fff3e3', inner: '#ffb7b0', ear: 'point', snout: 'cat', tail: 'cat', mark: 'tabby', hr: 0.25, brx: 0.3, bry: 0.17, leg: 0.2, lw: 0.09, muzzle: '#fff6ea', paw: '#fff6ea' }),
  quad({ k: 'dog', gait: 'walk', fur: '#e0a868', belly: '#fff6e6', inner: '#c98b52', ear: 'flop', dark: '#a8703f', snout: 'dog', tail: 'dog', hr: 0.26, brx: 0.31, bry: 0.18, leg: 0.2, lw: 0.1, muzzle: '#fff6ea', paw: '#fff6ea' }),
  quad({ k: 'pig', gait: 'walk', fur: '#f7b9c4', belly: '#ffd4dc', inner: '#f28fa3', ear: 'pig', snout: 'pig', tail: 'curl', hr: 0.26, brx: 0.36, bry: 0.22, leg: 0.15, lw: 0.1, paw: '#e38a9a' }),
  quad({ k: 'sheep', gait: 'walk', fur: '#fbf8f1', belly: '#fbf8f1', inner: '#e8b7a8', ear: 'round', dark: '#5a4a42', snout: 'sheep', tail: 'puff', mark: 'wool', face: '#6b5a50', hr: 0.22, brx: 0.36, bry: 0.25, leg: 0.17, lw: 0.08, legCol: '#5a4a42', paw: '#3e322c' }),
  quad({ k: 'squirrel', gait: 'hop', fur: '#c8743a', belly: '#f6dcb6', inner: '#f2b48f', ear: 'tuft', snout: 'cat', tail: 'bushy', hr: 0.24, brx: 0.24, bry: 0.18, leg: 0.13, lw: 0.09, muzzle: '#f8e2c2', paw: '#f6dcb6' }),
  quad({ k: 'sloth', gait: 'crawl', fur: '#a48d74', belly: '#c9b59c', inner: '#8a735c', ear: 'none', snout: 'sloth', tail: 'none', mark: 'mask', muzzle: '#efe2cf', hr: 0.25, brx: 0.36, bry: 0.2, leg: 0.18, lw: 0.11, paw: '#5b4434' }),
  bird({ k: 'swan', body: '#fdfcf7', belly: '#ffffff', beak: '#ff8a3c', legCol: '#3e3a38', hr: 0.17, brx: 0.4, bry: 0.24, leg: 0.1, neck: 0.32 }),
  bird({ k: 'peacock', body: '#2f6fd1', belly: '#4a8be0', beak: '#d9c7a4', legCol: '#8d8a86', hr: 0.2, brx: 0.3, bry: 0.22, leg: 0.2, neck: 0.12, crest: true, train: true }),
  quad({ k: 'deer', gait: 'walk', fur: '#c98d55', belly: '#f4e2c8', inner: '#f2c1a8', ear: 'deer', snout: 'deer', tail: 'deer', mark: 'spots', hr: 0.24, brx: 0.3, bry: 0.17, leg: 0.32, lw: 0.075, muzzle: '#f4e2c8', paw: '#4b3427' }),
];
export const RIG: Record<string, RigSpec> = Object.fromEntries(RIGS.map(r => [r.k, r]));
