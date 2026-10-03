"""Validate monthly outlook data. Use --require-complete before releasing 100 reports."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from stock_outlook import DATA_DIR, validate_month


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", help="YYYY-MM; defaults to validating all archives")
    parser.add_argument("--require-complete", action="store_true",
                        help="require all 50 TW and 50 US reports to be published")
    parser.add_argument("--today", type=date.fromisoformat,
                        help="override validation date for reproducible archival checks")
    args = parser.parse_args(argv)
    paths = sorted(DATA_DIR.glob("*.json"))
    if args.month:
        paths = [p for p in paths if p.stem == args.month]
    if not paths:
        print("沒有月度展望資料", file=sys.stderr)
        return 1
    errors = []
    published_months = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("month") != path.stem:
                errors.append(path.name + ": 檔名與月份不一致")
                continue
            if data.get("publication_status") == "published":
                published_months.append(path.stem)
            errors.extend(path.name + ": " + error for error in validate_month(
                data, today=args.today,
                require_complete=args.require_complete and path == paths[-1]))
        except (OSError, ValueError) as error:
            errors.append(path.name + ": " + str(error))
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    suffix = "；最新月份台美各 50 篇完整" if args.require_complete else "；允許尚未發布的草稿"
    if published_months:
        suffix += "；已發布月份均通過台美各 50 篇完整檢查：" + ", ".join(published_months)
    print("月度展望資料驗證通過" + suffix)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
