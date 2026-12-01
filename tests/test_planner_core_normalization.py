"""planner_core 归一化/去重的离线测试。"""

import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from planner_core.core.model import Observation
from planner_core.normalization import align, similarity, summarize


def observation(**changes):
    base = dict(source="moodle:assign-1", source_id="1", title="Assignment 3: Graph search",
                course_key="INHN0002", course="Fundamentals of Programming", semester="2026WS",
                task_type="assignment", task_number=3, due_at="2026-12-04T23:59:00+01:00",
                due_precision="datetime", published_at="2026-11-20T09:00:00+01:00",
                confirmed_by="official")
    base.update(changes)
    return Observation(**base)


class NormalizationTests(unittest.TestCase):
    def test_duplicate_sources_merge_into_one_task(self):
        tasks = align([
            observation(),
            observation(source="artemis:exercise-9", source_id="9",
                        title="Exercise 3 - Graph search", task_type="exercise",
                        due_at=None, due_date="2026-12-04", due_precision="date"),
            observation(source="gmail:watch-1", source_id="1",
                        title="Graph search assignment deadline", task_type="assignment",
                        due_at="2026-12-05T23:59:00+01:00", confirmed_by="tutor"),
        ])
        self.assertEqual(len(tasks), 1)
        task = tasks[0]
        self.assertEqual(task.task_type, "assignment")
        self.assertEqual(task.due_at, "2026-12-04T23:59:00+01:00")
        self.assertEqual(task.course_key, "INHN0002")
        self.assertEqual(len(task.observation_ids), 3)
        codes = {issue["code"] for issue in task.issues}
        self.assertIn("E_N_DUE_CONFLICT", codes)
        self.assertEqual(task.field_choice["due"]["source"], "moodle:assign-1")
        # 低可信来源的日期不一致只记录，不强制人工确认
        self.assertNotIn("E_N_DUE_CONFLICT",
                         {issue["code"] for issue in task.issues if issue["review"]})
        self.assertFalse(task.requires_review)

    def test_same_number_across_type_family_merges(self):
        tasks = align([
            observation(title="Assignment 3: Graph search and BFS"),
            observation(source="artemis:exercise-9", source_id="9",
                        title="Exercise 3 – Graph search", task_type="exercise",
                        due_at="2026-12-04T23:59:00+01:00"),
        ])
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].task_number, 3)

    def test_different_numbers_do_not_merge(self):
        tasks = align([
            observation(title="Assignment 3: Graph search"),
            observation(source="moodle:assign-2", source_id="2",
                        title="Assignment 4: Graph search", task_number=4,
                        due_at="2026-12-11T23:59:00+01:00"),
        ])
        self.assertEqual(len(tasks), 2)

    def test_different_courses_never_merge_even_with_same_title(self):
        tasks = align([
            observation(),
            observation(source="moodle:assign-7", source_id="7", course_key="INHN0003",
                        course="Discrete Structures", title="Assignment 3: Graph search"),
        ])
        self.assertEqual(len(tasks), 2)

    def test_missing_course_requires_review_and_keeps_task(self):
        tasks = align([observation(source="gmail:watch-9", source_id="9", course_key=None,
                                   course=None, title="Guest lecture report",
                                   task_type="assignment", task_number=None)])
        self.assertEqual(len(tasks), 1)
        self.assertTrue(tasks[0].requires_review)
        self.assertIn("E_N_MISSING_COURSE", {issue["code"] for issue in tasks[0].issues})

    def test_official_cancellation_wins(self):
        tasks = align([observation(title="Quiz 2", task_type="quiz", task_number=2,
                                   due_at="2026-12-03T18:00:00+01:00"),
                       observation(source="moodle:forum-5", source_id="5", title="Quiz 2 cancelled",
                                   task_type="quiz", task_number=2, cancelled=True,
                                   due_at="2026-12-03T18:00:00+01:00")])
        self.assertEqual(len(tasks), 1)
        self.assertTrue(tasks[0].cancelled)

    def test_empty_input(self):
        self.assertEqual(align([]), [])
        self.assertEqual(summarize([], [])["tasks"], 0)

    def test_similarity_and_title_key(self):
        self.assertGreater(similarity("Assignment 3: Graph search", "Exercise 3 - Graph search"), 0.8)
        self.assertLess(similarity("Assignment 3: Graph search", "Final exam"), 0.5)

    def test_invalid_observation_rejected(self):
        with self.assertRaises(ValueError):
            Observation(source="", title="x")
        with self.assertRaises(ValueError):
            observation(confidence=2.0)


if __name__ == "__main__":
    unittest.main()
