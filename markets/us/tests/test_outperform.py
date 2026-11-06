"""跑贏大盤頁：市值前 300 大近 5／10／20／60 日報酬 vs 納斯達克。"""
import os
import sys
import tempfile
import types
import unittest
from datetime import date, timedelta

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import app


def _dates(n):
    d, out = date(2026, 1, 2), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


class OutperformTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_cache = app.CACHE_DIR
        app.CACHE_DIR = self.tmp.name
        app._OUTPERFORM_MEMO.update(at=0.0, val=None)
        days = _dates(70)
        self.as_of = days[-1]
        # 指數每天 +0.1%；WIN 每天 +1%；LOSE 每天 −0.5%；OLD 少最後一天。
        app._save_cache("nasdaq_index.json",
                        {d: 100 * 1.001 ** i for i, d in enumerate(days)})
        app._save_cache("universe.json", [
            {"symbol": "WIN", "name": "Winner Inc", "sector": "Technology", "mktcap": 3},
            {"symbol": "LOSE", "name": "Loser Corp", "sector": "Energy", "mktcap": 2},
            {"symbol": "OLD", "name": "Stale Co", "sector": "Energy", "mktcap": 1},
        ])
        app._save_cache("hist_WIN.json", [[d, 50 * 1.01 ** i] for i, d in enumerate(days)])
        app._save_cache("hist_LOSE.json", [[d, 50 * 0.995 ** i] for i, d in enumerate(days)])
        app._save_cache("hist_OLD.json", [[d, 10 + i] for i, d in enumerate(days[:-1])])

    def tearDown(self):
        app.CACHE_DIR = self.old_cache
        app._OUTPERFORM_MEMO.update(at=0.0, val=None)
        self.tmp.cleanup()

    def test_compares_each_period_with_the_same_nasdaq_window(self):
        d = app.build_outperform()
        self.assertEqual(d["as_of"], self.as_of)
        self.assertEqual(d["periods"], [5, 10, 20, 60])
        self.assertEqual(d["stale"], 1)
        rows = {r["code"]: r for r in d["rows"]}
        self.assertEqual(set(rows), {"WIN", "LOSE"})
        for p in (5, 10, 20, 60):
            k = str(p)
            bench = (1.001 ** p - 1) * 100
            self.assertAlmostEqual(d["summary"][k]["benchmark"], bench, places=2)
            self.assertEqual(d["summary"][k]["beat"], 1)
            self.assertEqual(d["summary"][k]["total"], 2)
            self.assertAlmostEqual(rows["WIN"]["excess"][k],
                                   (1.01 ** p - 1) * 100 - bench, places=1)
            self.assertLess(rows["LOSE"]["excess"][k], 0)
        self.assertEqual(rows["WIN"]["rank"], 1)

    def test_lagging_index_does_not_declare_winners(self):
        idx = app._load_cache("nasdaq_index.json", None)
        idx.pop(self.as_of)
        app._save_cache("nasdaq_index.json", idx)
        d = app.build_outperform()
        self.assertTrue(all(s["benchmark"] is None and s["beat"] == 0
                            for s in d["summary"].values()))
        self.assertTrue(all(not r["excess"] for r in d["rows"]))

    def test_api_returns_cached_payload(self):
        r = app.app.test_client().get("/api/outperform")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["summary"]["20"]["beat"], 1)


class OutperformPageTests(unittest.TestCase):
    def test_page_route_nav_and_loader(self):
        html = app.app.test_client().get("/outperform").get_data(as_text=True)
        self.assertIn('<div class="page show" id="pbeat">', html)
        self.assertIn('START_PAGE === "pbeat") loadOutperform()', html)
        self.assertIn('data-page="pbeat" href="/outperform"', html)
        sidebar = html[html.index('<nav id="sidebar">'):html.index("</nav>")]
        self.assertLess(sidebar.index('href="/pro/rs"'), sidebar.index('href="/outperform"'))
        self.assertLess(sidebar.index('href="/outperform"'), sidebar.index('href="/canslim"'))
        self.assertIn("outperform", app.PAGE_ROUTES)


if __name__ == "__main__":
    unittest.main()
