"""smart_plan 后端（网页接口的计算函数）的离线测试，不需要 starlette。"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import smart_plan


class SmartPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.planner = self.tmp / "Planner"

    def test_demo_report_and_week_normalisation(self):
        report = smart_plan.build(self.planner, week="2026-12-03", mode="demo")
        self.assertEqual(report["mode"], "demo")
        self.assertEqual(report["week_start"], "2026-11-30")
        self.assertEqual(report["week_end"], "2026-12-06")
        self.assertTrue(report["plan"]["items"])

    def test_invalid_week_and_mode(self):
        with self.assertRaises(smart_plan.SmartPlanError):
            smart_plan.build(self.planner, week="03.12.2026", mode="demo")
        with self.assertRaises(smart_plan.SmartPlanError):
            smart_plan.build(self.planner, week="2026-02-30", mode="demo")
        with self.assertRaises(smart_plan.SmartPlanError):
            smart_plan.build(self.planner, mode="nonsense")

    def test_live_mode_with_empty_planner_returns_empty_plan(self):
        report = smart_plan.build(self.planner, week="2026-11-30", mode="live")
        self.assertEqual(report["mode"], "live")
        self.assertEqual(report["plan"]["items"], [])


if __name__ == "__main__":
    unittest.main()
