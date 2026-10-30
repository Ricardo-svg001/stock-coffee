// 等角座標系：世界座標以 Tile 為單位（x 往右下、y 往左下），螢幕座標以世界像素為單位。

/** Tile 在世界中的寬高（世界像素，2:1 等角） */
export const TILE_W = 128;
export const TILE_H = 64;
/** 地台側面厚度（世界像素） */
export const SLAB_DEPTH = 40;
/** 原版的 1 個世界單位（地台邊長）＝ 多少世界像素；用來換算移植過來的美術尺寸 */
export const LEGACY_UNIT = 1000;

export function isoX(x: number, y: number) { return ((x - y) * TILE_W) / 2; }
export function isoY(x: number, y: number) { return ((x + y) * TILE_H) / 2; }

/** 螢幕（世界像素）→ Tile 座標 */
export function screenToTile(sx: number, sy: number) {
  const a = sx / (TILE_W / 2), b = sy / (TILE_H / 2);
  return { x: (a + b) / 2, y: (b - a) / 2 };
}

/** 深度：越大越靠前。以落地點的 x+y 排序，x 作為同深度時的穩定依據。 */
export function depthOf(x: number, y: number, offset = 0) {
  return Math.round((x + y + offset) * 1000) * 4 + Math.round(x * 3);
}
