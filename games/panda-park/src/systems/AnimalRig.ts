import { Container, Sprite } from 'pixi.js';
import { AnimalSheet, SHEET_SCALE } from '../assets/AnimalSheet';
import { ANIMAL } from '../game/items';
import type { Animal } from '../world/WorldState';

const TAU = Math.PI * 2;

/**
 * 角色動物（小狐狸、小兔兔、小貓咪、小熊熊、小鹿、小松鼠）的部位動畫：
 * 使用者提供的角色圖拆成 尾巴、身體、左右腳、頭（含閉眼的頭），組在一個 Container 裡，
 * 每幀只改各部位的位置、角度與縮放：走路左右腳輪流踏步、頭跟著點、身體左右晃；兔兔與松鼠用跳的；
 * 吃飯時低頭；坐著時呼吸、眨眼、輕輕歪頭；聊天時抬頭；玩耍時蹦蹦跳；尾巴一直搖。不建立新物件。
 */
export class AnimalRig {
  readonly root = new Container();
  /** 身高、半寬、頭頂（世界像素） */
  readonly H: number; readonly half: number; readonly top: number;
  lift = 0;
  private head: Sprite; private body: Sprite; private footL: Sprite; private footR: Sprite; private tail: Sprite | null = null;
  private headTex; private blinkTex;
  private base = new Map<Sprite, [number, number]>();

  constructor(sheet: AnimalSheet, private kind: string) {
    const m = sheet.meta(kind), inv = 1 / SHEET_SCALE;
    this.H = m.H; this.half = m.half; this.top = m.top;
    const part = (name: string) => {
      const s = new Sprite(sheet.get(`${kind}_${name}`)), f = sheet.frame(`${kind}_${name}`)!;
      s.scale.set(inv); s.position.set(f.ox, f.oy); this.base.set(s, [f.ox, f.oy]);
      return s;
    };
    if (sheet.has(`${kind}_tail`)) this.tail = part('tail');
    this.body = part('body'); this.footL = part('footL'); this.footR = part('footR'); this.head = part('head');
    this.headTex = this.head.texture; this.blinkTex = sheet.get(`${kind}_headB`);
    this.root.addChild(...(this.tail ? [this.tail] : []), this.body, this.footL, this.footR, this.head);
  }

  private at(s: Sprite, dx: number, dy: number) { const b = this.base.get(s)!; s.position.set(b[0] + dx, b[1] + dy); }

