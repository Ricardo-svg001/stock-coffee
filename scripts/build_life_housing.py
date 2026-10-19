"""產生生活品質計算器的房價與租金資料（static/life_housing.json）。

資料來源：內政部不動產交易實價登錄開放資料（每季 lvr_landcsv.zip）。
- 買價：只取「預售屋」與「成交時屋齡 5 年內的新成屋」，住宅大樓、華廈、公寓，住家用。
  單價扣除車位價格與車位面積，單位萬元／坪。
- 租金：住家用整戶或分層出租的住宅大樓、華廈、公寓，單位元／坪／月。
- 依縣市、行政區取中位數；同時分「有電梯（大樓、華廈）」與「公寓」。

用法：python scripts/build_life_housing.py [季別 ...]，預設抓最近 4 季能下載到的資料。
"""
import csv
import io
import json
import statistics
import sys
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static" / "life_housing.json"
URL = "https://plvr.land.moi.gov.tw/DownloadSeason?season={}&type=zip&fileName=lvr_landcsv.zip"
PING = 3.30579

COUNTY = {
    "a": "臺北市", "b": "臺中市", "c": "基隆市", "d": "臺南市", "e": "高雄市", "f": "新北市",
    "g": "宜蘭縣", "h": "桃園市", "i": "嘉義市", "j": "新竹縣", "k": "苗栗縣", "m": "南投縣",
    "n": "彰化縣", "o": "新竹市", "p": "雲林縣", "q": "嘉義縣", "t": "屏東縣", "u": "花蓮縣",
    "v": "臺東縣", "w": "金門縣", "x": "澎湖縣", "z": "連江縣",
}
BAD_NOTE = ("親友", "員工", "特殊關係", "瑕疵", "凶", "債權", "債務", "急買", "急賣", "拍賣",
            "地上權", "政府", "共有", "合建", "畸零", "增建", "未登記", "受贈")


def btype(s):
    if not s:
        return None
    if s.startswith("住宅大樓") or s.startswith("華廈"):
        return "tower"
    if s.startswith("公寓"):
        return "walk"
    return None


def num(s):
    try:
        return float(str(s).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def roc_year(s):
    s = str(s or "").strip()
    if len(s) < 5 or not s[:-4].isdigit():
        return None
    return int(s[:-4]) + 1911


def seasons_default():
    y, m = date.today().year - 1911, date.today().month
    q = (m - 1) // 3 + 1
    out = []
    for _ in range(6):
        out.append(f"{y}S{q}")
        q -= 1
        if q == 0:
            y, q = y - 1, 4
    return out


def read_rows(zf, name):
    raw = zf.read(name)
    for enc in ("utf-8-sig", "big5", "cp950"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 3:
        return []
    head = rows[0]
    return [dict(zip(head, r)) for r in rows[2:]]  # 第 2 列為英文欄名


def col(row, *keys):
    for k in keys:
        for h, v in row.items():
            if h and k in h:
                return v
    return ""


def sale_unit(row):
    """扣除車位後的萬元／坪；不合理或無法拆車位時回傳 None。"""
    if "住" not in col(row, "主要用途"):
        return None
    if "建物" not in col(row, "交易標的"):
        return None
    note = col(row, "備註")
    if any(k in note for k in BAD_NOTE):
        return None
    area = num(col(row, "建物移轉總面積"))
    price = num(col(row, "總價元"))
    p_area = num(col(row, "車位移轉總面積"))
    p_price = num(col(row, "車位總價"))
    if p_area > 0 and p_price <= 0:
        return None
    area -= p_area
    price -= p_price
    if area < 10 or price <= 0:
        return None
    unit = price / (area / PING) / 10000
    return unit if 3 <= unit <= 500 else None


def main(argv):
    seasons = argv or seasons_default()
    buy, rent, used = {}, {}, []
    for season in seasons:
        try:
            with urllib.request.urlopen(URL.format(season), timeout=180) as r:
                data = r.read()
            zf = zipfile.ZipFile(io.BytesIO(data))
        except Exception as e:  # 尚未公布的季別會失敗
            print(f"skip {season}: {e}", file=sys.stderr)
            continue
        names = set(zf.namelist())
        if not any(n.endswith("_lvr_land_a.csv") for n in names):
            print(f"skip {season}: no csv", file=sys.stderr)
            continue
        used.append(season)
        for letter, county in COUNTY.items():
            # 新成屋（屋齡 5 年內）
            for row in read_rows(zf, f"{letter}_lvr_land_a.csv") if f"{letter}_lvr_land_a.csv" in names else []:
                t = btype(col(row, "建物型態"))
                ty, by = roc_year(col(row, "交易年月日")), roc_year(col(row, "建築完成年月", "建物完成年月"))
                if not t or not ty or not by or not (0 <= ty - by <= 5):
                    continue
                u = sale_unit(row)
                if u:
                    buy.setdefault((county, col(row, "鄉鎮市區"), t), []).append(u)
            # 預售屋
            for row in read_rows(zf, f"{letter}_lvr_land_b.csv") if f"{letter}_lvr_land_b.csv" in names else []:
                t = btype(col(row, "建物型態"))
                if not t or col(row, "解約情形").strip():
                    continue
                u = sale_unit(row)
                if u:
                    buy.setdefault((county, col(row, "鄉鎮市區"), t), []).append(u)
            # 租賃
            for row in read_rows(zf, f"{letter}_lvr_land_c.csv") if f"{letter}_lvr_land_c.csv" in names else []:
                t = btype(col(row, "建物型態"))
                kind = col(row, "出租型態")
                if not t or "住" not in col(row, "主要用途") or ("整" not in kind and "分層" not in kind):
                    continue
                if any(k in col(row, "備註") for k in BAD_NOTE):
                    continue
                area = num(col(row, "建物總面積")) - num(col(row, "車位面積"))
                total = num(col(row, "總額元")) - num(col(row, "車位總額"))
                if area < 10 or total <= 0:
                    continue
                u = total / (area / PING)
                if 100 <= u <= 10000:
                    rent.setdefault((county, col(row, "鄉鎮市區"), t), []).append(u)

    def stat(v, nd=1):
        return [round(statistics.median(v), nd), len(v)] if v else None

    out = {"seasons": used, "built": date.today().isoformat(), "counties": {}}
    for county in COUNTY.values():
        dists = sorted({d for (c, d, _) in list(buy) + list(rent) if c == county and d})
        if not dists:
            continue
        cb = lambda t: [u for (c, _, tt), v in buy.items() if c == county and (t is None or tt == t) for u in v]
        cr = lambda t: [u for (c, _, tt), v in rent.items() if c == county and tt == t for u in v]
        entry = {"buy": stat(cb(None)), "buyT": stat(cb("tower")), "buyW": stat(cb("walk")),
                 "rentT": stat(cr("tower"), 0), "rentW": stat(cr("walk"), 0), "d": {}}
        for d in dists:
            b = buy.get((county, d, "tower"), []) + buy.get((county, d, "walk"), [])
            entry["d"][d] = {
                "buy": stat(b), "buyT": stat(buy.get((county, d, "tower"), [])),
                "buyW": stat(buy.get((county, d, "walk"), [])),
                "rentT": stat(rent.get((county, d, "tower"), []), 0),
                "rentW": stat(rent.get((county, d, "walk"), []), 0),
            }
        out["counties"][county] = entry
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"seasons={used} counties={len(out['counties'])} -> {OUT}")
    if not used:
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
