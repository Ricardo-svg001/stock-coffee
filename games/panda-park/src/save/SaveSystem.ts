import { z } from 'zod';

/**
 * 本地存檔（localStorage `pandaPark2.v1`），格式用 Zod 驗證，壞掉的存檔不會讓遊戲當掉。
 * 和原版的 `pandaPark.v1` 完全分開，不會互相覆蓋。
 * 存檔讀進來之前（loaded = false）任何情況都不寫入，避免載入中離開把進度蓋成預設值。
 */
export const SAVE_KEY = 'pandaPark2.v1';

const SaveSchema = z.object({
  v: z.literal(1),
  camera: z.object({ x: z.number().finite(), y: z.number().finite(), zoom: z.number().min(0.1).max(5) }),
  panda: z.object({ x: z.number().finite(), y: z.number().finite() }),
  playTime: z.number().min(0),
  t: z.number(),
});
export type SaveData = z.infer<typeof SaveSchema>;

export class SaveSystem {
  loaded = false;
  lastError = '';

  load(): SaveData | null {
    let raw: string | null = null;
    try { raw = localStorage.getItem(SAVE_KEY); } catch (e) { this.lastError = 'storage blocked'; }
    if (!raw) return null;
    try {
      const r = SaveSchema.safeParse(JSON.parse(raw));
      if (r.success) return r.data;
      this.lastError = 'invalid save';
    } catch { this.lastError = 'corrupt save'; }
    return null;
  }

  markLoaded() { this.loaded = true; }

  save(data: Omit<SaveData, 'v' | 't'>): boolean {
    if (!this.loaded) return false;
    const full: SaveData = { v: 1, ...data, t: Date.now() };
    if (!SaveSchema.safeParse(full).success) { this.lastError = 'refused invalid save'; return false; }
    try { localStorage.setItem(SAVE_KEY, JSON.stringify(full)); return true; }
    catch { this.lastError = 'storage full or blocked'; return false; }
  }
}
