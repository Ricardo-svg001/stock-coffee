import { Container, Sprite, Texture } from 'pixi.js';
import type { AssetManager } from '../assets/AssetManager';
import { RIG, RigSpec } from '../art/animals';
import { ANIMAL } from '../game/items';
import type { Animal } from '../world/WorldState';

const TAU = Math.PI * 2;
const FAR = 0xc9c0b6;   // 遠側的腳稍微暗一點，看起來有前後

/** 動物身高（世界像素）：沿用原版 emoji 的大小 */
export const rigHeight = (kind: string) => ANIMAL[kind].h * 1050;

/**
 * 可愛風格動物的骨架：身體、頭、腳、尾巴各是一張小貼圖，組在一個 Container 裡。
 * 每幀只改各部位的位置與角度（走路四腳交替、兔子松鼠用跳的、鳥搖擺、吃飯低頭、坐著呼吸、眨眼、搖尾巴），
 * 不建立新物件。貼圖都在 Texture Atlas 裡，所以整群動物仍然可以合批繪製。
 */
export class AnimalRig {
  readonly root = new Container();
  readonly spec: RigSpec;
  /** 身高（世界像素） */
  readonly H: number;
  private body: Sprite; private head: Sprite; private tail: Sprite | null = null;
  private near: Sprite[] = []; private far: Sprite[] = [];
  private headTex: Texture; private blinkTex: Texture;
  private base: { body: [number, number]; neck: [number, number]; tail: [number, number] | null };
  lift = 0;

  constructor(am: AssetManager, kind: string) {
    const s = RIG[kind], H = rigHeight(kind), inv = 1 / am.scale;
    this.spec = s; this.H = H;
    const sp = (name: string) => { const x = new Sprite(am.get(`rig_${kind}_${name}`)); x.scale.set(inv); return x; };
    this.headTex = am.get(`rig_${kind}_head`); this.blinkTex = am.get(`rig_${kind}_headB`);
    const dx = s.bird ? 0.07 : 0.035;
    for (const hx of s.hips) { const f = sp('leg'); f.tint = FAR; f.position.set((hx + dx) * H, (s.hipY - 0.012) * H); this.far.push(f); }
    if (s.parts.tail && s.tail) { this.tail = sp('tail'); this.tail.position.set(s.tail[0] * H, s.tail[1] * H); }
    this.body = sp('body'); this.body.position.set(s.body[0] * H, s.body[1] * H);
    for (const hx of s.hips) { const n = sp('leg'); n.position.set((hx - (s.bird ? dx : 0)) * H, s.hipY * H); this.near.push(n); }
    this.head = sp('head'); this.head.position.set(s.neck[0] * H, s.neck[1] * H);
    this.root.addChild(...this.far, ...(this.tail ? [this.tail] : []), this.body, ...this.near, this.head);
    this.base = { body: [s.body[0] * H, s.body[1] * H], neck: [s.neck[0] * H, s.neck[1] * H], tail: s.tail ? [s.tail[0] * H, s.tail[1] * H] : null };
  }

  /** 依動物狀態擺姿勢；回傳整隻離地的高度（世界像素，給影子與泡泡用） */
  pose(a: Animal, time: number): number {
    const s = this.spec, H = this.H, p = a.animT * TAU, k = ANIMAL[a.kind];
    const moving = a.mode === 'walk' || a.mode === 'goEat' || a.mode === 'goPlay';
    let lift = 0, bob = 0, tilt = 0, headRot = 0, headDx = 0, tailRot = Math.sin(time * 3 + a.id) * 0.18, breathe = 1;
    const legs = [0, 0], farLegs = [0, 0];   // 前、後腳角度（正值＝腳往後）
    if (moving) {
      switch (s.gait) {
        case 'hop': {
          const h = Math.abs(Math.sin(p)); lift = h * Math.max(6, k.hop);
          legs[0] = farLegs[0] = -0.75 * h; legs[1] = farLegs[1] = 0.95 * h; tilt = -0.14 * Math.cos(p); tailRot = 0.3 * h;
          break;
        }
        case 'waddle': {
          const w = Math.sin(p); legs[0] = 0.5 * w; farLegs[0] = -0.5 * w; tilt = 0.09 * w; bob = -Math.abs(w) * 0.025 * H; tailRot = 0.25 * Math.sin(p * 2);
          break;
        }
        case 'crawl': {
          const w = Math.sin(p); legs[0] = 0.32 * w; farLegs[0] = -0.32 * w; legs[1] = -0.32 * w; farLegs[1] = 0.32 * w;
          bob = -Math.abs(w) * 0.012 * H; headDx = Math.sin(p) * 0.015 * H; break;
        }
        default: {
          const w = Math.sin(p); legs[0] = 0.55 * w; farLegs[0] = -0.55 * w; legs[1] = -0.55 * w; farLegs[1] = 0.55 * w;
          bob = -Math.abs(Math.sin(p)) * 0.03 * H; headRot = Math.sin(p * 2) * 0.05; tailRot = 0.35 * Math.sin(p * 2);
        }
      }
    } else if (a.mode === 'eat') {
      headRot = 0.42 + 0.22 * Math.max(0, Math.sin(p * 4)); tilt = 0.06; tailRot = 0.4 * Math.sin(time * 9);
    } else if (a.mode === 'play') {
      const h = Math.abs(Math.sin(p * 2)); lift = h * 7; headRot = -0.18; tailRot = 0.5 * Math.sin(time * 12);
      legs[0] = farLegs[0] = -0.4 * h; legs[1] = farLegs[1] = 0.5 * h;
    } else {
      breathe = 1 + Math.sin(time * 2.2 + a.id) * 0.025;
      headRot = a.mode === 'talk' ? -0.2 + Math.sin(time * 7) * 0.05 : Math.sin(time * 0.7 + a.id) * 0.06;
    }
    // 身體與頭
    this.body.position.set(this.base.body[0], this.base.body[1] + bob);
    this.body.rotation = tilt;
    this.body.scale.y = Math.abs(this.body.scale.x) * breathe;
    const [nx, ny] = this.base.neck, ct = Math.cos(tilt), st = Math.sin(tilt), bx = this.base.body[0], by = this.base.body[1];
    // 頭跟著身體傾斜繞身體中心轉
    this.head.position.set(bx + (nx - bx) * ct - (ny - by) * st + headDx, by + bob + (nx - bx) * st + (ny - by) * ct - (breathe - 1) * H * 0.4);
    this.head.rotation = headRot + tilt;
    const ht = a.blink ? this.blinkTex : this.headTex; if (this.head.texture !== ht) this.head.texture = ht;
    if (this.tail && this.base.tail) {
      const [tx, ty] = this.base.tail;
      this.tail.position.set(bx + (tx - bx) * ct - (ty - by) * st, by + bob + (tx - bx) * st + (ty - by) * ct);
      this.tail.rotation = tailRot + tilt;
    }
    for (let i = 0; i < this.near.length; i++) { this.near[i].rotation = legs[i]; this.far[i].rotation = farLegs[i]; }
    this.lift = lift;
    return lift;
  }

  destroy() { this.root.destroy({ children: true }); }
}
