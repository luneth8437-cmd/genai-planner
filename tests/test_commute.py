"""通勤时间参考表离线测试：纯查表、不联网、不读凭据、不写盘。

    python -I -B tests/test_commute.py
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import commute

TEMPLATE = json.loads((ROOT / "examples" / "通勤时间.模板.json").read_text(encoding="utf-8"))


def table(**kw):
    data = json.loads(json.dumps(TEMPLATE, ensure_ascii=False))
    data.update(kw)
    return commute.normalize(data)


class TestNormalize(unittest.TestCase):

    def test_template_is_valid(self):
        t = table()
        self.assertEqual(len(t["matrix"]), 10)
        self.assertEqual(t["safety_buffer_minutes"], 3)
        self.assertEqual(t["default_mode"], "walk")

    def test_pair_key_is_symmetric(self):
        self.assertEqual(commute.pair_key("A", "B"), commute.pair_key("B", "A"))

    def test_rejects_bad_shapes(self):
        for bad in ({}, {"locations": {}, "matrix": {}},
                    {"locations": {"A": {}}, "matrix": {"A|A": {"walk": 1, "bike": 1}}},
                    {"locations": {"A": {}}, "matrix": {"A|B": {"walk": 1, "bike": 1}}},
                    {"locations": {"A": {}, "B": {}}, "matrix": {"A": {"walk": 1, "bike": 1}}},
                    {"locations": {"A": {}, "B": {}}, "matrix": {"A|B": {"walk": -1, "bike": 1}}},
                    {"locations": {"A": {}, "B": {}}, "matrix": {"A|B": {"walk": 2.5, "bike": 1}}},
                    {"locations": {"A": {}, "B": {}}, "matrix": {"A|B": {"walk": True, "bike": 1}}},
                    {"locations": {"A": {}, "B": {}}, "matrix": {"A|B": {"walk": 999, "bike": 1}}},
                    dict(TEMPLATE, default_mode="teleport"),
                    dict(TEMPLATE, measured_at="2026-13-01"),
                    dict(TEMPLATE, safety_buffer_minutes=999)):
            with self.subTest(bad=str(bad)[:80]), self.assertRaises(commute.CommuteError):
                commute.normalize(bad)

    def test_rejects_credentials(self):
        with self.assertRaises(commute.CommuteError):
            commute.normalize(dict(TEMPLATE, api_key="should-not-be-stored"))


class TestLookup(unittest.TestCase):

    def setUp(self):
        self.t = table()

    def test_alias_and_whitespace(self):
        self.assertEqual(commute.canonical("  Bahnhof ", self.t), "HN · Bahnhof")
        self.assertEqual(commute.canonical(None, self.t), None)
        self.assertEqual(commute.canonical("  ", self.t), None)

    def test_measured_pair_and_buffer(self):
        info = commute.lookup(self.t, "Campus", "Bahnhof")
        self.assertFalse(info["estimated"])
        self.assertTrue(info["known"])
        self.assertEqual((info["walk"], info["bike"], info["buffer"]), (18, 8, 3))
        self.assertEqual(commute.commute_minutes(self.t, "Campus", "Bahnhof"), 21)
        self.assertEqual(commute.commute_minutes(self.t, "Bahnhof", "Campus", "bike"), 11)

    def test_same_location_costs_zero(self):
        info = commute.lookup(self.t, "Campus", "  Campus  ")
        self.assertTrue(info["same"])
        self.assertEqual(commute.commute_minutes(self.t, "Campus", "Campus"), 0)

    def test_unknown_pair_uses_fallback_and_is_estimated(self):
        info = commute.lookup(self.t, "HN · Campus", "HN · Neuer Ort")
        self.assertTrue(info["estimated"])
        self.assertFalse(info["known"])
        self.assertEqual(info["walk"], self.t["fallback_minutes"])
        self.assertEqual(info["bike"], self.t["fallback_minutes"])

    def test_missing_location_is_estimated(self):
        info = commute.lookup(self.t, None, "Bahnhof")
        self.assertTrue(info["estimated"])
        self.assertEqual(info["walk"], self.t["fallback_minutes"])

    def test_official_handbook_values_are_used(self):
        info = commute.lookup(self.t, "Bahnhof", "Bildungscampus")
        self.assertEqual((info["walk"], info["bike"]), (15, 7))
        self.assertIn("学生手册", info["source"])

    def test_legacy_table(self):
        t = commute.legacy_table(20)
        info = commute.lookup(t, "A", "B")
        self.assertTrue(info["estimated"])
        self.assertEqual((info["walk"], info["bike"], info["buffer"]), (20, 20, 0))
        self.assertEqual(commute.commute_minutes(t, "A", "B"), 20)

    def test_bad_mode_rejected(self):
        with self.assertRaises(commute.CommuteError):
            commute.commute_minutes(self.t, "Campus", "Bahnhof", "drive")


class TestRowsAndGaps(unittest.TestCase):

    def test_rows_only_contain_measured_pairs(self):
        rows = table()["matrix"] and commute.rows(table())
        self.assertEqual(len(rows), 10)
        self.assertTrue(all("walk" in r and "bike" in r and "from" in r for r in rows))

    def test_missing_pairs_lists_unmeasured_combinations(self):
        t = table(matrix={"HN · Campus|HN · Bahnhof": {"walk": 18, "bike": 8}})
        missing = commute.missing_pairs(t, ["Campus", "Bahnhof", "Experimenta"])
        pairs = {commute.pair_key(m["from"], m["to"]) for m in missing}
        self.assertEqual(len(pairs), 2)
        self.assertNotIn(commute.pair_key("HN · Campus", "HN · Bahnhof"), pairs)
        self.assertIn(commute.pair_key("HN · Campus", "HN · Experimenta"), pairs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
