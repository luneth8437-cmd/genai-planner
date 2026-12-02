"""冲突检测规则引擎离线测试（不联网、不读凭据、不连 Moodle/Artemis）。

    python -I -B tests/test_conflict_engine.py
"""
from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "conflicts"
import commute
import conflict_engine as ce

SEMESTER = {"start": "2026-10-19", "end": "2027-02-12"}   # 10/19 是周一
OLD = {"date": "2026-12-01", "start": "10:00", "end": "12:00", "location": "HN · Campus"}   # 周二
NEW = {"date": "2026-12-03", "start": "14:00", "end": "16:00", "location": "HN · Campus"}   # 周四


def change(**kw):
    base = {"id": "chg-001", "course_key": "INHN0004", "title": "离散结构 讲授课",
            "type": "reschedule", "scope": "once", "original": dict(OLD), "new": dict(NEW),
            "source": "artemis:announcements-626",
            "url": "https://artemis.tum.de/courses/626/messages",
            "quote": "Die Vorlesung am 01.12. wird auf den 03.12. verschoben.",
            "confidence": 0.92, "confirmed_by": "tutor"}
    base.update(kw)
    return base


def commitment(**kw):
    base = {"id": "c-other", "type": "class", "course_key": "MGTHN0133",
            "title": "创业与家族企业 授课", "weekday": 3, "start": "14:00", "end": "16:00",
            "location": "HN · Bildungscampus", "recurrence": "weekly"}
    base.update(kw)
    return base


def run(changes, commitments=None, **kw):
    return ce.detect(changes, commitments or [], semester=SEMESTER, **kw)


def rules(report):
    return [c["rule"] for c in report["conflicts"]]


