"""Build a deployable EPS snapshot without starting the Flask background jobs.

Usage: python scripts/backfill_tw_eps.py [--universe /path/to/top_stocks.json]
Default universe: the repository's 300-stock breakout seed. Output records this
universe's date; it does not claim to be the live site's current market ranking.
"""
import argparse
import ast
from datetime import datetime, timedelta
from html import unescape
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]


def provider_namespace():
    # Compile only these pure/provider functions, avoiding app import side effects.
    names = {"_html_text", "_parse_cnyes_eps_forecast", "_fetch_tw_eps_forecast_feed"}
    tree = ast.parse((ROOT / "markets/tw/app.py").read_text())
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    ns = dict(re=re, html_unescape=unescape, datetime=datetime, ZoneInfo=ZoneInfo,
              requests=requests, HEADERS={"User-Agent": "Mozilla/5.0"},
              _tpe_now=lambda: datetime.now(ZoneInfo("Asia/Taipei")))
    exec(compile(tree, "tw_eps_provider", "exec"), ns)
    return ns


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--universe", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "markets/tw/eps_forecast_seed.json")
    args = parser.parse_args()
    path = args.universe or ROOT / "markets/tw/breakout_structure_seed.json"
    universe = json.loads(path.read_text())
    if isinstance(universe, dict):
        codes = list(universe["rows"])
        as_of = universe.get("as_of")
    else:
        codes = [str(row["code"] if isinstance(row, dict) else row[0]) for row in universe]
        as_of = None
    ns = provider_namespace()
    rows = {}
    now = ns["_tpe_now"]()
    # The source caps each date range to roughly a month. Explicit windows
    # are required; asking for a year silently returns only recent articles.
    for offset in range(0, 365, 30):
        missing = set(codes) - rows.keys()
        if not missing:
            break
        batch = ns["_fetch_tw_eps_forecast_feed"](
            missing, now - timedelta(days=offset), days=min(30, 365 - offset))
        rows.update({code: row for code, row in batch.items()
                     if any(r["fiscal_year"] >= now.year for r in row["estimates"])})
        print(f"Scanned {min(offset + 30, 365)} days: {len(rows)}/{len(codes)}", flush=True)
    result = {"version": 1, "generated_at": ns["_tpe_now"]().isoformat(),
              "universe_as_of": as_of, "total": len(codes), "covered": len(rows),
              "missing": sorted(set(codes) - rows.keys()),
              "note": "Past-year public Taiwan FactSet reports; missing means no parseable report in this scan, not zero EPS.",
              "rows": rows}
    # Write only after all pages succeed. A failed run preserves the last snapshot.
    temp = args.output.with_suffix(".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    temp.replace(args.output)
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
