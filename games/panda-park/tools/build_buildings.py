"""使用者提供的建築原圖（洋紅色背景）→ 遊戲用的建築圖集。

  python3 tools/build_buildings.py <原圖資料夾>

去背後依佔地大小縮放，輸出 src/assets/buildings/sheet.webp 與 sheet.json（每張圖的位置、落地點）。
落地點＝佔地範圍在圖上的中心（原圖座標標記在 SPEC），遊戲把它對到地圖上佔地的中心。
"""
import json, sys
from pathlib import Path
import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage

ROOT = Path(__file__).resolve().parents[1]
# foot：佔地中心（原圖座標）；span：佔地在原圖上的左右寬度（像素）；tiles：佔地格數（正方形）
SPEC = {
    'cabin': dict(file='5570fece-image.png', foot=(940, 1000), span=990, tiles=2),
    'acornshop': dict(file='b965fbd5-image.png', foot=(960, 990), span=1130, tiles=3),
}
OUT_SCALE = 2.5    # 圖集是世界大小的 2.5 倍
TILE_W = 128


def key(path):
    im = np.asarray(Image.open(path).convert('RGB')).astype(np.float32)
    r, g, b = im[..., 0], im[..., 1], im[..., 2]
    m = np.minimum(r, b) - g
    a = np.clip(1 - (m - 70) / 110, 0, 1)
    lab, n = ndimage.label(a > 0.5)
    sizes = ndimage.sum(np.ones_like(a), lab, range(1, n + 1))
    big = sizes.max()
    keep = np.isin(lab, [i + 1 for i, s in enumerate(sizes) if s > big * 0.004])   # 桌椅、煙是分開的塊，也要留
    keep = ndimage.binary_fill_holes(keep)
    keep = ndimage.binary_erosion(keep, iterations=3)
    a = np.where(keep, a, 0)
    a = np.asarray(Image.fromarray((a * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2))).astype(np.float32) / 255
    bg = np.array([250, 0, 250], np.float32)
    aa = np.maximum(a, 1e-3)[..., None]
    col = np.clip((im - (1 - aa) * bg) / aa, 0, 255)
    # 洋紅色反光：白煙、淺色木頭上比較明顯，門檻放低
    lum = col.mean(axis=2)
    thr = np.where(lum > 190, 6, 40)
    spill = np.clip(np.minimum(col[..., 0], col[..., 2]) - col[..., 1] - thr, 0, None)
    col[..., 0] -= spill * 0.6; col[..., 2] -= spill * 0.9
    return np.dstack([np.clip(col, 0, 255), a * 255]).astype(np.uint8)


def main(src):
    src = Path(src); items = []
    for k, s in SPEC.items():
        rgba = key(src / s['file'])
        ys, xs = np.where(rgba[..., 3] > 8)
        x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
        crop = Image.fromarray(rgba[y0:y1, x0:x1])
        crop.resize((crop.width // 2, crop.height // 2), Image.LANCZOS).save(ROOT / 'art-src' / 'buildings' / f'{k}.webp', quality=92)
        world = s['tiles'] * TILE_W / s['span']          # 世界像素 / 原圖像素
        z = world * OUT_SCALE
        img = crop.resize((round(crop.width * z), round(crop.height * z)), Image.LANCZOS)
        items.append(dict(k=k, img=img, ax=(s['foot'][0] - x0) * z, ay=(s['foot'][1] - y0) * z))
    W = sum(i['img'].width for i in items) + 4 * len(items); H = max(i['img'].height for i in items)
    sheet = Image.new('RGBA', (W, H)); x = 0; frames = {}
    for i in items:
        sheet.paste(i['img'], (x, 0))
        frames[i['k']] = dict(x=x, y=0, w=i['img'].width, h=i['img'].height, ax=round(i['ax'], 2), ay=round(i['ay'], 2))
        x += i['img'].width + 4
    out = ROOT / 'src' / 'assets' / 'buildings'
    sheet.save(out / 'sheet.webp', quality=90, method=6)
    (out / 'sheet.json').write_text(json.dumps(dict(scale=OUT_SCALE, frames=frames), indent=1))
    print('sheet', sheet.size, (out / 'sheet.webp').stat().st_size // 1024, 'KB')


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else '/mnt/user-data/attachments/c2ec98e6-653b-5ceb-afac-a6308969ba59')
