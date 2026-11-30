"""Offline checks for incremental course-mail imports."""
import base64
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import course_map
import gmail_sync as gmail
import mail_sync
import study_check as check

MAP = Path(__file__).with_name("fixtures") / "course_map.md"
NOW = datetime.fromisoformat("2030-12-29T16:00:00+00:00")
EXACT = "0000000000000001"
AMBIGUOUS = "0000000000000002"
INFERRED = "0000000000000003"
SKIPPED = "0000000000000004"


class FakeMail:
    provider = "gmail"
    account_key = "1234567890abcdef1234"

    def __init__(self):
        self.messages = {
            EXACT: ("IMG0001 Assignment 7", "The deadline has been extended to 2031-01-04 23:59.", NOW),
            AMBIGUOUS: ("IMG0001 Assignment 8", "Due: 03/04/2031", NOW),
            INFERRED: ("IMG0001 Assignment 9", "Deadline: January 7, 11:59 PM", NOW),
            SKIPPED: ("Other course Assignment 7", "Due: 2031-01-04 23:59", NOW),
        }
        self.fetched = []
        self.fail = False

    def ids(self, since):
        yield from self.messages
        if self.fail:
            raise gmail.GmailError("test paging failed")

    def message(self, message_id):
        self.fetched.append(message_id)
        return (*self.messages[message_id], "https://mail.google.com/mail/#all/" + EXACT)


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.mail = FakeMail()
        self.courses = course_map.load_course_map(MAP)

    def collect(self):
        return mail_sync.collect(self.root, self.mail, self.courses, now=NOW)

    def test_import_keeps_sources_and_routes_uncertainty(self):
        moodle = {"title": "Assignment 7", "course_key": "IMG0001", "kind": "assignment",
                  "url": "https://www.moodle.tum.de/mod/assign/view.php?id=123",
                  "due_at": "2031-01-03T22:59:00+00:00"}
        check.update(self.root, [{"source": "moodle:900001", "ok": True, "items": [moodle]}], now=NOW)
        self.assertEqual(self.collect()["imported"], 3)
        second = self.collect()
        self.assertEqual(second["imported"], 0)
        self.assertEqual(self.mail.fetched, [EXACT, AMBIGUOUS, INFERRED, SKIPPED])
        items = {item["source_id"]: item for item in check.tracked_dates(self.root, map_path=MAP)["items"]}
        self.assertEqual(items[AMBIGUOUS]["url"], "https://mail.google.com/mail/#all/" + EXACT)
        self.assertTrue(items[EXACT]["moodle_match"]["different"])
        self.assertEqual(items[EXACT]["moodle_match"]["due_at"], moodle["due_at"])
        self.assertEqual(items[AMBIGUOUS]["date_review"]["candidates"], ["2031-04-03", "2031-03-04"])
        review = items[INFERRED]["date_review"]
        self.assertIsNone(items[INFERRED]["due_at"])
        self.assertEqual(review["candidates"], ["2031-01-07"])
        check.confirm_normalized_date(self.root, review["id"], review["candidates"][0], 0, map_path=MAP)
        updated = next(item for item in check.tracked_dates(self.root, map_path=MAP)["items"]
                       if item["source_id"] == INFERRED)
        self.assertEqual(updated["due_at"], "2031-01-07T22:59:00+00:00")
        self.assertFalse(updated["requires_review"])

    def test_failed_batch_preserves_prior_rows_and_retries_unseen_messages(self):
        self.assertTrue(self.collect()["ok"])
        new = "0000000000000005"
        self.mail.messages[new] = ("IMG0001 Assignment 10", "Due: 2031-01-09 23:59", NOW)
        self.mail.fail = True
        self.assertFalse(self.collect()["ok"])
        self.assertEqual(len(check.tracked_dates(self.root, map_path=MAP)["items"]), 3)
        self.mail.fail = False
        self.assertEqual(self.collect()["imported"], 1)
        self.assertEqual(self.mail.fetched.count(new), 2)

    def test_plain_body_ignores_attached_messages(self):
        body = {"mimeType": "text/plain", "body": {"data": base64.urlsafe_b64encode(b"Due: tomorrow").decode()}}
        nested = {"mimeType": "multipart/mixed", "parts": [
            dict(body, filename="file.txt"), {"mimeType": "text/html"}, body]}
        self.assertEqual(gmail.plain_body(nested), "Due: tomorrow")

    def test_skip_ambiguous_course_and_quoted_dates(self):
        names = mail_sync.course_names(self.courses)
        row = mail_sync.extract("IMG0001 IMG0003 Assignment 7", "Due: 2031-01-04 23:59",
                           NOW, EXACT, names, check.planner.berlin_now, source_url=None)
        self.assertIsNone(row)
        row = mail_sync.extract("IMG0001 Assignment 7", "See below.\n> Due: 2031-01-04 23:59",
                           NOW, EXACT, names, check.planner.berlin_now, source_url=None)
        self.assertIsNone(row)


if __name__ == "__main__":
    unittest.main()
