import json
import sys
import types
import unittest
from pathlib import Path

sys.modules.setdefault("holidays", types.SimpleNamespace())
import app


ROOT = Path(__file__).resolve().parents[1]


def _row(code, name, industry, ret20, ret60, rank):
    return {"rank": rank, "code": code, "name": name, "industry": industry,
            "close": 50, "ret20": ret20, "ret60": ret60,
            "prev20": ret20 - 1, "prev60": ret60 - 1,
            "above60": ret60 >= 0, "newhigh": ret20 >= 5,
            "rs60": 80 - rank, "structure_status": "none"}


class IndustryTaxonomyTest(unittest.TestCase):
    def test_hanxiang_keeps_official_sector_and_gains_reviewed_labels(self):
        taxonomy = app._load_industry_taxonomy()
        tags = taxonomy["by_code"]["2634"]
        self.assertTrue(any(x["name"] == "航太製造／維修"
                            for x in tags["subindustries"]))
        self.assertTrue(any(x["name"] == "國防自主／軍工"
                            for x in tags["themes"]))
        defense = next(x for x in tags["themes"]
                       if x["name"] == "國防自主／軍工")
        self.assertIn("軍用飛機", defense["reason_zh"])
        self.assertIn("military aircraft", defense["reason_en"])
        rows = [_row("2634", "漢翔", "航運", 5, 8, 1)] + [
            _row("90%d" % i, "樣本%d" % i, "航運", i, i, i + 1)
            for i in range(1, 5)]
        official = app._build_industry_groups(
            rows, lambda row: [row["industry"]], 5, "official")
        self.assertEqual(official[0]["name"], "航運")


    def test_generic_group_statistics_support_multi_label_without_mutating_rows(self):
        rows = [_row("1001", "甲", "官方A", 10, 20, 1),
                _row("1002", "乙", "官方A", 0, 5, 2),
                _row("1003", "丙", "官方B", -2, -3, 3)]
        labels = {"1001": [{"name": "題材X", "relevance": "core",
                             "reason_zh": "甲的核准理由"}],
                  "1002": [{"name": "題材X", "relevance": "important"}],
                  "1003": [{"name": "題材X", "relevance": "secondary"}]}
        groups = app._build_industry_groups(
            rows, lambda row: labels[row["code"]], 3, "theme")
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["name"], "題材X")
        self.assertEqual(groups[0]["median20"], 0.0)
        self.assertEqual([s["relevance"] for s in groups[0]["stocks"]],
                         ["core", "important", "secondary"])
        self.assertEqual(groups[0]["stocks"][0]["reason_zh"], "甲的核准理由")
        self.assertTrue(all("relevance" not in row for row in rows))

    def test_theme_overlap_is_directional_and_sorted(self):
        def group(name, codes):
            return {"name": name, "stocks": [{"code": code} for code in codes]}

        groups = [group("甲題材", ["1", "2", "3", "4"]),
                  group("乙題材", ["1", "2", "3"]),
                  group("丙題材", ["1", "2", "4", "5"]),
                  group("丁題材", ["1", "9"])]
        result = app._attach_theme_overlaps(groups)
        self.assertEqual({x["name"] for x in result[0]["overlaps"]},
                         {"乙題材", "丙題材"})
        self.assertEqual(result[0]["overlaps"][0]["count"], 3)
        self.assertEqual(result[0]["overlaps"][0]["pct"], 75.0)
        self.assertEqual(result[1]["overlaps"][0]["pct"], 100.0)


    def test_seed_groups_are_unique_and_have_valid_relevance(self):
        seed = json.loads((ROOT / "industry_taxonomy_seed.json").read_text(encoding="utf-8"))
        for kind in ("subindustries", "themes"):
            names = [group["name"] for group in seed[kind]]
            self.assertEqual(len(names), len(set(names)))
            for group in seed[kind]:
                self.assertGreaterEqual(len(group["members"]), 3)
                self.assertLessEqual(set(group["members"].values()),
                                     {"core", "important", "secondary"})


if __name__ == "__main__":
    unittest.main()
