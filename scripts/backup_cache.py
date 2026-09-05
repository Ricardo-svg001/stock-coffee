#!/usr/bin/env python3
"""把目前 data/tw 與 data/us 打成時間戳備份。"""
from __future__ import annotations

import json
import os
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("DATA_ROOT") or ROOT / "data")
OUT = ROOT / "backups"
OUT.mkdir(exist_ok=True)
stamp = time.strftime("%Y%m%d-%H%M%S")


def archive(name: str):
    src = DATA / name
    dest = OUT / f"{name}-cache-{stamp}.tar.gz"
    with tarfile.open(dest, "w:gz") as tar:
        tar.add(src, arcname=name)
    return dest, sum(1 for _ in src.rglob("*") if _.is_file()), dest.stat().st_size


man = {"created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "stamp": stamp, "archives": {}}
for market in ("tw", "us"):
    path, files, nbytes = archive(market)
    man["archives"][market] = {"path": str(path.relative_to(ROOT)), "files": files, "bytes": nbytes}
(OUT / "MANIFEST.json").write_text(json.dumps(man, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(man, ensure_ascii=False, indent=2))