class TestRules(unittest.TestCase):

    def test_r1_overlap(self):
        r = run([change()], [commitment()])
        self.assertIn("R1_TIME_OVERLAP", rules(r))
        hit = next(c for c in r["conflicts"] if c["rule"] == "R1_TIME_OVERLAP")
        self.assertEqual(hit["severity"], "blocking")
        self.assertEqual(hit["affected"], ["c-other"])
        self.assertEqual(r["summary"]["blocking"], 1)

    def test_half_open_interval(self):
        self.assertNotIn("R1_TIME_OVERLAP", rules(run([change()], [commitment(start="12:00", end="14:00")])))

    def test_r2_commute(self):
        r = run([change(new=dict(NEW, start="10:00", end="11:00"))],
                [commitment(start="11:10", end="12:10")])
        self.assertIn("R2_COMMUTE", rules(r))

    def test_r2_same_location(self):
        r = run([change(new=dict(NEW, start="10:00", end="11:00"))],
                [commitment(start="11:10", end="12:10", location="HN · Campus")])
        self.assertNotIn("R2_COMMUTE", rules(r))

    def test_r2_buffer_boundary(self):
        r = run([change(new=dict(NEW, start="10:00", end="11:00"))],
                [commitment(start="11:20", end="12:20")])
        self.assertNotIn("R2_COMMUTE", rules(r))

    def test_r3_source_conflict(self):
        other = change(id="chg-002", source="moodle:100002", new=dict(NEW, start="08:00", end="10:00"))
        r = run([change(), other])
        self.assertEqual(r["conflicts"], [])
        self.assertEqual(len(r["needs_review"]), 2)

    def test_r4_anchor(self):
        r = run([change(anchor_tasks=[{"id": "t", "date": "2026-12-01", "title": "预习 L05"}])])
        hit = next(c for c in r["conflicts"] if c["rule"] == "R4_ANCHOR_BROKEN")
        self.assertEqual(hit["suggestions"][0]["to"], "2026-12-02")
        self.assertTrue(hit["suggestions"][0]["requires_confirm"])

    def test_r5_deadline_inversion(self):
        r = run([change(deadlines=[{"id": "d", "date": "2026-12-02", "time": "23:59", "title": "E05"}])])
        self.assertIn("R5_DEADLINE_INVERSION", rules(r))

    def test_r6_recurrence(self):
        weekly = change(scope="whole_semester",
                        new={"date": "2026-12-03", "start": "10:00", "end": "12:00", "location": "HN · Campus"})
        r = run([weekly], [commitment(start="10:00", end="12:00", weeks=[7])])
        hits = [c for c in r["conflicts"] if c["rule"] == "R1_TIME_OVERLAP"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["recurrence_week"], 7)

    def test_r7_released_slot(self):
        r = run([change()])
        self.assertEqual(len(r["opportunities"]), 1)
        self.assertEqual(r["conflicts"], [])

    def test_r8_sleep_and_special_date(self):
        self.assertIn("R8_HARD_CONSTRAINT", rules(run([change(new=dict(NEW, start="06:00", end="08:00"))])))
        r = run([change()], special_dates={"2026-12-03": "出去玩 不排任务"})
        self.assertIn("R8_HARD_CONSTRAINT", rules(r))

    def test_r0_uncertainty_never_guesses(self):
        for kw in ({"confidence": 0.4}, {"confirmed_by": "student"}, {"new": None}):
            with self.subTest(kw=kw):
                r = run([change(**kw)], [commitment()])
                self.assertEqual(r["conflicts"], [])
                self.assertTrue(r["needs_review"])

    def test_every_conflict_has_evidence(self):
        r = run([change(anchor_tasks=[{"id": "t", "date": "2026-12-01", "title": "预习"}])], [commitment()])
        for c in r["conflicts"]:
            self.assertTrue(c["explanation"].strip())
            self.assertTrue(c["evidence"]["source"])
            self.assertTrue(c["id"].startswith("cf-"))

    def test_superseded_self_not_a_conflict(self):
        moved = change(new={"date": "2026-12-01", "start": "11:30", "end": "13:30", "location": "HN · Campus"})
        r = run([moved], [commitment(id="c-self", course_key="INHN0004", weekday=1,
                                     start="10:00", end="12:00", location="HN · Campus")])
        self.assertEqual(r["conflicts"], [])

    def test_idempotent(self):
        a, b = run([change()], [commitment()]), run([change()], [commitment()])
        a.pop("generated_at"), b.pop("generated_at")
        self.assertEqual(a, b)

    def test_invalid_input_rejected(self):
        for kw in ({"new": dict(NEW, start="25:00")},
                   {"new": dict(NEW, start="16:00", end="14:00")},
                   {"url": "https://evil.example/notice"},
                   {"url": "https://artemis.tum.de/x?token=abc"},
                   {"source": "random-blog"}):
            with self.subTest(kw=kw), self.assertRaises(ce.ConflictError):
                run([change(**kw)])

    def test_fixture_end_to_end(self):
        data = json.loads((FIXTURES / "示例.json").read_text(encoding="utf-8"))
        r = ce.detect(data["changes"], data["commitments"], semester=data["semester"],
                      special_dates=data["special_dates"])
        for key in ("blocking", "needs_review", "opportunities"):
            self.assertEqual(r["summary"][key], data["expected"][key])
        self.assertIn(data["expected"]["rule"], rules(r))


