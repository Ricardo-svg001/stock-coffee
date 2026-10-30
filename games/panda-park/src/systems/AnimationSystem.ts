import type { Texture } from 'pixi.js';
import type { AssetManager } from '../assets/AssetManager';
import { EAT_FRAMES, SIT_FRAMES, WALK_FRAMES } from '../assets/catalog';
import { ANIMAL } from '../game/items';
import type { Animal } from '../world/WorldState';

const MOVING = new Set(['walk', 'goEat', 'goPlay']);

/**
 * 動物動畫：貼圖全部事先畫好，這裡只挑出這一幀要用哪一張，以及 emoji 動物的跳動與搖擺量。
 * 熊貓：走路 12 幀、坐著 8 幀、啃竹筍 8 幀、眨眼。其他動物：單張貼圖＋跳動搖擺。
 */
export class AnimationSystem {
  private walk: Texture[] = [];
  private sit: Texture[] = [];
  private eat: Texture[] = [];
  private sitBlink: Texture;
  private emoji = new Map<string, Texture>();

  constructor(am: AssetManager) {
    for (let i = 0; i < WALK_FRAMES; i++) this.walk.push(am.get(`walk${i}`));
    for (let i = 0; i < SIT_FRAMES; i++) this.sit.push(am.get(`sit${i}`));
    for (let i = 0; i < EAT_FRAMES; i++) this.eat.push(am.get(`eat${i}`));
    this.sitBlink = am.get('sitBlink');
    for (const k in ANIMAL) if (k !== 'panda') this.emoji.set(k, am.get(`animal_${k}`));
  }

  isMoving(a: Animal) { return MOVING.has(a.mode); }

  frameFor(a: Animal): Texture {
    if (a.kind !== 'panda') return this.emoji.get(a.kind)!;
    if (this.isMoving(a)) return this.walk[Math.floor(a.animT * WALK_FRAMES) % WALK_FRAMES];
    if (a.mode === 'eat') return this.eat[Math.floor(a.animT * EAT_FRAMES) % EAT_FRAMES];
    if (a.blink) return this.sitBlink;
    return this.sit[Math.floor(a.animT * SIT_FRAMES) % SIT_FRAMES];
  }

  /** emoji 動物的姿態：往上跳的高度（世界像素）、搖擺角度、壓扁比例 */
  pose(a: Animal): { lift: number; rot: number; squash: number } {
    if (a.kind === 'panda') return { lift: 0, rot: 0, squash: 1 };
    const k = ANIMAL[a.kind], p = a.animT * Math.PI * 2;
    if (this.isMoving(a)) {
      const hop = Math.abs(Math.sin(p)) * k.hop;
      return { lift: hop, rot: Math.sin(p) * (k.hop > 6 ? 0.04 : 0.09), squash: 1 - (k.hop > 6 ? 0 : Math.abs(Math.cos(p)) * 0.04) };
    }
    if (a.mode === 'eat') return { lift: 0, rot: Math.sin(p * 2) * 0.12, squash: 1 - Math.abs(Math.sin(p * 2)) * 0.05 };
    if (a.mode === 'play') return { lift: Math.abs(Math.sin(p * 2)) * 6, rot: 0, squash: 1 };
    return { lift: 0, rot: 0, squash: 1 + Math.sin(p) * 0.015 };   // 坐著：輕微呼吸
  }
}
