"""planner_core 闭环 pipeline 的离线测试（演示模式，不读个人数据）。"""

import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from planner_core.pipeline import PlannerPipeline

WEEK = "2026-11-30"
NOW = datetime(2026, 11, 30, 12, 0)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def report(self, mode="demo", week=WEEK):
        pipeline = PlannerPipeline(self.tmp)
        return pipeline.run(week_start=week, today=NOW, mode=mode)

    def test_demo_report_covers_all_five_modules(self):
        report = self.report()
        self.assertEqual(report["mode"], "demo")
        self.assertEqual(report["week_start"], WEEK)
        self.assertGreater(report["sources"]["observations"], 0)
        self.assertGreater(report["normalization"]["tasks"], 0)
        self.assertGreater(len(report["profile"]["courses"]), 0)
        self.assertGreater(len(report["plan"]["items"]), 0)
        self.assertGreater(len(report["conflicts"]["conflicts"]), 0)
        self.assertGreaterEqual(report["summary"]["scheduled_tasks"], 1)
        # 每一段都能对应到一个任务
        task_ids = {task["task_id"] for task in report["tasks"]}
        for item in report["plan"]["items"]:
            self.assertIn(item["task_id"], task_ids)
            self.assertIn(item["task_id"], report["plan"]["explanations"])

    def test_report_is_json_serializable(self):
        text = json.dumps(self.report(), ensure_ascii=False, allow_nan=False)
        self.assertIn("week_start", text)

    def test_held_tasks_never_enter_the_plan(self):
        report = self.report()
        held = {task["task_id"] for task in report["held_tasks"]}
        planned = {item["task_id"] for item in report["plan"]["items"]}
        self.assertTrue(held)
        self.assertFalse(held & planned)

    def test_review_tasks_only_for_courses_with_exams(self):
        report = self.report()
        exam_courses = {task["course_key"] for task in report["tasks"]
                        if task["task_type"] == "exam"}
        review_tasks = [task for task in report["tasks"] if task["task_type"] == "review"]
        self.assertTrue(review_tasks)
        self.assertTrue(all(task["course_key"] in exam_courses for task in review_tasks))

    def test_repeated_runs_with_same_clock_are_deterministic(self):
        first = self.report()
        second = self.report()
        self.assertEqual([(item["task_id"], item["start"], item["end"]) for item in first["plan"]["items"]],
                         [(item["task_id"], item["start"], item["end"]) for item in second["plan"]["items"]])
        self.assertEqual(first["plan"]["objective"], second["plan"]["objective"])

    def test_week_is_normalised_to_monday(self):
        report = self.report(week="2026-12-03")
        self.assertEqual(report["week_start"], WEEK)

    def test_live_mode_without_records_is_empty_not_demo(self):
        report = self.report(mode="live")
        self.assertEqual(report["mode"], "live")
        self.assertEqual(report["plan"]["items"], [])
        self.assertEqual(report["profile"]["courses"], [])
        self.assertEqual(report["tasks"], [])

    def test_demo_week_navigation_keeps_dates_inside_week(self):
        report = self.report(week="2026-12-07")
        self.assertEqual(report["week_start"], "2026-12-07")
        for item in report["plan"]["items"]:
            self.assertGreaterEqual(item["date"], "2026-12-07")
            self.assertLessEqual(item["date"], "2026-12-13")

    def test_invalid_mode_rejected(self):
        with self.assertRaises(ValueError):
            self.report(mode="guess")


if __name__ == "__main__":
    unittest.main()
