#!/usr/bin/env python3
"""六科講義的檔案格式與讀寫。

每份講義一個檔案：static/study/handouts/<id>.md，開頭是 JSON frontmatter（除 body
外的所有欄位，seq 決定頁面上的排列順序），之後是 Markdown 本文。這樣 GitHub 的 diff 看得懂改了哪幾行，
講義的版本就等於這個檔案的提交歷史。

index.html 內嵌的 handout-data 由 build_study_page.py 從這些檔案重建，頁面仍然
自帶全部內容、不需連網即可閱讀。
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HANDOUT_DIR = ROOT / "static" / "study" / "handouts"
PAGE = ROOT / "static" / "study" / "index.html"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_BLOCK = re.compile(r'(<script id="handout-data" type="application/json">)(.*?)(</script>)', re.S)


def split_file(text):
    """把 frontmatter 與本文拆開；回傳 (meta dict, body str)。"""
    if not text.startswith("---\n"):
        raise ValueError("缺少 frontmatter")
    end = text.index("\n---\n", 3)
    meta = json.loads(text[4:end])
    return meta, text[end + 5:]


def join_file(meta, body):
    return "---\n" + json.dumps(meta, ensure_ascii=False, indent=2) + "\n---\n" + body


def read_one(hid):
    meta, body = split_file((HANDOUT_DIR / (hid + ".md")).read_text(encoding="utf-8"))
    meta["body"] = body
    return meta


def read_all():
    out = []
    for path in sorted(HANDOUT_DIR.glob("*.md")):
        meta, body = split_file(path.read_text(encoding="utf-8"))
        meta["body"] = body
        out.append(meta)
    out.sort(key=lambda h: (h.get("seq", 0), h["id"]))
    return out


def write_one(hid, meta, body):
    if not ID_RE.match(hid):
        raise ValueError("講義代號不合法")
    meta = {k: v for k, v in meta.items() if k != "body"}
    HANDOUT_DIR.mkdir(parents=True, exist_ok=True)
    (HANDOUT_DIR / (hid + ".md")).write_text(join_file(meta, body), encoding="utf-8")


def read_page_handouts():
    """從 index.html 讀出目前內嵌的 handout-data（拆檔時用一次）。"""
    m = _BLOCK.search(PAGE.read_text(encoding="utf-8"))
    return json.loads(m.group(2))


def write_page_handouts(data):
    """把 handout-data 寫回 index.html，其餘內容一字不動。"""
    text = PAGE.read_text(encoding="utf-8")
    m = _BLOCK.search(text)
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    PAGE.write_text(text[:m.start(2)] + raw + text[m.end(2):], encoding="utf-8")
