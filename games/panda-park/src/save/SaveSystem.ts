import { z } from 'zod';

/**
 * 本地存檔（localStorage `pandaPark2.v1`），格式用 Zod 驗證，壞掉的存檔不會讓遊戲當掉。
 * 和原版的 `pandaPark.v1` 完全分開，不會互相覆蓋。
 * 存檔讀進來之前（loaded = false）任何情況都不寫入，避免載入中離開把進度蓋成預設值。
 *
 * 格式版本：
 *  v1（MVP）：只有攝影機與熊貓位置 → 讀取時自動轉成 v2（保留熊貓，金幣給起始值）
 *  v2：金幣、飼料、糧食槽、儲藏室、場上玩具、動物（之後新增的欄位都是選填：建築地景 decor（含樣式 v）、土地大小 size、地圖版本 mapV、視角旋轉 rot、天氣 weather，舊存檔照常讀取）
 */
export const SAVE_KEY = 'pandaPark2.v1';

const Camera = z.object({ x: z.number().finite(), y: z.number().finite(), zoom: z.number().min(0.1).max(5), rot: z.number().int().min(0).max(3).optional(), angle: z.number().finite().optional(), pitch: z.number().min(10).max(80).optional() });
const V1 = z.object({ v: z.literal(1), camera: Camera, panda: z.object({ x: z.number().finite(), y: z.number().finite() }), playTime: z.number().min(0), t: z.number() });
const World = z.object({
  coins: z.number().min(0).finite(), feed: z.number().min(0).finite(), trough: z.number().min(0).finite(),
  inv: z.record(z.string(), z.number().int().min(0)), playTime: z.number().min(0),
  toys: z.array(z.object({ k: z.string(), x: z.number().int(), y: z.number().int() })).max(400),
  decor: z.array(z.object({ k: z.string(), x: z.number().int(), y: z.number().int(), v: z.number().int().min(0).max(9).optional() })).max(600).optional(),
  size: z.number().int().min(12).max(20).optional(),
  mapV: z.number().int().optional(),
  animals: z.array(z.object({ kind: z.string(), name: z.string().max(20), x: z.number().finite(), y: z.number().finite(), sat: z.number().min(0).max(100), size: z.number().min(0.5).max(1.5) })).max(60),
});
const V2 = z.object({ v: z.literal(2), camera: Camera, world: World, weather: z.string().max(20).optional(), t: z.number() });
export type WorldSave = z.infer<typeof World>;
export type SaveData = z.infer<typeof V2>;

export class SaveSystem {
  loaded = false;
  lastError = '';
  /** 讀到的是舊格式並已轉換 */
  migrated = false;

  load(startCoins: number, startFeed: number): SaveData | null {
    let raw: string | null = null;
    try { raw = localStorage.getItem(SAVE_KEY); } catch { this.lastError = 'storage blocked'; }
    if (!raw) return null;
    let json: unknown;
    try { json = JSON.parse(raw); } catch { this.lastError = 'corrupt save'; return null; }
    const v2 = V2.safeParse(json);
    if (v2.success) return v2.data;
    const v1 = V1.safeParse(json);
    if (v1.success) {
      this.migrated = true;
      const p = v1.data.panda;
      return { v: 2, camera: v1.data.camera, t: v1.data.t, world: {
        coins: startCoins, feed: startFeed, trough: 60, inv: {}, playTime: v1.data.playTime, toys: [],
        animals: [{ kind: 'panda', name: '團團', x: p.x, y: p.y, sat: 80, size: 1 }] } };
    }
    this.lastError = 'invalid save';
    return null;
  }

  markLoaded() { this.loaded = true; }

  save(data: Omit<SaveData, 'v' | 't'>): boolean {
    if (!this.loaded) return false;
    const full: SaveData = { v: 2, ...data, t: Date.now() };
    if (!V2.safeParse(full).success) { this.lastError = 'refused invalid save'; return false; }
    try { localStorage.setItem(SAVE_KEY, JSON.stringify(full)); return true; }
    catch { this.lastError = 'storage full or blocked'; return false; }
  }
}