class TestLocalState(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ce-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "Planner"
        self.root.mkdir()
        self.data = json.loads((FIXTURES / "示例.json").read_text(encoding="utf-8"))
        self.write_ledger()
        (self.root / ce.CHANGES).write_text(json.dumps(
            {"version": 1, "changes": self.data["changes"]}, ensure_ascii=False), encoding="utf-8")

    def write_ledger(self, **kw):
        ledger = {"version": 1, "timezone": ce.TIMEZONE, "semester": self.data["semester"],
                  "special_dates": self.data["special_dates"], "commitments": self.data["commitments"]}
        ledger.update(kw)
        (self.root / ce.LEDGER).write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_report_is_strictly_read_only(self):
        before = self.snapshot()
        result = ce.report(self.root)
        self.assertEqual(before, self.snapshot())
        self.assertFalse(result["setup_required"])
        self.assertEqual(result["open"]["conflicts"], 2)   # R1 + R4
        self.assertEqual(result["summary"]["needs_review"], 1)

    def test_missing_ledger_guides_setup_without_writing(self):
        (self.root / ce.LEDGER).unlink()
        before = self.snapshot()
        result = ce.report(self.root)
        self.assertTrue(result["setup_required"])
        self.assertIn("baseline timetable", result["hint"])
        self.assertEqual(before, self.snapshot())

    def test_ingest_merges_by_id(self):
        ce.ingest(self.root, [change(id="chg-003", course_key="INHN0011", title="新增调课")])
        stored = json.loads((self.root / ce.CHANGES).read_text(encoding="utf-8"))
        self.assertEqual({c["id"] for c in stored["changes"]}, {"chg-001", "chg-002", "chg-003"})
        ce.ingest(self.root, [change(id="chg-001", title="更正后的标题")])
        stored = json.loads((self.root / ce.CHANGES).read_text(encoding="utf-8"))
        self.assertEqual(len(stored["changes"]), 3)
        self.assertEqual(next(c for c in stored["changes"] if c["id"] == "chg-001")["title"], "更正后的标题")

    def test_ingest_rejects_credentials(self):
        with self.assertRaises(ce.ConflictError):
            ce.ingest(self.root, [change(token="should-not-be-stored")])

    def test_ack_writes_only_receipt(self):
        conflict_id = ce.report(self.root)["conflicts"][0]["id"]
        (self.root / "计划").mkdir()
        (self.root / "计划" / "2026-12-03.json").write_text('{"version":2}', encoding="utf-8")
        before = self.snapshot()
        ce.ack(self.root, [conflict_id])
        after = self.snapshot()
        self.assertEqual(before["计划/2026-12-03.json"], after["计划/2026-12-03.json"])
        self.assertEqual(before[ce.CHANGES], after[ce.CHANGES])
        self.assertEqual(before[ce.LEDGER], after[ce.LEDGER])
        self.assertIn(ce.RECEIPTS, after)
        self.assertTrue(ce.report(self.root)["conflicts"][0]["acked"])

    def test_ack_rejects_unknown_id_without_writing(self):
        with self.assertRaises(ce.ConflictError):
            ce.ack(self.root, ["cf-does-not-exist"])
        self.assertFalse((self.root / ce.RECEIPTS).exists())

    def test_init_never_overwrites(self):
        (self.root / ce.LEDGER).unlink()
        self.assertTrue(ce.init(self.root)["ok"])
        first = (self.root / ce.LEDGER).read_bytes()
        self.assertFalse(ce.init(self.root)["ok"])
        self.assertEqual((self.root / ce.LEDGER).read_bytes(), first)

    def test_settings_special_date_is_honoured(self):
        template = ROOT / "docs" / "nightly-plan" / "规划设定.模板.md"
        text = template.read_text(encoding="utf-8").replace(
            "| | | |\n", "| 2026-12-03 | 出去玩 | 不排任务 |\n", 1)
        (self.root / "规划设定.md").write_text(text, encoding="utf-8")
        result = ce.report(self.root)
        self.assertIn("R8_HARD_CONSTRAINT", rules(result))

    def test_cli_detect_writes_report_only_when_asked(self):
        out = self.tmp / "报告.json"
        with redirect_stdout(io.StringIO()):
            code = ce.main(["--root", str(self.root), "detect", "--out", str(out)])
        self.assertEqual(code, 0)
        self.assertTrue(out.exists())
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["summary"]["blocking"], 1)


DEMO = json.loads((FIXTURES / "通勤示例.json").read_text(encoding="utf-8"))


def demo(with_table=True):
    return ce.detect(DEMO["changes"], DEMO["commitments"], semester=DEMO["semester"],
                     special_dates=DEMO["special_dates"],
                     commute_table=commute.normalize(DEMO["commute"]) if with_table else None)


