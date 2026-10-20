"""把當沖模擬器拆開的檔案組回單一 HTML（離線、預覽、情境測試用）。

用法：python tools/daytrade/inline.py 輸出路徑.html
所有 JS 依載入順序合併進同一個 IIFE，行為與網站版相同。
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "static"
ASSET_RE = re.compile(r'<(?:script src|link rel="stylesheet" href)="/static/(daytrade/[^"?]+)"[^>]*>(?:</script>)?')


def build():
    html = (STATIC / "daytrade.html").read_text(encoding="utf-8")
    scripts = []

    def repl(m):
        name = m.group(1)
        text = (STATIC / name).read_text(encoding="utf-8")
        if name.endswith(".css"):
            return "<style>\n" + text + "</style>"
        scripts.append(text.replace("'use strict';\n", "", 1))
        return ""

    html = ASSET_RE.sub(repl, html)
    js = "<script>\n(()=>{\n'use strict';\n" + "\n".join(scripts) + "})();\n</script>\n"
    return html.replace("</body></html>", js + "</body></html>", 1)


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(build(), encoding="utf-8")
