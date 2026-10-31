"""把使用者提供的 6 張動物原圖（洋紅色背景）做成遊戲用的部位圖集。

  python3 tools/build_animals.py <原圖資料夾>

流程：去背 → 依每隻動物的標記拆成 頭、閉眼的頭、身體、左右腳、尾巴 → 縮到世界大小的 2 倍
→ 打包成 src/assets/animals/sheet.webp 與 sheet.json（每個部位的位置、轉軸、在動物身上的位置）。
原圖去背後的縮小版存在 art-src/animals/，之後要調整拆法可以直接拿來重跑。
"""
import json, sys
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from scipy import ndimage

ROOT = Path(__file__).resolve().parents[1]
FILES = {'squirrel': '597bd9b3-image.png', 'deer': '1fa71224-image.png', 'cat': '138e7a78-image.png',
         'bear': 'e4a13d64-image.png', 'rabbit': '0401d02b-image.png', 'fox': 'cb65170b-image.png'}

# 標記（原圖 1600×1600 的座標）
#  H：世界高度（像素）；neck：頭與身體的分界；extra_head：一起跟著頭動的區塊（兔兔拿胡蘿蔔的手）
#  feet：左右腳的上緣 y、左右分界 x；tail：尾巴的多邊形與轉軸；eyes：眼睛中心與半徑（做眨眼）
SPEC = {
    'squirrel': dict(H=84, neck=848, feet=(1322, 742), eyes=[(561, 665, 74), (889, 653, 77)],
                     tail=dict(poly=[(1005, 380), (1460, 430), (1460, 1310), (1010, 1310), (1000, 900)], pivot=(1010, 1180))),
    'deer': dict(H=90, neck=862, feet=(1362, 802), eyes=[(647, 690, 86), (964, 695, 82)],
                 tail=dict(poly=[(438, 955), (562, 955), (548, 1055), (505, 1125), (438, 1125)], pivot=(552, 1090))),
    'cat': dict(H=82, neck=948, feet=(1328, 808), eyes=[(651, 731, 76), (946, 733, 75)],
                tail=dict(poly=[(1062, 965), (1210, 965), (1210, 1275), (1062, 1275)], pivot=(1068, 1235))),
    'bear': dict(H=94, neck=808, feet=(1402, 790), eyes=[(633, 543, 77), (951, 530, 76)], tail=None),
    'rabbit': dict(H=82, neck=905, feet=(1335, 725), eyes=[(651, 719, 81), (962, 718, 80)],
                   extra_head=[(520, 905), (770, 905), (770, 1012), (520, 1012)],
                   tail=dict(poly=[(492, 1088), (566, 1088), (566, 1242), (492, 1242)], pivot=(560, 1180))),
    'fox': dict(H=80, neck=846, feet=(1272, 802), eyes=[(653, 696, 67), (933, 693, 66)],
                tail=dict(poly=[(990, 1005), (1300, 1005), (1300, 1350), (990, 1350)], pivot=(1002, 1250))),
}
OUT_SCALE = 3.0   # 部位圖是世界大小的 3 倍：放大到 1.5 倍、Retina 螢幕上仍然清楚


def key(path):
    im = np.asarray(Image.open(path).convert('RGB')).astype(np.float32)
    r, g, b = im[..., 0], im[..., 1], im[..., 2]
    m = np.minimum(r, b) - g                      # 越洋紅越大
    a = np.clip(1 - (m - 70) / 110, 0, 1)
    lab, n = ndimage.label(a > 0.5)
    sizes = ndimage.sum(np.ones_like(a), lab, range(1, n + 1))
    keep = ndimage.binary_fill_holes(lab == (np.argmax(sizes) + 1))
    keep = ndimage.binary_erosion(keep, iterations=3)   # 去掉原圖去背留下的深色毛邊
    a = np.where(keep, a, 0)
    a = np.asarray(Image.fromarray((a * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2))).astype(np.float32) / 255
    bg = np.array([250, 0, 250], np.float32)
    aa = np.maximum(a, 1e-3)[..., None]
    col = np.clip((im - (1 - aa) * bg) / aa, 0, 255)
    spill = np.clip(np.minimum(col[..., 0], col[..., 2]) - col[..., 1] - 40, 0, None)
    col[..., 0] -= spill * 0.6; col[..., 2] -= spill * 0.9
    return np.dstack([np.clip(col, 0, 255), a * 255]).astype(np.uint8)


def mask_poly(shape, poly):
    m = Image.new('L', (shape[1], shape[0]), 0); ImageDraw.Draw(m).polygon(poly, fill=255)
    return np.asarray(m) > 0


def blink(rgba, eyes):
    """閉眼：用眼睛周圍的毛色蓋掉眼睛，再畫一道彎彎的眼線"""
    img = Image.fromarray(rgba.copy())
    arr = np.asarray(img).astype(np.float32)
    for (x, y, r) in eyes:
        ring = []
        for ang in np.linspace(0, 2 * np.pi, 48, endpoint=False):
            px, py = int(x + np.cos(ang) * r * 1.35), int(y + np.sin(ang) * r * 1.25)
            if arr[py, px, 3] > 200: ring.append(arr[py, px, :3])
        c = np.median(np.array(ring), axis=0) if ring else np.array([200, 160, 120])
        cover = Image.new('L', img.size, 0)
        ImageDraw.Draw(cover).ellipse((x - r * 1.12, y - r * 1.12, x + r * 1.12, y + r * 1.12), fill=255)
        cover = np.asarray(cover.filter(ImageFilter.GaussianBlur(r * 0.12))).astype(np.float32)[..., None] / 255
        arr[..., :3] = arr[..., :3] * (1 - cover) + c * cover
    img = Image.fromarray(arr.astype(np.uint8))
    d = ImageDraw.Draw(img)
    for (x, y, r) in eyes:
        d.arc((x - r * 0.85, y - r * 0.9, x + r * 0.85, y + r * 0.5), 20, 160, fill=(70, 45, 35, 255), width=max(6, int(r * 0.2)))
    return np.asarray(img)


