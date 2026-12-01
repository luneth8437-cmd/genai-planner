"""planner_core 冲突规则引擎的离线测试。"""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from planner_core.conflicts import CONFLICT_RULES, conflict_key, detect
from planner_core.core.model import CanonicalTask, Commitment, PlanResult, ScheduledChunk

WEEK = "2026-11-30"
NOW = datetime(2026, 11, 30, 8, 0)


def task(task_id="t1", **changes):
    base = dict(task_id=task_id, title="Assignment 3", course_key="INHN0002",
                task_type="assignment", due_at="2026-12-04T23:59:00+01:00",
                priority=4, duration_min=90)
    base.update(changes)
    return CanonicalTask(**base)


def plan(*chunks):
    items = [ScheduledChunk(task_id=task_id, title=title, start=start, end=end,
                            priority=priority, chunk_index=index, chunk_count=count)
             for index, (task_id, title, start, end, priority, count) in enumerate(chunks)]
    return PlanResult(solver="heuristic", status="HEURISTIC", objective=0, week_start=WEEK,
                      generated_at="2026-11-30T08:00:00+01:00", items=items)


def rules(report):
    return {item["rule"] for item in report["conflicts"]}


class ConflictTests(unittest.TestCase):
    def test_clean_plan_has_no_conflicts(self):
        report = detect([task()], plan=plan(("t1", "Assignment 3", 600, 690, 4, 1)),
                        week_start=WEEK, now=NOW)
        self.assertEqual(report["conflicts"], [])
        self.assertEqual(report["summary"]["blocking"], 0)

    def test_overlapping_blocks_are_blocking(self):
        report = detect([task(), task("t2", title="Other")],
                        plan=plan(("t1", "Assignment 3", 600, 690, 4, 1),
                                  ("t2", "Other", 660, 750, 3, 1)),
                        week_start=WEEK, now=NOW)
        self.assertIn("C5_TIME_OVERLAP", rules(report))
        self.assertEqual(report["summary"]["blocking"], 1)

    def test_daily_cap_is_enforced(self):
        chunks = [("t1", "A", 600, 720, 4, 1), ("t2", "B", 720, 840, 4, 1),
                  ("t3", "C", 840, 960, 4, 1)]
        report = detect([task("t1"), task("t2"), task("t3")], plan=plan(*chunks),
                        week_start=WEEK, now=NOW)
        self.assertIn("C7_DAILY_OVERLOAD", rules(report))

    def test_late_completion_is_blocking(self):
        report = detect([task(due_at="2026-11-30T12:00:00+01:00")],
                        plan=plan(("t1", "Assignment 3", 13 * 60, 14 * 60, 4, 1)),
                        week_start=WEEK, now=NOW)
        self.assertIn("C6_DEADLINE_LATE", rules(report))

    def test_implausible_early_morning_deadline(self):
        report = detect([task(due_at="2026-12-02T03:00:00+01:00")], week_start=WEEK, now=NOW)
        self.assertIn("C2_IMPLAUSIBLE_TIME", rules(report))

    def test_past_due_task_is_flagged(self):
        report = detect([task(due_at="2026-11-29T23:59:00+01:00")], week_start=WEEK, now=NOW)
        self.assertIn("C3_PAST_DUE", rules(report))

    def test_review_queue_not_conflict(self):
        low = task(confidence=0.4, requires_review=True,
                   issues=[{"code": "E_N_MISSING_COURSE", "field": "course", "review": True,
                            "detail": "所有来源都无法确定课程归属。"}])
        report = detect([low], week_start=WEEK, now=NOW)
        self.assertEqual(report["conflicts"], [])
        self.assertEqual(report["summary"]["review"], 1)
        self.assertEqual(report["needs_review"][0]["task_id"], "t1")

    def test_commute_gap_uses_location_table(self):
        commitments = [
            Commitment(id="a", title="Class A", date="2026-11-30", start="10:00", end="12:00",
                       location="Campus"),
            Commitment(id="b", title="Class B", date="2026-11-30", start="12:10", end="14:00",
                       location="Garching"),
        ]
        report = detect([], plan=plan(), commitments=commitments, week_start=WEEK, now=NOW,
                        commute_minutes={("Campus", "Garching"): 30})
        self.assertIn("C8_COMMUTE_GAP", rules(report))

    def test_commitments_overlap_flags_schedule_data(self):
        commitments = [
            Commitment(id="a", title="A", date="2026-11-30", start="10:00", end="12:00"),
            Commitment(id="b", title="B", date="2026-11-30", start="11:00", end="13:00"),
        ]
        report = detect([], plan=plan(), commitments=commitments, week_start=WEEK, now=NOW)
        self.assertIn("C12_COMMITMENT_OVERLAP", rules(report))

    def test_plan_outside_waking_window(self):
        report = detect([task()], plan=plan(("t1", "Assignment 3", 6 * 60, 7 * 60 + 30, 4, 1)),
                        week_start=WEEK, now=NOW)
        self.assertIn("C11_OUTSIDE_WAKING", rules(report))

    def test_conflict_ids_and_keys_are_stable(self):
        first = detect([task(due_at="2026-12-02T03:00:00+01:00")], week_start=WEEK, now=NOW)
        second = detect([task(due_at="2026-12-02T03:00:00+01:00")], week_start=WEEK, now=NOW)
        self.assertEqual([row["id"] for row in first["conflicts"]],
                         [row["id"] for row in second["conflicts"]])
        self.assertEqual(conflict_key(first["conflicts"][0]),
                         conflict_key(second["conflicts"][0]))
        self.assertIn(first["conflicts"][0]["rule"], CONFLICT_RULES)

    def test_bad_task_data_is_rejected(self):
        with self.assertRaises(ValueError):
            CanonicalTask(task_id="", title="x", course_key=None, task_type="assignment")

    def test_aware_now_is_accepted(self):
        report = detect([task(due_at="2026-11-29T23:59:00+01:00")], week_start=WEEK,
                        now=datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc))
        self.assertIn("C3_PAST_DUE", rules(report))


if __name__ == "__main__":
    unittest.main()
