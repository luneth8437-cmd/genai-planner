"""Exercise the actual preview data through the offline web routes."""

import importlib.util
import runpy
import unittest
from pathlib import Path

preview = runpy.run_path(str(Path(__file__).with_name("preview_offline.py")))


class PreviewTest(unittest.TestCase):
    def setUp(self):
        case = preview["fixture"].WebTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        preview["board_demo"](case)
        self.case = case

    def test_preview_supports_practice_to_keyword_search(self):
        status, board = self.case.get("/api/board")
        self.assertEqual(status, 200)
        course = next(c for c in board["courses"] if c["course_key"] == "IMG0001")
        point = course["slides"][0]["points"][0]
        self.assertEqual(point["title"], "Propositions and truth tables")
        status, attempt = self.case.post("/api/practice/start", {"point": point["id"]})
        self.assertEqual(status, 200, attempt)
        self.assertEqual(self.case.post("/api/practice/reveal", {"id": attempt["id"]})[0], 200)
        status, score = self.case.post("/api/practice/submit", {"id": attempt["id"], "correct": True})
        self.assertEqual((status, score["attempts"]), (200, 1))
        status, report = self.case.post("/api/retrieval/rebuild", {"confirm": True})
        self.assertEqual(status, 200, report)
        status, hits = self.case.post("/api/retrieval/search", {"course": attempt["course"], "query": attempt["title"]})
        self.assertEqual(status, 200)
        self.assertEqual(hits["results"][0]["file"], "Review Notes.md")
        self.assertEqual(self.case.calls, [])

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "optional PDF reader")
    def test_preview_indexes_a_real_pdf_page(self):
        status, report = self.case.post("/api/retrieval/rebuild", {"confirm": True})
        self.assertEqual((status, report["skipped"]), (200, []))
        status, hits = self.case.post("/api/retrieval/search", {"course": "IMG0001", "query": "assignment of values"})
        self.assertEqual(status, 200)
        self.assertEqual((hits["results"][0]["file"], hits["results"][0]["page"]),
                         ("IA01 - Lecture 1 - Basics.pdf", 3))


if __name__ == "__main__":
    unittest.main()
