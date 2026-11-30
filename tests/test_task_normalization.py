"""Offline regression tests for source normalization and the check CLI."""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from course_map import load_course_map, parse_course_map
from study_check import normalized_tasks, update
from task_normalization import TaskNormalizer, normalize_time

FIXTURES = Path(__file__).with_name("fixtures")
COURSE_MAP = FIXTURES / "course_map.md"


class TimeTests(unittest.TestCase):
    def test_known_formats_and_summer_offset(self):
        for value in ("Monday, 8 June 2037, 18:00", "Montag, 8. Juni 2037, 18:00",
                      "08.06.2037, 18:00", "2037-06-08 18:00:00", "2037-06-08T18:00:00+02:00"):
            with self.subTest(value=value):
                result = normalize_time(value)
                self.assertEqual(result["at"], "2037-06-08T16:00:00+00:00")
                self.assertEqual(result["raw"], value)
                self.assertIsNone(result["issue"])

    def test_relative_dates_use_publication_date(self):
        reference = date(2026, 11, 24)
        self.assertEqual(normalize_time("Next Monday at noon", reference=reference)["at"],
                         "2026-11-30T11:00:00+00:00")
        self.assertEqual(normalize_time("Tomorrow at 5 PM", reference=reference)["at"],
                         "2026-11-25T16:00:00+00:00")
        self.assertEqual(normalize_time("Tomorrow at 5 PM")["issue"], "missing_reference")

    def test_year_inference_and_ambiguity(self):
        result = normalize_time("January 2, 5 PM", reference=date(2026, 12, 30))
        self.assertEqual(result["at"], "2027-01-02T16:00:00+00:00")
        self.assertEqual(result["issue"], "year_inferred")
        self.assertEqual(normalize_time("January 2, 5 PM")["issue"], "missing_year")
        for value in ("03/04/2026", "End of this week", "31.02.2026", "2026-00-15"):
            with self.subTest(value=value):
                self.assertIsNone(normalize_time(value)["at"])
                self.assertIsNotNone(normalize_time(value)["issue"])

    def test_date_only_and_daylight_saving_transitions(self):
        date_only = normalize_time("30.11.2026")
        self.assertEqual((date_only["date"], date_only["at"], date_only["precision"]),
                         ("2026-11-30", None, "date"))
        self.assertEqual(normalize_time("2026-03-29 02:30")["issue"], "nonexistent_local_time")
        self.assertEqual(normalize_time("2026-10-25 02:30")["issue"], "ambiguous_local_time")
        self.assertEqual(normalize_time("2026-10-25T02:30:00+01:00")["at"], "2026-10-25T01:30:00+00:00")
        self.assertEqual(normalize_time("2026-10-25T02:30:00+02:00")["at"], "2026-10-25T00:30:00+00:00")


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("offline")))
        self.courses = load_course_map(COURSE_MAP)

    def test_aliases_are_scoped_and_original_title_survives(self):
        normalizer = TaskNormalizer(self.courses, task_type_aliases={"IMG0001": {"exercise": "assignment"}})
        record = {"source": "moodle", "title": "Exercise #０７"}
        mapped = normalizer.normalize(dict(record, course_id=900001))
        other = normalizer.normalize(dict(record, course_id=900002))
        self.assertEqual(mapped["title"], record["title"])
        self.assertEqual((mapped["title_key"], mapped["task_type"], mapped["task_number"]),
                         ("assignment 7", "assignment", 7))
        self.assertEqual(other["task_type"], "exercise")
        self.assertEqual(normalizer.normalize(dict(record, title="Mock Exam"))["task_type"], "practice_exam")

    def test_ambiguous_alias_and_conflicting_platform_id(self):
        normalizer = TaskNormalizer(self.courses, course_aliases={"IMG0001": ["Intro"], "IMG0002": ["Intro"]})
        record = {"source": "moodle", "title": "Assignment 7", "course": "Intro"}
        self.assertEqual(normalizer.normalize(record)["issues"]["course"], "ambiguous_course")
        self.assertEqual(normalizer.normalize(dict(record, course_id=900001))["course_key"], "IMG0001")
        conflict = normalizer.normalize(dict(record, course_id=900001, course_key="IMG0002"))
        self.assertIsNone(conflict["course_key"])
        self.assertEqual(conflict["issues"]["course"], "conflicting_course")

    def test_duplicate_course_codes_need_a_semester(self):
        courses = parse_course_map(
            COURSE_MAP.read_text(encoding="utf-8").replace("2030-31", "2032-33"), FIXTURES
        )
        normalizer = TaskNormalizer(self.courses + courses)
        record = {"source": "email", "title": "Assignment 7", "course_key": "IMG0001"}
        self.assertEqual(normalizer.normalize(record)["issues"]["course"], "ambiguous_course")
        semester = self.courses[0].semester
        self.assertEqual(normalizer.normalize(dict(record, semester=semester))["semester"], semester)

    def test_records_from_existing_check_state_are_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            update(root, [{"source": "moodle:900001", "ok": True, "items": [{
                "title": "Assignment #07", "course_key": "IMG0001", "kind": "assignment",
                "url": "https://www.moodle.tum.de/mod/assign/view.php?id=123",
                "raw_due": "30.11.2030, 23:59",
            }]}])
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            item, = normalized_tasks(root, map_path=COURSE_MAP)["items"]
            self.assertEqual(item["due_at"], "2030-11-30T22:59:00+00:00")
            self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()}, before)

    def test_tumonline_adapter_preserves_event_identity_and_status(self):
        result = normalized_tasks(None, map_path=COURSE_MAP, payload={"events": [{
            "id": "100", "title": "Example (IMG0001)", "module_code": "IMG0001",
            "exam": True, "cancelled": True, "start": "2030-11-30 13:00:00", "end": "2030-11-30 12:00:00",
        }]})
        item, = result["items"]
        self.assertEqual((item["source_id"], item["course_key"], item["task_type"]), ("100", "IMG0001", "exam"))
        self.assertTrue(item["cancelled"])
        self.assertEqual(item["issues"]["end"], "end_before_start")

    def test_cli_demo_keeps_all_observations_and_distinct_deadlines(self):
        result = subprocess.run([sys.executable, "-I", "-B", str(PROJECT / "study_check.py"), "normalize",
                                 "--map", str(COURSE_MAP),
                                 "--rules", str(FIXTURES / "normalization" / "rules.json"),
                                 "--input", str(FIXTURES / "normalization" / "tasks.json")],
                                check=True, capture_output=True, encoding="utf-8")
        email, moodle, announcement = json.loads(result.stdout)["items"]
        for item in (email, moodle, announcement):
            self.assertEqual((item["course_key"], item["title_key"], item["task_number"]),
                             ("IMG0001", "assignment 7", 7))
        self.assertEqual(email["due_at"], moodle["due_at"])
        self.assertEqual(announcement["due_at"], "2030-12-02T22:59:00+00:00")


if __name__ == "__main__":
    unittest.main()
