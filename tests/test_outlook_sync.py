"""Offline tests for Outlook authorization, pagination and deadline review."""
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import course_map
import mail_sync
import outlook_sync as outlook
import study_check as check

MAP = Path(__file__).with_name("fixtures") / "course_map.md"
NOW = datetime.fromisoformat("2030-11-24T15:00:00+00:00")
CLIENT_ID = "00000000-0000-0000-0000-000000000001"


def response(data, status=200):
    result = Mock(status_code=status)
    result.json.return_value = data
    return result


class OutlookTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.entries = course_map.load_course_map(MAP)
        self.session = Mock()
        self.client = outlook.Outlook({"tenant": "common", "folder": "TUM-Planner",
                                      "client_id": CLIENT_ID, "refresh_token": "synthetic"},
                                     session=self.session)
        self.session.post.return_value = response({"scope": "Mail.Read", "access_token": "synthetic-auth"})

    def test_imports_paged_folder_and_only_reads_new_messages(self):
        graph = outlook.GRAPH
        folder_page = graph + "/me/mailFolders?$skip=1"
        message_page = graph + "/me/mailFolders/demo-folder/messages?$skip=1"
        message = {"subject": "IMG0001 Assignment 7", "sentDateTime": NOW.isoformat(),
                   "uniqueBody": {"contentType": "text", "content": "Deadline: 03/04/2031"},
                   "webLink": "https://outlook.office.com/owa/?ItemID=DemoABC%3D&exvsurl=1&ignored=value"}

        def api(url, **kwargs):
            self.assertEqual(kwargs["headers"]["Prefer"],
                             'IdType="ImmutableId", outlook.body-content-type="text"')
            self.assertFalse(kwargs["allow_redirects"])
            if url == graph + "/me/mailFolders/inbox":
                return response({"id": "demo-inbox"})
            if url == graph + "/me/mailFolders":
                return response({"value": [{"id": "other", "displayName": "Other"}], "@odata.nextLink": folder_page})
            if url == folder_page:
                return response({"value": [{"id": "demo-folder", "displayName": "TUM-Planner"}]})
            if url == graph + "/me/mailFolders/demo-folder/messages":
                self.assertIn("receivedDateTime ge", kwargs["params"]["$filter"])
                return response({"value": [], "@odata.nextLink": message_page})
            if url == message_page:
                self.assertEqual(kwargs["params"], {})
                return response({"value": [{"id": "example/id+"}]})
            if url == graph + "/me/messages/example%2Fid%2B":
                return response(message)
            raise AssertionError(url)
        self.session.get.side_effect = api

        result = mail_sync.collect(self.root, self.client, self.entries, now=NOW)
        self.assertEqual((result["source"], result["imported"]), ("outlook", 1))
        repeated = mail_sync.collect(self.root, self.client, self.entries, now=NOW)
        self.assertEqual(repeated["imported"], 0)
        calls = self.session.get.call_args_list
        self.assertEqual(sum("/me/messages/" in call.args[0] for call in calls), 1)
        self.assertEqual(self.session.post.call_count, 1)

        tracked = check.tracked_dates(self.root, map_path=MAP)
        self.assertEqual(tracked["sources"][0]["name"], "Outlook")
        item, = tracked["items"]
        self.assertEqual(item["url"], "https://outlook.office.com/owa/?ItemID=DemoABC%3D&exvsurl=1&viewmodel=ReadMessageItem")
        self.assertEqual(item["date_review"]["candidates"], ["2031-04-03", "2031-03-04"])
        check.confirm_normalized_date(self.root, item["date_review"]["id"], "2031-04-03", 0, map_path=MAP)
        item, = check.tracked_dates(self.root, map_path=MAP)["items"]
        self.assertFalse(item["requires_review"])
        self.assertEqual(item["times"]["due"]["date"], "2031-04-03")

    def test_blocks_untrusted_pagination_and_mail_links(self):
        with self.assertRaises(mail_sync.MailSyncError):
            self.client._get("https://graph.microsoft.com.example.invalid/v1.0")
        self.session.get.assert_not_called()
        for link in ("https://example.invalid/owa/?ItemID=Example",
                     "https://outlook.live.com/mail/0/inbox/id/../../example",
                     "https://outlook.office.com/owa/?ItemID=https%3A%2F%2Fexample.invalid"):
            with self.subTest(link=link), self.assertRaises(ValueError):
                check.url(link, "outlook:watch-test")
        self.assertEqual(check.url("https://outlook.live.com/mail/0/inbox/id/ABC%3D", "outlook:watch-test"),
                         "https://outlook.live.com/mail/0/inbox/id/ABC%3D")

    def test_missing_outlook_config_does_not_stop_gmail_or_moodle(self):
        with patch("tum_moodle_auto.TumMcpServer"), patch("study_check.collect", return_value={"ok": True}), \
                patch("outlook_sync.Outlook.configured", side_effect=mail_sync.MailSyncError("test no authorization")), \
                patch("gmail_sync.Gmail.configured") as gmail, \
                patch("mail_sync.collect", return_value={"ok": True}) as collect, patch("builtins.print"):
            self.assertEqual(check.watch(self.root, MAP, gmail=True, outlook=True, once=True), 1)
        collect.assert_called_once()
        self.assertIs(collect.call_args.args[1], gmail.return_value)

    def test_refresh_uses_read_only_scope_and_stores_rotation(self):
        self.session.post.return_value = response({
            "scope": "Mail.Read", "access_token": "synthetic-auth", "refresh_token": "synthetic-rotated",
        })
        self.session.get.return_value = response({"id": "demo-inbox"})
        with patch("outlook_sync.keyring.set_password") as save:
            self.assertTrue(self.client.account_key)
        self.assertEqual(self.session.post.call_args.kwargs["data"]["scope"], outlook.SCOPE)
        save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
