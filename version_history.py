"""Recent main-branch releases, with a deploy-bundled offline fallback."""
from datetime import datetime
import json
import logging
import os
from pathlib import Path
from threading import Lock
import time

import requests

REPOSITORY = "Ricardo-svg001/stock-coffee"
PULLS_URL = f"https://api.github.com/repos/{REPOSITORY}/pulls"
# 頁尾「版本更新」只顯示最近幾次；使用者不會往回看更早的紀錄。
RELEASE_LIMIT = 5
LOG = logging.getLogger(__name__)


def _timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def fetch_merged_updates():
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "StockCoffee-VersionUpdates",
               "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    merged = {}
    # updated_at >= merged_at. A page older than our last listed merge proves that
    # later pages cannot contain a newer release, even when old PRs get comments.
    for page in range(1, 6):
        response = requests.get(PULLS_URL, headers=headers, timeout=(3, 5), params={
            "state": "closed", "base": "main", "sort": "updated", "direction": "desc",
            "per_page": 100, "page": page,
        })
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            raise ValueError("Invalid GitHub pull request response")
        for row in rows:
            if row.get("merged_at") and row.get("base", {}).get("ref") == "main":
                when = _timestamp(row["merged_at"])
                number = int(row["number"])
                merged[number] = {"number": number, "title": row["title"], "body": row.get("body") or "",
                                  "date": when.date().isoformat(), "merged_at": row["merged_at"],
                                  "url": f"https://github.com/{REPOSITORY}/pull/{number}"}
        ordered = sorted(merged.values(), key=lambda item: (_timestamp(item["merged_at"]), item["number"]), reverse=True)
        exhausted = not response.links.get("next")
        older_page = (len(ordered) >= RELEASE_LIMIT and rows and
                      _timestamp(rows[-1]["updated_at"]) <= _timestamp(ordered[RELEASE_LIMIT - 1]["merged_at"]))
        if exhausted or older_page:
            if not ordered:
                raise ValueError("GitHub returned no merged releases")
            return ordered[:RELEASE_LIMIT]
    # Do not silently return the wrong list when pagination could not prove it.
    raise ValueError("GitHub release pagination limit reached")


class VersionHistory:
    def __init__(self, fallback_file):
        self.fallback_file = Path(fallback_file)
        self._lock = Lock()
        self._payload = None
        self._expires = 0

    def get(self):
        with self._lock:
            if self._payload is not None and time.monotonic() < self._expires:
                return self._payload
            try:
                payload = {"items": fetch_merged_updates(), "source": "github"}
                ttl = 300
            except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
                LOG.warning("GitHub release lookup unavailable; using bundled changelog")
                data = json.loads(self.fallback_file.read_text(encoding="utf-8"))
                items = data["items"]
                if not isinstance(items, list) or not items:
                    raise ValueError("Bundled changelog is empty or invalid")
                payload = {"items": items[:RELEASE_LIMIT], "source": "bundled"}
                ttl = 60
            self._payload = payload
            self._expires = time.monotonic() + ttl
            return payload
