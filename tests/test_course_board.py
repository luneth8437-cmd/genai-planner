"""Offline tests for the course board (course_board.py). Run with the project's Python and -I.

Everything is fictional and lives in the system temp folder; nothing talks to Moodle or Artemis.
"""

import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1] / "src"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("course_board", ROOT / "course_board.py")
board = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = board
SPEC.loader.exec_module(board)

NOW = datetime(2030, 11, 10, 12, 0, tzinfo=timezone.utc)


def stamp(delta_days):
    return (NOW + timedelta(days=delta_days)).isoformat(timespec="seconds")


class BoardTest(unittest.TestCase):
    def setUp(self):
        saved_mkdir = os.mkdir
        with patch("tempfile._os.mkdir", side_effect=lambda path, mode=0o777, **kwargs:
                   saved_mkdir(path, 0o777, **kwargs)):
            self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.map_path = self.tmp / "课程对照表.md"
        shutil.copy(FIXTURES / "course_map.md", self.map_path)
        self.planner = self.tmp / "Planner"
        self.planner.mkdir()
        semester = self.tmp / "Semester 1 (WS 2030-31)"
        self.algo = semester / "IMG0001 Imaginary Algorithms" / "Official"
        self.business = semester / "IMG0003 Fictional Business" / "Official"
        self.items = {}
        self.add("IMG0001", self.algo / "Slides" / "IA01 - Lecture 1 - Basics.pdf", 30, -40)
        self.add("IMG0001", self.algo / "Slides" / "Lecture 1 - Supplement.pdf", 4, -39)
        self.add("IMG0001", self.algo / "Slides" / "Slide Set 2 – Sorting.pdf", 41, -2)
        self.add("IMG0001", self.algo / "Slides" / "course-notes.pdf", 200, -40)
        self.add("IMG0001", self.algo / "Slides" / "dataset.sql", None, -2)
        self.add("IMG0001", self.algo / "Exercises" / "Tutorial 01 - Exercise Sheet.pdf", 3, -30)
        self.add("IMG0001", self.algo / "Exercises" / "Tutorial Notes - Tutorial 1.pdf", 2, -28)
        self.add("IMG0001", self.algo / "Exercises" / "ia-sheet-02.pdf", 3, -1)
        self.add("IMG0001", self.algo / "Exams" / "Endterm 2029.pdf", 12, -40)
        self.add("IMG0001", self.algo / "Other" / "label [12345].md", None, -40)
        self.add("IMG0003", self.business / "Slides" / "Lecture S01 - Session 1.pdf", 20, -20)
        self.add("IMG0002", self.tmp / "Semester 1 (WS 2030-31)" / "IMG0002 Pretend Physics" / "Official"
                 / "Slides" / "Lecture 1.pdf", 10, -60)
        self.write_materials()
        sources = {
            "moodle:deadlines": [
                self.event("IMG0001", "Sheet 2 is due", "assignment", "https://www.moodle.tum.de/mod/assign/view.php?id=1", stamp(2)),
                self.event("IMG0001", "Old sheet", "assignment", "https://www.moodle.tum.de/mod/assign/view.php?id=2", stamp(-1)),
                self.event("IMG0003", "Task far away", "assignment", "https://www.moodle.tum.de/mod/assign/view.php?id=3", stamp(30)),
                self.event("IMG0002", "Finished course item", "assignment", "https://www.moodle.tum.de/mod/assign/view.php?id=4", stamp(3)),
                self.event("IMG0001", "Grade", "grade", "https://www.moodle.tum.de/grade/report/user/index.php?id=900001", stamp(1)),
            ],
            "artemis:901": [
                self.event("IMG0001", "H02E01 - Fictional Queue", "assignment", "https://artemis.tum.de/courses/901/exercises/77", stamp(5)),
                self.event("IMG0001", "L01E01 - Quiz", "quiz", "https://artemis.tum.de/courses/901/exercises/70", stamp(-20)),
                self.event("IMG0001", "Short Test Registration", "registration", "https://artemis.tum.de/courses/901/exercises/71", stamp(1)),
            ],
        }
        data = {"version": 1, "outbox": {}, "sent": {}, "thresholds": {},
                "sources": {name: {"items": items, "ok": True, "checked_at": stamp(0), "last_success": stamp(0), "error": None}
                            for name, items in sources.items()}}
        (self.planner / "检查记录.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        (self.planner / "Artemis练习.json").write_text(json.dumps(
            {"version": 1, "checks": {"901:70": {"at": stamp(-19), "title": "L01E01 - Quiz"}}}), encoding="utf-8")

    def add(self, key, path, pages, first_seen, identity=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"%PDF-1.4 fictional\n")
        number = len(self.items)
        self.items[f"id{number}"] = {"id": f"id{number}", "current": True, "course_key": key, "path": str(path),
                                     "identity": identity or json.dumps([1, number, "", path.name]),
                                     "page_count": pages, "first_seen": stamp(first_seen), "status": "pending"}

    def write_materials(self):
        (self.planner / "材料索引.json").write_text(json.dumps({"version": 1, "items": self.items, "sources": {}},
                                                               ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def event(key, title, kind, url, due):
        return {"title": title, "course_key": key, "kind": kind, "url": url, "due_at": due, "completed": None,
                "grade": None, "details": None, "raw_due": None, "merge_key": None}

    def build(self, **kwargs):
        return board.build(self.planner, self.map_path, now=kwargs.pop("now", NOW), **kwargs)

    def course(self, data, key):
        return next(c for c in data["courses"] if c["course_key"] == key)

    def files(self):
        return {str(p): p.read_bytes() for p in self.planner.rglob("*") if p.is_file()}

    # ------------------------------------------------------------ pure helpers

    def test_lecture_numbers_from_real_world_file_names(self):
        cases = {"ItI2627 L02 Control Structures-Students.pdf": 2, "FoP04 - OOP 1 - T04 OOP1.pdf": 4,
                 "Fop Slides5.pdf": 5, "Slide Set 3 – Binary Systems - lec03 2627.pdf": 3, "lec01 2627.pdf": 1,
                 "Tutorial Notes - Tutorial 3.pdf": 3, "ds26w_hn__2_cardinality_combinatorics_en_20261020-0934.pdf": 2,
                 "ds26w-hn-01.pdf": 1, "DB-L02-ER-ERE.pdf": 2, "DB_E01-Solution.pdf": 1, "2026 analysis chapter 4_1.pdf": 4,
                 "sheet 4.pdf": 4, "Lecture S01 - Intro_Guest_Lecture_Oct_2026.pdf": 1, "Lecture S05 - Zahra et al. (2009).pdf": 5,
                 "Exercise S02 - 1 Assess your knowledge.pdf": 2, "GenAI_Tutorial02.zip": 2, "Lectures 04  05 - LLM Agents.pdf": 4,
                 "lecture-notes.pdf": None, "CS-ErdToRel.pdf": None, "Grading_criteria.pdf": None}
        for name, number in cases.items():
            with self.subTest(name=name):
                self.assertEqual(board.lecture_number(name), number)

    # ------------------------------------------------------------ building

    def test_lectures_and_sheets_are_grouped_by_number(self):
        data = self.build()
        self.assertEqual(data["warnings"], [])
        algo = self.course(data, "IMG0001")
        self.assertEqual(algo["name"], "Imaginary Algorithms")  # no 规划设定.md: the English name
        self.assertEqual([r["label"] for r in algo["slides"]], ["Lecture 1", "Lecture 2", "course-notes"])
        self.assertEqual([f["name"] for f in algo["slides"][0]["files"]],
                         ["IA01 - Lecture 1 - Basics.pdf", "Lecture 1 - Supplement.pdf"])
        self.assertEqual([f["folder"] for f in algo["slides"][0]["files"]], [str(self.algo / "Slides")] * 2)
        self.assertEqual(algo["slides"][0]["id"], "m:IMG0001:slides:1")
        self.assertTrue(algo["slides"][2]["id"].startswith("m:IMG0001:f:"))
        sheets = [r for r in algo["exercises"] if r["kind"] == "sheet"]
        self.assertEqual([(r["label"], len(r["files"])) for r in sheets], [("Exercise 1", 2), ("Exercise 2", 1)])
        # Not a document, an old exam, or a Moodle text snapshot: "其他资料", snapshots hidden.
        self.assertEqual(sorted(f["name"] for f in algo["other"]), ["Endterm 2029.pdf", "dataset.sql"])
        self.assertEqual(algo["stats"], {"slides": {"done": 0, "total": 3}, "exercises": {"done": 1, "total": 4}, "new": 2,
                                         "points": {"known": 0, "fuzzy": 0, "unknown": 0, "unmarked": 0, "total": 0}})

    def test_new_flags_follow_first_seen(self):
        algo = self.course(self.build(), "IMG0001")
        self.assertEqual([r["new"] for r in algo["slides"]], [False, True, False])
        self.assertTrue(self.course(self.build(now=NOW + timedelta(days=10)), "IMG0001")["slides"][1]["new"] is False)

    def test_two_moodle_rows_of_one_folder_are_one_course_and_finished_courses_are_left_out(self):
        data = self.build()
        self.assertEqual([c["course_key"] for c in data["courses"]], ["IMG0001", "IMG0003"])
        self.assertEqual(self.course(data, "IMG0003")["moodle_ids"], [900003, 900004])

    def test_dates_upcoming_and_per_course(self):
        data = self.build()
        self.assertEqual([u["title"] for u in data["upcoming"]],
                         ["Short Test Registration", "Sheet 2 is due", "H02E01 - Fictional Queue"])
        algo = self.course(data, "IMG0001")
        self.assertEqual([d["title"] for d in algo["dates"]],
                         ["Short Test Registration", "Sheet 2 is due", "H02E01 - Fictional Queue"])
        self.assertEqual(self.course(data, "IMG0003")["dates"][0]["title"], "Task far away")
        self.assertIs(data["upcoming"][2]["done"], False)

    def test_tests_known_only_by_day_or_not_dated_yet_are_listed(self):
        path = self.planner / "检查记录.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = [
            dict(self.event("IMG0001", "Bonus Test 3", "exam", "https://www.moodle.tum.de/course/view.php?id=900001", None),
                 raw_due="2030-11-20（课程主页只写了日期）", merge_key="bt3"),
            dict(self.event("IMG0001", "Bonus Test 1", "exam", "https://www.moodle.tum.de/course/view.php?id=900001", None),
                 raw_due="2030-11-01（已经过去）", merge_key="bt1"),
            dict(self.event("IMG0001", "Short Test 2", "exam", "https://www.moodle.tum.de/course/view.php?id=900001", None),
                 raw_due="日期待公布", merge_key="st2"),
            dict(self.event("IMG0001", "Seat confirmed", "registration", "https://www.moodle.tum.de/course/view.php?id=900001", None),
                 raw_due="Registration editable until 2031-02-01", completed=True, merge_key="seat"),
            dict(self.event("IMG0001", "Scope note", "notice", "https://www.moodle.tum.de/course/view.php?id=900001", None),
                 merge_key="note"),
            dict(self.event("IMG0001", "Mid-term presentation", "project", "https://www.moodle.tum.de/course/view.php?id=900001", None),
                 raw_due="2030-11-04 那周（具体哪天待定）", merge_key="mid"),  # that week is still running on 11/10
            dict(self.event("IMG0001", "Assignment 1", "assignment", "https://www.moodle.tum.de/course/view.php?id=900001", None),
                 raw_due="2030-10-28 那周", merge_key="a1"),                   # over
            # The final exam: TUMonline gives the time, the forum only the day; shown once.
            dict(self.event("IMG0001", "Final exam", "exam", "https://campus.tum.de/tumonline/", "2031-02-17T13:00:00+01:00"),
                 merge_key="final-exact"),
            dict(self.event("IMG0001", "Final exam date", "exam", "https://www.moodle.tum.de/mod/forum/discuss.php?d=9", None),
                 raw_due="2031-02-17（时刻未公布）", merge_key="final-day"),
        ]
        data["sources"]["moodle:tests-900001"] = {"items": rows, "ok": True, "checked_at": stamp(0),
                                                  "last_success": stamp(0), "error": None}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        result = self.build()
        dates = self.course(result, "IMG0001")["dates"]
        shown = [(d["title"], d.get("due_at"), d.get("date_only"), d.get("undated", False)) for d in dates]
        self.assertIn(("Bonus Test 3", None, "2030-11-20", False), shown)
        self.assertIn(("Short Test 2", None, None, True), shown)
        mid = next(d for d in dates if d["title"] == "Mid-term presentation")
        self.assertEqual((mid["date_only"], mid.get("week_of")), ("2030-11-04", True))
        self.assertNotIn("Assignment 1", [d["title"] for d in dates])
        self.assertEqual(shown[-1][0], "Short Test 2")  # no date at all: listed last
        titles = [d["title"] for d in dates]
        for hidden in ("Bonus Test 1", "Seat confirmed", "Scope note", "Final exam date"):
            self.assertNotIn(hidden, titles)
        self.assertIn("Final exam", titles)
        self.assertIn("Bonus Test 3", [u["title"] for u in result["upcoming"]])  # 10 days ahead
        self.assertNotIn("Short Test 2", [u["title"] for u in result["upcoming"]])

    def test_two_assessments_on_one_day_are_both_shown(self):
        # Codex review 2026-11-27: an oral exam with a time hid the written exam of that day.
        path = self.planner / "检查记录.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = [
            dict(self.event("IMG0001", "Oral exam", "exam", "https://campus.tum.de/tumonline/", "2031-02-17T13:00:00+01:00"),
                 merge_key="oral"),
            dict(self.event("IMG0001", "Written exam", "exam", "https://www.moodle.tum.de/mod/forum/discuss.php?d=9", None),
                 raw_due="2031-02-17（时刻未公布）", merge_key="written"),
        ]
        data["sources"]["moodle:tests-900001"] = {"items": rows, "ok": True, "checked_at": stamp(0),
                                                  "last_success": stamp(0), "error": None}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        titles = [d["title"] for d in self.course(self.build(), "IMG0001")["dates"]]
        self.assertIn("Oral exam", titles)
        self.assertIn("Written exam", titles)

    def test_an_old_version_still_marked_current_does_not_hide_the_new_one(self):
        folder = self.tmp / "Stale"
        folder.mkdir()
        slide = folder / "chapter 5.pdf"
        slide.write_bytes(b"revised chapter")
        sha = hashlib.sha256(slide.read_bytes()).hexdigest()
        item = {"current": True, "path": str(slide), "course_key": "IMG0001"}
        # Different size, and (re-review 2026-11-27) the same size with different content.
        for old in (dict(item, size=3, sha256="0" * 64), dict(item, size=slide.stat().st_size, sha256="0" * 64)):
            index = {"version": 1, "items": {"old": old, "new": dict(item, size=slide.stat().st_size, sha256=sha)}}
            (folder / board.MATERIALS_FILE).write_text(json.dumps(index), encoding="utf-8")
            self.assertEqual([i["sha256"] for i in board._materials(folder, [])], [sha])

    def test_title_marks_tell_assessments_apart(self):
        marks = lambda t, course="数学分析": board._title_marks({"title": t, "course_key": "INHN0014", "course": course})
        self.assertTrue(board._same_event(marks("数学分析期末考试日期"), marks("INHN0014期末考试")))
        self.assertTrue(board._same_event(marks("Short Test 1", "离散结构"), marks("离散结构Short Test1", "离散结构")))
        self.assertTrue(board._same_event(marks("Bonus Test 3"), marks("Bonus Test 3（已确认12:15，C.0.50）")))
        self.assertFalse(board._same_event(marks("Final exam resit"), marks("Final exam")))  # re-review 2026-11-27
        self.assertFalse(board._same_event(marks("笔试"), marks("口试")))
        self.assertFalse(board._same_event(marks("Exam"), marks("Oral exam")))  # nothing to compare: keep both

    def test_artemis_exercises_come_from_the_check_record_with_the_users_ticks(self):
        rows = [r for r in self.course(self.build(), "IMG0001")["exercises"] if r["kind"] == "artemis"]
        self.assertEqual([(r["id"], r["label"], r["done"]) for r in rows],
                         [("a:901:70", "L01E01 - Quiz", True), ("a:901:77", "H02E01 - Fictional Queue", False)])

    def test_building_writes_nothing(self):
        before = self.files()
        self.build()
        self.assertEqual(before, self.files())

    def test_unreadable_sources_become_warnings(self):
        (self.planner / "检查记录.json").write_text("{broken", encoding="utf-8")
        (self.planner / "材料索引.json").write_text("{broken", encoding="utf-8")
        data = self.build()
        self.assertEqual(len(data["warnings"]), 2)
        self.assertEqual(self.course(data, "IMG0001")["slides"], [])

    # ------------------------------------------------------------ marks

    def test_marks_are_saved_and_survive_a_new_file_in_the_same_lecture(self):
        result = board.set_mark(self.planner, self.map_path, "m:IMG0001:slides:2", True, now=NOW)
        self.assertEqual(result, {"item": "m:IMG0001:slides:2", "done": True, "at": NOW.isoformat(timespec="seconds")})
        stored = json.loads((self.planner / board.MARKS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(stored["marks"]["m:IMG0001:slides:2"]["state"], "done")
        row = self.course(self.build(), "IMG0001")["slides"][1]
        self.assertEqual((row["done"], row["new"], row["changed_since_done"]), (True, False, False))
        # The teacher uploads a corrected version under a new name: still lecture 2, the tick stays.
        self.add("IMG0001", self.algo / "Slides" / "Slide Set 2 – Sorting (corrected).pdf", 42, 1)
        self.write_materials()
        row = self.course(self.build(now=NOW + timedelta(days=2)), "IMG0001")["slides"][1]
        self.assertEqual((row["done"], row["changed_since_done"], len(row["files"])), (True, True, 2))
        board.set_mark(self.planner, self.map_path, "m:IMG0001:slides:2", False, now=NOW)
        self.assertEqual(json.loads((self.planner / board.MARKS_FILE).read_text(encoding="utf-8"))["marks"], {})

    def test_only_items_on_the_board_can_be_marked(self):
        for item in ("m:IMG0001:slides:9", "x:IMG0002:slides:1", "m:IMG0001:other", "../x", 7, None):
            with self.subTest(item=item), self.assertRaises(board.BoardError):
                board.set_mark(self.planner, self.map_path, item, True, now=NOW)
        with self.assertRaises(board.BoardError):
            board.set_mark(self.planner, self.map_path, "m:IMG0001:slides:1", "yes", now=NOW)
        self.assertFalse((self.planner / board.MARKS_FILE).exists())

    def test_artemis_ticks_are_written_to_the_artemis_file(self):
        result = board.set_mark(self.planner, self.map_path, "a:901:77", True, now=NOW)
        self.assertTrue(result["done"])
        checks = json.loads((self.planner / "Artemis练习.json").read_text(encoding="utf-8"))["checks"]
        self.assertEqual(checks["901:77"]["title"], "H02E01 - Fictional Queue")
        self.assertFalse((self.planner / board.MARKS_FILE).exists())
        self.assertFalse(board.set_mark(self.planner, self.map_path, "a:901:70", False, now=NOW)["done"])

    # ------------------------------------------------------------ knowledge points

    def material_of(self, name):
        return next(i["id"] for i in self.items.values() if i["path"].endswith(name))

    def test_points_are_coarse_checked_and_shown_on_the_lecture(self):
        item, material = "m:IMG0001:slides:2", self.material_of("Slide Set 2 – Sorting.pdf")
        bad = [
            ([{"title": f"Topic {n}"} for n in range(5)], "最多 4 个"),
            ([{"title": "这是一个非常非常非常非常长的知识点名称超过二十个字"}], "1–20"),
            ([{"title": "Sorting", "pages": [3, 50]}], "页数以内"),
            ([{"title": "Sorting"}, {"title": " sorting "}], "重复"),
            ([{"title": "Sorting", "level": "hard"}], "只能有"),
        ]
        for data, message in bad:
            with self.subTest(data=data), self.assertRaisesRegex(board.BoardError, message):
                board.set_points(self.planner, self.map_path, item, material, data, now=NOW)
        with self.assertRaises(board.BoardError):  # a file of another lecture
            board.set_points(self.planner, self.map_path, item, self.material_of("Lecture 1 - Supplement.pdf"), [], now=NOW)
        with self.assertRaises(board.BoardError):  # sheets have no knowledge points
            board.set_points(self.planner, self.map_path, "x:IMG0001:sheet:1",
                             self.material_of("Tutorial 01 - Exercise Sheet.pdf"), [], now=NOW)
        self.assertFalse((self.planner / board.POINTS_FILE).exists())

        board.set_points(self.planner, self.map_path, item, material,
                         [{"title": "比较排序", "pages": [3, 20], "detail": "插入、归并、快速排序"},
                          {"title": "复杂度下界", "pages": [21, 41]}], now=NOW)
        algo = self.course(self.build(), "IMG0001")
        row = algo["slides"][1]
        self.assertEqual([(p["title"], p["pages"], p["state"]) for p in row["points"]],
                         [("比较排序", [3, 20], None), ("复杂度下界", [21, 41], None)])
        self.assertFalse(row["points_stale"])
        self.assertIsNone(algo["slides"][0]["points"])  # not written yet: "知识点待整理"
        self.assertEqual(algo["stats"]["points"], {"known": 0, "fuzzy": 0, "unknown": 0, "unmarked": 2, "total": 2})
        todo = board.points_todo(self.planner, self.map_path, now=NOW)
        self.assertEqual([t["item"] for t in todo if t["course_key"] == "IMG0001"], ["m:IMG0001:slides:1", algo["slides"][2]["id"]])

    def test_point_marks_survive_a_rewrite_and_a_new_file_marks_points_stale(self):
        item, material = "m:IMG0001:slides:2", self.material_of("Slide Set 2 – Sorting.pdf")
        stored = board.set_points(self.planner, self.map_path, item, material,
                                  [{"title": "比较排序"}, {"title": "复杂度下界"}], now=NOW)
        first = stored["points"][0]["id"]
        self.assertEqual(board.set_point_mark(self.planner, first, "fuzzy", now=NOW)["state"], "fuzzy")
        with self.assertRaises(board.BoardError):
            board.set_point_mark(self.planner, first, "sometimes", now=NOW)
        with self.assertRaises(board.BoardError):
            board.set_point_mark(self.planner, "0123456789", "known", now=NOW)
        # Rewritten with one more point: the same name keeps its id and the user's mark.
        board.set_points(self.planner, self.map_path, item, material,
                         [{"title": "比较排序", "pages": [1, 20]}, {"title": "复杂度下界"}, {"title": "计数排序"}], now=NOW)
        row = self.course(self.build(), "IMG0001")["slides"][1]
        self.assertEqual([p["state"] for p in row["points"]], ["fuzzy", None, None])
        self.add("IMG0001", self.algo / "Slides" / "Slide Set 2 – Sorting (corrected).pdf", 42, 1)
        self.write_materials()
        later = NOW + timedelta(days=2)
        self.assertTrue(self.course(self.build(now=later), "IMG0001")["slides"][1]["points_stale"])
        self.assertIn(item, [t["item"] for t in board.points_todo(self.planner, self.map_path, now=later)])
        board.set_point_mark(self.planner, first, None, now=NOW)
        marks = json.loads((self.planner / board.MARKS_FILE).read_text(encoding="utf-8"))["marks"]
        self.assertNotIn("p:" + first, marks)

    def test_points_command_line(self):
        data = self.tmp / "points.json"
        data.write_text(json.dumps([{"title": "比较排序", "pages": [1, 10]}]), encoding="utf-8")
        material = self.material_of("Slide Set 2 – Sorting.pdf")
        with patch("sys.stdout.reconfigure", create=True), patch("builtins.print") as printed:
            code = board.main(["set", "--item", "m:IMG0001:slides:2", "--material", material, "--data", str(data)],
                              root=self.planner, map_path=self.map_path)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(printed.call_args[0][0])["points"][0]["title"], "比较排序")
        data.write_text("[{\"title\": \"x\", \"pages\": [9, 1]}]", encoding="utf-8")
        with patch("sys.stdout.reconfigure", create=True), patch("builtins.print") as printed:
            code = board.main(["set", "--item", "m:IMG0001:slides:2", "--material", material, "--data", str(data)],
                              root=self.planner, map_path=self.map_path)
        self.assertEqual(code, 1)
        self.assertIn("error", json.loads(printed.call_args[0][0]))

    def test_a_damaged_points_file_is_never_overwritten(self):
        path = self.planner / board.POINTS_FILE
        path.write_text("{broken", encoding="utf-8")
        self.assertTrue(any("知识点.json" in w for w in self.build()["warnings"]))
        with self.assertRaises(board.BoardError):
            board.set_points(self.planner, self.map_path, "m:IMG0001:slides:2",
                             self.material_of("Slide Set 2 – Sorting.pdf"), [{"title": "x"}], now=NOW)
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")

    def test_a_damaged_marks_file_is_never_overwritten(self):
        path = self.planner / board.MARKS_FILE
        path.write_text('{"version": 9, "marks": {}}', encoding="utf-8")
        data = self.build()
        self.assertTrue(any("board progress format" in w for w in data["warnings"]))
        with self.assertRaises(board.BoardError):
            board.set_mark(self.planner, self.map_path, "m:IMG0001:slides:1", True, now=NOW)
        self.assertEqual(path.read_text(encoding="utf-8"), '{"version": 9, "marks": {}}')


if __name__ == "__main__":
    unittest.main()
