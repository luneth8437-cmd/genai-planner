"""planner_core 约束排程的离线测试（兜底求解器必测；有 OR-Tools 时加测 CP-SAT）。"""

import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from planner_core.core.config import SchedulingConfig
from planner_core.core.model import CanonicalTask, Commitment
from planner_core.core.timeutil import clock_minutes, parse_date
from planner_core.scheduling import available, cpsat, solve

WEEK = "2026-11-30"


def task(task_id, duration, due, priority=3, course="INHN0002"):
    return CanonicalTask(task_id=task_id, title=f"Task {task_id}", course_key=course,
                         task_type="assignment", due_at=due, priority=priority,
                         duration_min=duration)


def commit(day, start, end, title="Class"):
    return Commitment(id=f"{day}-{start}", title=title, date=day, start=start, end=end,
                      location="Campus")


def at(day_offset, clock):
    return day_offset * 1440 + clock_minutes(clock)


class PlanInvariants(unittest.TestCase):
    def assert_valid(self, plan, tasks, commitments, config):
        by_id = {item.task_id: item for item in tasks}
        # 1. 每天不重叠，且不碰睡眠时段/固定安排（含缓冲）
        for day in range(7):
            rows = [(item.start, item.end) for item in plan.items if item.start // 1440 == day]
            for commitment in commitments:
                if parse_date(commitment.date).weekday() != day:
                    continue
                begin = day * 1440 + clock_minutes(commitment.start)
                finish = day * 1440 + clock_minutes(commitment.end)
                rows.append((begin - config.commitment_buffer_minutes,
                             finish + config.commitment_buffer_minutes))
            rows.append((day * 1440, day * 1440 + clock_minutes(config.day_start)))
            rows.append((day * 1440 + clock_minutes(config.day_end), (day + 1) * 1440))
            rows.sort()
            for (a, b), (c, d) in zip(rows, rows[1:]):
                self.assertLessEqual(b, c + 1e-9, f"day {day}: {(a, b)} overlaps {(c, d)}")
            usage = sum(item.minutes for item in plan.items if item.start // 1440 == day)
            self.assertLessEqual(usage, config.daily_cap_minutes)
        # 2. 同一任务的段数、总时长、编号
        for task_id, chunks in self.group(plan).items():
            spec = by_id[task_id]
            self.assertLessEqual(len(chunks), config.max_chunks)
            self.assertEqual(sum(chunk.minutes for chunk in chunks), spec.effective_duration())
            self.assertEqual(len(chunks), chunks[0].chunk_count)
            self.assertEqual([chunk.chunk_index for chunk in sorted(chunks, key=lambda c: c.start)],
                             list(range(len(chunks))))
        # 3. 没有重复任务同时出现在放弃列表里
        self.assertFalse({item.task_id for item in plan.dropped} & plan.task_ids())

    @staticmethod
    def group(plan):
        grouped = {}
        for item in plan.items:
            grouped.setdefault(item.task_id, []).append(item)
        return grouped


class HeuristicSchedulingTests(PlanInvariants):
    def setUp(self):
        self.config = SchedulingConfig(daily_cap_minutes=240, workers=1)
        self.commitments = [commit("2026-11-30", "08:00", "10:00"),
                            commit("2026-12-01", "10:00", "12:00")]

    def test_hard_constraints_hold(self):
        tasks = [task("t1", 120, "2026-12-04T23:59:00+01:00", 5),
                 task("t2", 90, "2026-12-02T23:59:00+01:00", 4),
                 task("t3", 60, "2026-12-03T18:00:00+01:00", 4),
                 task("t4", 180, "2026-12-06T23:59:00+01:00", 3)]
        plan = solve(tasks, self.commitments, self.config, week_start=WEEK, engine="heuristic")
        self.assertEqual(plan.solver, "heuristic")
        self.assert_valid(plan, tasks, self.commitments, self.config)
        self.assertEqual(plan.dropped, [])
        self.assertEqual(len(plan.task_ids()), 4)

    def test_task_scheduled_before_deadline(self):
        tasks = [task("t1", 90, "2026-12-02T18:00:00+01:00", 5)]
        plan = solve(tasks, [], self.config, week_start=WEEK, engine="heuristic")
        item = plan.items[0]
        deadline = 2 * 1440 + clock_minutes("18:00")
        self.assertLessEqual(item.end, deadline)

    def test_overload_drops_tasks_with_reason(self):
        tasks = [task(f"t{index}", 240, "2026-12-04T23:59:00+01:00", 2 + index % 2)
                 for index in range(8)]
        plan = solve(tasks, [], SchedulingConfig(daily_cap_minutes=120, workers=1),
                     week_start=WEEK, engine="heuristic")
        self.assertGreater(len(plan.dropped), 0)
        for dropped in plan.dropped:
            self.assertIn(dropped.reason_code,
                          ("CAPACITY_DEFICIT", "NO_FREE_SLOT", "TASK_TOO_LONG", "DEADLINE_TOO_OLD"))
            self.assertTrue(dropped.detail)
        self.assertGreater(plan.diagnostics["demand_minutes"],
                           plan.diagnostics["available_minutes"])

    def test_long_task_is_split_into_bounded_chunks(self):
        tasks = [task("t1", 300, "2026-12-06T23:59:00+01:00", 4)]
        config = SchedulingConfig(daily_cap_minutes=300, max_chunks=2,
                                  min_chunk_minutes=30, max_chunk_minutes=120, workers=1)
        plan = solve(tasks, [], config, week_start=WEEK, engine="heuristic")
        chunks = [item for item in plan.items if item.task_id == "t1"]
        self.assertEqual(len(chunks), 2)
        self.assertEqual(sum(chunk.minutes for chunk in chunks), 300)

    def test_commitment_buffer_keeps_gap(self):
        tasks = [task("t1", 60, "2026-12-04T23:59:00+01:00", 4)]
        plan = solve(tasks, [commit("2026-11-30", "08:00", "10:00")], self.config,
                     week_start=WEEK, engine="heuristic")
        item = plan.items[0]
        self.assertGreaterEqual(item.start, at(0, "10:10"))

    def test_explanations_name_the_reason(self):
        tasks = [task("t1", 90, "2026-12-04T23:59:00+01:00", 5)]
        plan = solve(tasks, self.commitments, self.config, week_start=WEEK, engine="heuristic")
        facts = plan.explanations["t1"]
        self.assertEqual(facts[0]["kind"], "summary")
        self.assertIn("Scheduled for", facts[0]["text"])
        self.assertTrue(any(fact["kind"] == "deadline" for fact in facts))

    def test_deterministic_output(self):
        tasks = [task("t1", 120, "2026-12-04T23:59:00+01:00", 5),
                 task("t2", 90, "2026-12-02T23:59:00+01:00", 4)]
        first = solve(tasks, self.commitments, self.config, week_start=WEEK, engine="heuristic")
        second = solve(tasks, self.commitments, self.config, week_start=WEEK, engine="heuristic")
        self.assertEqual([(i.task_id, i.start, i.end) for i in first.items],
                         [(i.task_id, i.start, i.end) for i in second.items])
        self.assertEqual(first.objective, second.objective)

    def test_empty_tasks_still_returns_plan(self):
        plan = solve([], self.commitments, self.config, week_start=WEEK, engine="heuristic")
        self.assertEqual(plan.items, [])
        self.assertEqual(plan.dropped, [])
        self.assertEqual(plan.diagnostics["demand_minutes"], 0)

    def test_broken_cpsat_falls_back_in_auto_mode(self):
        tasks = [task("t1", 60, "2026-12-04T23:59:00+01:00", 4)]
        with patch("planner_core.scheduling.cpsat.available", return_value=True), \
                patch("planner_core.scheduling.cpsat.solve", side_effect=RuntimeError("boom")):
            plan = solve(tasks, [], self.config, week_start=WEEK, engine="auto")
        self.assertEqual(plan.solver, "heuristic")
        self.assertIn("CP-SAT 失败", plan.diagnostics["engine_note"])


class CpSatSchedulingTests(PlanInvariants):
    def setUp(self):
        if not available():
            self.skipTest("OR-Tools 未安装；CP-SAT 路径在安装后自动启用。")
        self.config = SchedulingConfig(daily_cap_minutes=240, workers=1, time_limit_seconds=5)
        self.commitments = [commit("2026-11-30", "08:00", "10:00")]

    def test_cpsat_is_feasible_and_no_worse_than_heuristic(self):
        tasks = [task("t1", 120, "2026-12-04T23:59:00+01:00", 5),
                 task("t2", 90, "2026-12-02T23:59:00+01:00", 4),
                 task("t3", 60, "2026-12-03T18:00:00+01:00", 4),
                 task("t4", 180, "2026-12-06T23:59:00+01:00", 3)]
        fast = solve(tasks, self.commitments, self.config, week_start=WEEK, engine="heuristic")
        exact = solve(tasks, self.commitments, self.config, week_start=WEEK, engine="cpsat")
        self.assertEqual(exact.solver, "cpsat")
        self.assert_valid(exact, tasks, self.commitments, self.config)
        self.assertGreaterEqual(exact.objective, fast.objective - 1)

    def test_cpsat_engine_reports_unavailable_when_missing(self):
        if available():
            self.skipTest("OR-Tools 已安装。")
        with self.assertRaises(cpsat.SolverUnavailable):
            solve([], [], self.config, week_start=WEEK, engine="cpsat")


if __name__ == "__main__":
    unittest.main()