  /** 依動物狀態擺姿勢；回傳整隻離地的高度（世界像素） */
  pose(a: Animal, time: number): number {
    const k = ANIMAL[this.kind], p = a.animT * TAU, inv = 1 / SHEET_SCALE, id = a.id;
    const moving = a.mode === 'walk' || a.mode === 'goEat' || a.mode === 'goPlay';
    let lift = 0, bob = 0, sway = 0, headRot = 0, headDy = 0, squash = 1;
    let lfL = 0, lfR = 0, tailRot = Math.sin(time * 3.2 + id) * 0.12, closed = false;
    if (moving && k.hop > 0) {
      // 兔兔、松鼠：雙腳一起蹦
      const h = Math.abs(Math.sin(p)); lift = h * k.hop;
      squash = 1 + 0.07 * Math.cos(p * 2); lfL = lfR = -h * 2.5; headDy = -h * 1.5; tailRot = 0.25 * h;
    } else if (moving) {
      const s = Math.sin(p);
      lfL = -Math.max(0, s) * 4; lfR = -Math.max(0, -s) * 4;     // 左右腳輪流抬起
      bob = -Math.abs(s) * 2.2; sway = s * 0.05; headRot = -s * 0.04; tailRot = 0.3 * Math.sin(p * 2);
    } else if (a.mode === 'eat') {
      const n = Math.max(0, Math.sin(p * 4));
      headDy = 2 + n * 3; headRot = 0.05 + n * 0.05; squash = 1 - n * 0.02; tailRot = 0.3 * Math.sin(time * 9);
    } else if (a.mode === 'play' && a.act) {
      // 跟玩具互動（和熊貓同一套 15 種動作；整隻的移動、坐上去、躺下由 WorldScene 處理，這裡只動頭、腳、尾巴）
      const br = Math.sin(time * 2.1 + id), ph = a.ph;
      squash = 1 + br * 0.018; headDy = -br * 0.6; tailRot = 0.22 * Math.sin(time * 4 + id);
      switch (a.act) {
        case 'kick': { const h = Math.abs(Math.sin(ph * 8)); lift = h * (k.hop || 6); lfR = -h * 5; headRot = Math.sin(time * 6) * 0.08; tailRot = 0.45 * Math.sin(time * 12); break; }
        case 'bed': closed = true; squash = 1 + Math.sin(time * 1.6 + id) * 0.03; headDy = 0; tailRot = 0.05 * Math.sin(time * 1.6); break;
        case 'bath': headRot = Math.sin(time * 6) * 0.12; squash = 1 + 0.04 * Math.sin(time * 6); tailRot = 0.5 * Math.sin(time * 10); closed = Math.sin(time * 1.3 + id) > 0.3; break;
        case 'music': { const n = Math.sin(time * 5); headRot = n * 0.14; headDy = -Math.abs(n) * 1.5; lfL = -Math.max(0, n) * 2.5; tailRot = 0.4 * n; break; }   // 搖頭晃腦、腳打拍子
        case 'screen': headRot = -0.06 + Math.sin(time * 1.3 + id) * 0.03; headDy = 0.8; break;   // 專心盯著螢幕
        case 'sniff':
          if (ph < 2.2) { headDy = 1.5 + Math.sin(time * 10) * 0.7; headRot = 0.1; closed = ph > 0.8; }
          else if (ph < 2.6) headRot = -0.25;   // 哈啾！往後仰
          break;
        case 'ouch': closed = ph < 0.9; tailRot = ph < 0.9 ? 0.7 : tailRot; headRot = ph < 0.9 ? Math.sin(time * 30) * 0.08 : 0; break;
        case 'hug': headRot = -0.05 + Math.sin(time * 2.2) * 0.07; closed = Math.sin(time * 0.9 + id) > 0.55; break;
        case 'wear': headRot = Math.sin(time * 2.5) * 0.09; tailRot = 0.35 * Math.sin(time * 6); break;
        case 'float': headRot = -0.16 + Math.sin(time * 1.7 + id) * 0.04; headDy = -1; break;   // 抬頭看氣球
        case 'admire': headRot = -0.12 + Math.sin(time * 1.2) * 0.04; tailRot = 0.3 * Math.sin(time * 5); break;
        case 'seat': case 'ride': case 'beam': tailRot = 0.35 * Math.sin(time * 5 + id); lfL = lfR = -1.5; break;
      }
    } else if (a.mode === 'play') {
      const h = Math.abs(Math.sin(p * 2)); lift = h * 8; squash = 1 + 0.06 * Math.cos(p * 4); headRot = Math.sin(time * 6) * 0.1; tailRot = 0.45 * Math.sin(time * 12);
    } else {
      const br = Math.sin(time * 2.1 + id);
      squash = 1 + br * 0.018; headDy = -br * 0.6;
      headRot = a.mode === 'talk' ? -0.1 + Math.sin(time * 7) * 0.05 : Math.sin(time * 0.6 + id * 1.7) * 0.05;
    }
    this.body.rotation = sway;
    this.body.scale.set(inv / Math.sqrt(squash), inv * squash);
    this.at(this.body, 0, bob);
    this.at(this.head, sway * 30, bob * 1.15 + headDy - (squash - 1) * this.H * 0.5);
    this.head.rotation = headRot + sway * 0.6;
    const ht = a.blink || closed ? this.blinkTex : this.headTex; if (this.head.texture !== ht) this.head.texture = ht;
    this.at(this.footL, 0, lfL); this.at(this.footR, 0, lfR);
    this.footL.rotation = lfL * 0.03; this.footR.rotation = -lfR * 0.03;
    if (this.tail) { this.tail.rotation = tailRot; this.at(this.tail, 0, bob * 0.6); }
    this.lift = lift;
    return lift;
  }

  destroy() { this.root.destroy({ children: true }); }
}
