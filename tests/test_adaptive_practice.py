import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import adaptive_practice as practice


class PracticeTest(unittest.TestCase):
    def test_issue_reveal_replay_and_course_isolation(self):
        def course(key):
            return {"course_key": key, "slides": [{"points_stale": False, "points": [
                {"id": key[-1] * 10, "title": "同名知识点", "detail": key + " 的参考说明"}
            ]}]}

        with tempfile.TemporaryDirectory() as root, patch.object(
                practice.course_board, "build", return_value={"courses": [course("TEST1"), course("TEST2")]}):
            first = practice.start(root, None, "1" * 10)
            self.assertNotIn("answer", first)
            self.assertEqual(practice.start(root, None, "1" * 10)["id"], first["id"])
            with self.assertRaises(practice.PracticeError):
                practice.submit(root, first["id"], True)
            self.assertIn("TEST1", practice.reveal(root, first["id"])["answer"])
            result = practice.submit(root, first["id"], True)
            self.assertEqual(result["attempts"], 1)
            retry = practice.submit(root, first["id"], False)
            self.assertTrue(retry["duplicate"])
            self.assertTrue(retry["correct"])
            self.assertEqual(retry["attempts"], 1)
            new = practice.start(root, None, "1" * 10)
            self.assertNotEqual(new["id"], first["id"])
            self.assertEqual(new["profile"]["mastery"], result["mastery"])
            second = practice.start(root, None, "2" * 10)
            self.assertEqual(second["profile"]["attempts"], 0)
            practice.reveal(root, second["id"])
            self.assertFalse(practice.submit(root, second["id"], False)["correct"])


if __name__ == "__main__":
    unittest.main()