def crop(rgba, m):
    """依遮罩取出部位，回傳 (圖, 左上角座標)"""
    part = rgba.copy(); part[..., 3] = np.where(m, part[..., 3], 0)
    ys, xs = np.where(part[..., 3] > 8)
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    return part[y0:y1, x0:x1], (x0, y0)


def main(src):
    src = Path(src)
    parts = []
    for k, f in FILES.items():
        s = SPEC[k]
        rgba = key(src / f)
        h, w = rgba.shape[:2]
        ys, xs = np.where(rgba[..., 3] > 20)
        top, bottom = ys.min(), ys.max()
        sc = s['H'] / (bottom - top)              # 世界像素 / 原圖像素
        gx, gy = s['feet'][1], bottom             # 動物的原點：兩腳中間的地面
        yy, xx = np.mgrid[0:h, 0:w]
        head = yy < s['neck']
        if s.get('extra_head'): head |= mask_poly(rgba.shape, s['extra_head'])
        tail = mask_poly(rgba.shape, s['tail']['poly']) & ~head if s.get('tail') else np.zeros_like(head)
        feetTop, split = s['feet']
        footL = (yy >= feetTop) & (xx < split) & ~tail
        footR = (yy >= feetTop) & (xx >= split) & ~tail
        body = ~head & ~tail & ~footL & ~footR
        # 頭往下多帶一點下巴，蓋住接縫
        headOv = head | ((yy >= s['neck']) & (yy < s['neck'] + 18) & ~tail & (xx > split - 260) & (xx < split + 260))
        neckPivot = (split, s['neck'])
        defs = {
            'head': (rgba, headOv, neckPivot), 'headB': (blink(rgba, s['eyes']), headOv, neckPivot),
            'body': (rgba, body | (head & (yy >= s['neck'] - 8)), (split, (s['neck'] + feetTop) // 2)),
            'footL': (rgba, footL, (split - 70, feetTop)), 'footR': (rgba, footR, (split + 70, feetTop)),
        }
        if s.get('tail'): defs['tail'] = (rgba, tail, s['tail']['pivot'])
        Image.fromarray(rgba).crop((xs.min() - 4, top - 4, xs.max() + 5, bottom + 5)).resize(
            (int((xs.max() - xs.min() + 9) * 0.5), int((bottom - top + 9) * 0.5)), Image.LANCZOS).save(ROOT / 'art-src' / 'animals' / f'{k}.webp', quality=92)
        for name, (img, m, pivot) in defs.items():
            p, (x0, y0) = crop(img, m)
            z = sc * OUT_SCALE
            pw, ph = max(1, round(p.shape[1] * z)), max(1, round(p.shape[0] * z))
            small = Image.fromarray(p).resize((pw, ph), Image.LANCZOS)
            parts.append(dict(name=f'{k}_{name}', img=small,
                              px=(pivot[0] - x0) * z, py=(pivot[1] - y0) * z,          # 轉軸在部位圖裡的位置（圖集像素）
                              ox=(pivot[0] - gx) * sc, oy=(pivot[1] - gy) * sc))      # 轉軸在動物身上的位置（世界像素）
        # 商店與狀態欄用的頭像（整隻，高 150）
        full = Image.fromarray(rgba).crop((xs.min(), top, xs.max() + 1, bottom + 1))
        full.thumbnail((150, 150), Image.LANCZOS)
        parts.append(dict(name=f'{k}_icon', img=full, px=0, py=0, ox=0, oy=0))
        parts.append(dict(name=f'{k}_meta', img=None, ox=0, oy=0, px=0, py=0,
                          H=s['H'], half=(xs.max() - xs.min()) / 2 * sc, top=(top - gy) * sc,
                          eyeY=(s['eyes'][0][1] - gy) * sc))
    # 打包（Skyline 簡化版：依高度排序的列）
    imgs = sorted([p for p in parts if p['img']], key=lambda p: -p['img'].height)
    W = 1024; x = y = rowH = 0; pad = 2
    for p in imgs:
        iw, ih = p['img'].size
        if x + iw > W: x = 0; y += rowH + pad; rowH = 0
        p['x'], p['y'] = x, y; x += iw + pad; rowH = max(rowH, ih)
    Hs = y + rowH
    sheet = Image.new('RGBA', (W, Hs))
    for p in imgs: sheet.paste(p['img'], (p['x'], p['y']))
    out = ROOT / 'src' / 'assets' / 'animals'
    sheet.save(out / 'sheet.webp', quality=90, method=6)
    meta = {}
    for p in parts:
        if p['img']:
            meta[p['name']] = dict(x=p['x'], y=p['y'], w=p['img'].width, h=p['img'].height, px=round(p['px'], 2), py=round(p['py'], 2), ox=round(p['ox'], 2), oy=round(p['oy'], 2))
        else:
            meta[p['name']] = {k2: round(v, 2) for k2, v in p.items() if k2 in ('H', 'half', 'top', 'eyeY')}
    (out / 'sheet.json').write_text(json.dumps(dict(scale=OUT_SCALE, frames=meta), ensure_ascii=False, indent=1))
    print('sheet', sheet.size, (out / 'sheet.webp').stat().st_size // 1024, 'KB')


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else '/mnt/user-data/attachments/c2ec98e6-653b-5ceb-afac-a6308969ba59')
