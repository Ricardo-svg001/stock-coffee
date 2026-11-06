import type { Texture } from 'pixi.js';
import type { AssetManager } from '../assets/AssetManager';
import { EAT_FRAMES, HUG_FRAMES, SIT_FRAMES, SLEEP_FRAMES, WALK_FRAMES } from '../assets/catalog';
import type { Animal } from '../world/WorldState';

const MOVING = new Set(['walk', 'goEat', 'goPlay']);

/**
 * 熊貓的逐格動畫（走路 12 幀、坐著 8 幀、啃竹筍 8 幀、眨眼），貼圖全部事先畫好，這裡只挑這一幀用哪一張。
 * 其他動物改由 AnimalRig 以部位組合做動作。
 */
export class AnimationSystem {
  private walk: Texture[] = [];
  private sit: Texture[] = [];
  private eat: Texture[] = [];
  private sitBlink: Texture;
  private hug: Texture[] = [];
  private sleep: Texture[] = [];

  constructor(am: AssetManager) {
    for (let i = 0; i < WALK_FRAMES; i++) this.walk.push(am.get(`walk${i}`));
    for (let i = 0; i < SIT_FRAMES; i++) this.sit.push(am.get(`sit${i}`));
    for (let i = 0; i < EAT_FRAMES; i++) this.eat.push(am.get(`eat${i}`));
    this.sitBlink = am.get('sitBlink');
    for (let i = 0; i < HUG_FRAMES; i++) this.hug.push(am.get(`hug${i}`));
    for (let i = 0; i < SLEEP_FRAMES; i++) this.sleep.push(am.get(`sleep${i}`));
  }

  isMoving(a: Animal) { return MOVING.has(a.mode); }

  frameFor(a: Animal): Texture {
    if (this.isMoving(a)) return this.walk[Math.floor(a.animT * WALK_FRAMES) % WALK_FRAMES];
    if (a.mode === 'eat') return this.eat[Math.floor(a.animT * EAT_FRAMES) % EAT_FRAMES];
    if (a.mode === 'play' && a.act === 'bed') return this.sleep[Math.floor(a.ph * 0.35 * SLEEP_FRAMES) % SLEEP_FRAMES];
    if (a.mode === 'play' && a.act === 'hug') return this.hug[Math.floor(a.ph * 0.5 * HUG_FRAMES) % HUG_FRAMES];
    if (a.blink) return this.sitBlink;
    return this.sit[Math.floor(a.animT * SIT_FRAMES) % SIT_FRAMES];
  }
}