class TestCommuteRules(unittest.TestCase):

    def setUp(self):
        self.t = commute.normalize(DEMO["commute"])
        self.r = demo()

    def r2(self, day):
        return [c for c in self.r["conflicts"]
                if c["rule"] == "R2_COMMUTE" and c["date"] == day]

    def test_walk_fails_bike_works_is_warning_with_switch_suggestion(self):
        hits = self.r2("2026-12-10")
        self.assertEqual(len(hits), 1)
        hit = hits[0]
        self.assertEqual(hit["severity"], "warning")
        self.assertEqual(hit["commute"]["gap_minutes"], 15)
        self.assertEqual((hit["commute"]["walk_needed"], hit["commute"]["bike_needed"]), (21, 11))
        self.assertFalse(hit["commute"]["estimated"])
        self.assertEqual(hit["suggestions"][0]["action"], "switch_to_bike")
        self.assertIn("Walk 21 min", hit["explanation"])
        self.assertIn("Bike 11 min", hit["explanation"])

    def test_both_modes_fail_is_blocking(self):
        hit = self.r2("2026-12-11")[0]
        self.assertEqual(hit["severity"], "blocking")
        self.assertEqual(hit["suggestions"][0]["action"], "review_manually")
        self.assertTrue(hit["suggestions"][0]["requires_confirm"])

    def test_measured_walk_time_is_enough_means_no_conflict(self):
        r = run([change(new=dict(NEW, start="10:00", end="11:00"))],
                [commitment(start="11:30", end="12:30", location="HN · Bahnhof")],
                commute_table=self.t)
        self.assertNotIn("R2_COMMUTE", rules(r))

    def test_unknown_pair_is_estimated_and_never_blocking(self):
        sparse = commute.normalize({"locations": {"A": {}, "B": {}}, "matrix": {}})
        r = run([change(new={"date": "2026-12-03", "start": "10:00", "end": "11:00", "location": "A"})],
                [commitment(start="11:01", end="12:00", location="B")], commute_table=sparse)
        hits = [c for c in r["conflicts"] if c["rule"] == "R2_COMMUTE"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["severity"], "warning")
        self.assertTrue(hits[0]["commute"]["estimated"])
        self.assertEqual(hits[0]["suggestions"], [])

    def test_reverse_direction_existing_class_ends_just_before(self):
        r = run([change(new=dict(NEW, start="14:00", end="16:00"))],
                [commitment(start="13:50", end="14:00", location="HN · Bahnhof")],
                commute_table=self.t)
        hits = [c for c in r["conflicts"] if c["rule"] == "R2_COMMUTE"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["commute"]["gap_minutes"], 0)
        self.assertIn("Only 0 min after", hits[0]["explanation"])

    def test_overlap_is_not_double_counted_as_commute(self):
        self.assertEqual(len([c for c in self.r["conflicts"] if c["rule"] == "R1_TIME_OVERLAP"]), 1)
        self.assertEqual(len([c for c in self.r["conflicts"] if c["rule"] == "R2_COMMUTE"]), 2)
        self.assertNotIn("2026-12-03", [c["date"] for c in self.r["conflicts"] if c["rule"] == "R2_COMMUTE"])

    def test_every_r2_carries_structured_commute_evidence(self):
        for hit in [c for c in self.r["conflicts"] if c["rule"] == "R2_COMMUTE"]:
            for key in ("from", "to", "walk", "bike", "buffer", "source", "estimated",
                        "gap_minutes", "walk_needed", "bike_needed"):
                self.assertIn(key, hit["commute"])

    def test_legacy_fallback_preserves_old_behaviour(self):
        legacy = demo(with_table=False)
        hits = [c for c in legacy["conflicts"] if c["rule"] == "R2_COMMUTE"]
        self.assertTrue(hits)
        self.assertTrue(all(c["severity"] == "warning" for c in hits))
        self.assertIn("below the 20 min travel buffer", hits[0]["explanation"])
        self.assertTrue(hits[0]["commute"]["estimated"])

    def test_demo_fixture_end_to_end(self):
        expected = DEMO["expected"]
        for key in ("blocking", "warning", "needs_review", "opportunities"):
            self.assertEqual(self.r["summary"][key], expected[key], key)
        self.assertEqual(len(self.r2("2026-12-10")), expected["r2_warning"])
        self.assertEqual(len(self.r2("2026-12-11")), expected["r2_blocking"])
        for rule in expected["rules"]:
            self.assertIn(rule, rules(self.r))


