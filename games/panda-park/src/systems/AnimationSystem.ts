import type { Texture } from 'pixi.js';
import type { AssetManager } from '../assets/AssetManager';
import { SIT_FRAMES, WALK_FRAMES } from '../assets/catalog';
import type { PandaState } from '../world/WorldState';

/** 熊貓動畫：依狀態與動作時間挑出這一幀的貼圖（貼圖全部事先畫好，不會即時產生） */
export class AnimationSystem {
  private walk: Texture[] = [];
  private sit: Texture[] = [];
  private sitBlink: Texture;

  constructor(am: AssetManager) {
    for (let i = 0; i < WALK_FRAMES; i++) this.walk.push(am.get(`walk${i}`));
    for (let i = 0; i < SIT_FRAMES; i++) this.sit.push(am.get(`sit${i}`));
    this.sitBlink = am.get('sitBlink');
  }

  frameFor(p: PandaState): Texture {
    if (p.mode === 'walk') return this.walk[Math.floor(p.animT * WALK_FRAMES) % WALK_FRAMES];
    if (p.blink) return this.sitBlink;
    return this.sit[Math.floor(p.animT * SIT_FRAMES) % SIT_FRAMES];
  }
}