class TestCommuteState(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ce-commute-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "Planner"
        self.root.mkdir()
        (self.root / ce.LEDGER).write_text(json.dumps(
            {"version": 1, "timezone": ce.TIMEZONE, "semester": DEMO["semester"],
             "special_dates": {}, "commitments": DEMO["commitments"]}, ensure_ascii=False), encoding="utf-8")
        (self.root / ce.CHANGES).write_text(json.dumps(
            {"version": 1, "changes": DEMO["changes"]}, ensure_ascii=False), encoding="utf-8")
        (self.root / ce.COMMUTE).write_text(json.dumps(DEMO["commute"], ensure_ascii=False), encoding="utf-8")

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_report_is_read_only_and_exposes_table(self):
        before = self.snapshot()
        result = ce.report(self.root)
        self.assertEqual(before, self.snapshot())
        view = result["commute"]
        self.assertTrue(view["loaded"])
        self.assertEqual(len(view["rows"]), 6)
        self.assertEqual([m["id"] for m in view["modes"]], ["walk", "bike"])
        self.assertEqual(view["safety_buffer_minutes"], 3)
        self.assertTrue(result["sources"]["commute"])

    def test_init_commute_never_overwrites(self):
        first = (self.root / ce.COMMUTE).read_bytes()
        self.assertFalse(ce.init_commute(self.root)["ok"])
        self.assertEqual((self.root / ce.COMMUTE).read_bytes(), first)
        (self.root / ce.COMMUTE).unlink()
        self.assertTrue(ce.init_commute(self.root)["ok"])
        self.assertEqual(len(ce.read_commute(self.root)["matrix"]), 10)

    def test_import_commute_merges_and_writes_only_commute_file(self):
        before = self.snapshot()
        result = ce.import_commute(self.root, [
            {"from": "Campus", "to": "Bahnhof", "walk": 17, "bike": 6,
             "source": "实测 2026-12-01", "measured_at": "2026-12-01"}])
        self.assertTrue(result["ok"])
        after = self.snapshot()
        self.assertNotEqual(before[ce.COMMUTE], after[ce.COMMUTE])
        for key in (ce.LEDGER, ce.CHANGES):
            self.assertEqual(before[key], after[key])
        self.assertEqual(set(after) - set(before), set())
        info = commute.lookup(ce.read_commute(self.root), "Campus", "Bahnhof")
        self.assertEqual((info["walk"], info["bike"]), (17, 6))
        row = next(r for r in ce.report(self.root)["commute"]["rows"]
                   if {r["from"], r["to"]} == {"HN · Campus", "HN · Bahnhof"})
        self.assertEqual((row["walk"], row["bike"]), (17, 6))

    def test_import_commute_adds_new_location_and_lists_gaps(self):
        ce.import_commute(self.root, [
            {"from": "HN · Campus", "to": "HN · Neues Gebäude", "walk": 13, "bike": 5}])
        t = ce.read_commute(self.root)
        self.assertIn("HN · Neues Gebäude", t["locations"])
        self.assertTrue(commute.missing_pairs(t, list(t["locations"])))
        view = ce._commute_view(t, None, [{"new": {"location": "HN · Neues Gebäude"},
                                           "original": {"location": "HN · Campus"}}])
        self.assertIn("HN · Neues Gebäude", view["locations"])

    def test_import_commute_rejects_bad_values_without_writing(self):
        before = self.snapshot()
        for entries in ([], [{"from": "A", "to": "A", "walk": 1, "bike": 1}],
                        [{"from": "A", "to": "B", "walk": -5, "bike": 1}],
                        [{"from": "A", "to": "B", "walk": 5, "bike": 5, "source": "token=abc"}]):
            with self.subTest(entries=str(entries)[:60]), self.assertRaises(ce.ConflictError):
                ce.import_commute(self.root, entries)
        self.assertEqual(before, self.snapshot())

    def test_cli_commute_check_and_show_are_read_only(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ce.main(["--root", str(self.root), "commute-check"]), 0)
        self.assertIn("missing_pairs", out.getvalue())
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ce.main(["--root", str(self.root), "commute-show"]), 0)
        self.assertEqual(len(json.loads(out.getvalue())["rows"]), 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
