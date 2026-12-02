"""冲突接口的本机网页测试：只读 GET、写操作必须 confirm、不碰计划文件。

    python -I -B tests/test_web_conflicts.py
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "conflicts"
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("moodle_web", ROOT / "src" / "moodle_web.py")
web = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = web
SPEC.loader.exec_module(web)

PORT = 48124
TOKEN = "unit-test-token-conflicts"
GOOD = {"host": f"127.0.0.1:{PORT}", "x-ui-token": TOKEN}


def request(app, method, path, body=None, headers=GOOD):
    path, _, query = path.partition("?")
    data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
             "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": query.encode(),
             "root_path": "", "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", PORT),
             "headers": [(k.encode(), v.encode()) for k, v in headers.items()]
                        + [(b"content-type", b"application/json")]}
    messages = []

    async def run():
        done = asyncio.Event()
        calls = [0]

        async def receive():
            calls[0] += 1
            if calls[0] == 1:
                return {"type": "http.request", "body": data, "more_body": False}
            await done.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                done.set()

        await app(scope, receive, send)

    asyncio.run(run())
    start = messages[0]
    raw = b"".join(m.get("body", b"") for m in messages[1:])
    return start["status"], json.loads(raw)


class ConflictsWebTest(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ce-web-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.planner_dir = self.tmp / "Planner"
        self.planner_dir.mkdir()
        self.data = json.loads((FIXTURES / "示例.json").read_text(encoding="utf-8"))
        ledger = {"version": 1, "timezone": "Europe/Berlin", "semester": self.data["semester"],
                  "special_dates": {}, "commitments": self.data["commitments"]}
        (self.planner_dir / "安排基线.json").write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
        (self.planner_dir / "变更.json").write_text(
            json.dumps({"version": 1, "changes": self.data["changes"]}, ensure_ascii=False), encoding="utf-8")
        (self.planner_dir / "计划").mkdir()
        (self.planner_dir / "计划" / "2026-12-03.json").write_text('{"version":2}', encoding="utf-8")
        self.app = web.create_app({}, token=TOKEN, port=PORT,
                                  map_path=self.tmp / "课程对照表.md",
                                  planner_dir=self.planner_dir)

    def get(self, path, headers=GOOD):
        return request(self.app, "GET", path, headers=headers)

    def post(self, path, body, headers=GOOD):
        return request(self.app, "POST", path, body, headers=headers)

    def snapshot(self):
        return {p.relative_to(self.planner_dir).as_posix(): p.read_bytes()
                for p in self.planner_dir.rglob("*") if p.is_file()}

    def test_get_is_read_only_and_reports_conflicts(self):
        before = self.snapshot()
        status, body = self.get("/api/conflicts")
        self.assertEqual(status, 200)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(body["summary"]["blocking"], 1)
        self.assertEqual(body["open"]["conflicts"], 2)
        hit = next(c for c in body["conflicts"] if c["rule"] == "R1_TIME_OVERLAP")
        self.assertTrue(hit["evidence"]["source"].startswith("artemis:"))

    def test_get_needs_the_ui_token(self):
        status, body = self.get("/api/conflicts", headers={"host": f"127.0.0.1:{PORT}"})
        self.assertEqual(status, 403)
        self.assertNotIn(TOKEN, json.dumps(body))

    def test_missing_ledger_is_guidance_not_an_error(self):
        (self.planner_dir / "安排基线.json").unlink()
        before = self.snapshot()
        status, body = self.get("/api/conflicts")
        self.assertEqual(status, 200)
        self.assertTrue(body["setup_required"])
        self.assertEqual(before, self.snapshot())

    def test_ack_requires_confirm_and_never_writes_without_it(self):
        conflict_id = self.get("/api/conflicts")[1]["conflicts"][0]["id"]
        before = self.snapshot()
        status, body = self.post("/api/conflicts/ack", {"ids": [conflict_id]})
        self.assertEqual(status, 400)
        self.assertIn("Confirm", body["error"])
        self.assertEqual(before, self.snapshot())

    def test_ack_writes_receipt_only(self):
        conflict_id = self.get("/api/conflicts")[1]["conflicts"][0]["id"]
        before = self.snapshot()
        status, body = self.post("/api/conflicts/ack", {"ids": [conflict_id], "confirm": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        after = self.snapshot()
        self.assertIn("冲突回执.json", after)
        for key in ("安排基线.json", "变更.json", "计划/2026-12-03.json"):
            self.assertEqual(before[key], after[key])
        self.assertTrue(self.get("/api/conflicts")[1]["conflicts"][0]["acked"])

    def test_ack_rejects_unknown_id(self):
        status, body = self.post("/api/conflicts/ack", {"ids": ["cf-nope"], "confirm": True})
        self.assertEqual(status, 400)
        self.assertFalse((self.planner_dir / "冲突回执.json").exists())

    def test_ingest_requires_confirm(self):
        before = self.snapshot()
        status, body = self.post("/api/conflicts/ingest", {"changes": [self.new_change()]})
        self.assertEqual(status, 400)
        self.assertEqual(before, self.snapshot())

    def test_ingest_updates_only_changes(self):
        before = self.snapshot()
        status, body = self.post("/api/conflicts/ingest",
                                 {"changes": [self.new_change()], "confirm": True})
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 3)
        after = self.snapshot()
        self.assertNotEqual(before["变更.json"], after["变更.json"])
        self.assertEqual(before["安排基线.json"], after["安排基线.json"])
        self.assertEqual(before["计划/2026-12-03.json"], after["计划/2026-12-03.json"])
        stored = json.loads((self.planner_dir / "变更.json").read_text(encoding="utf-8"))
        self.assertIn("chg-003", {c["id"] for c in stored["changes"]})

    def test_ingest_rejects_credentials_and_bad_source(self):
        for kw in ({"token": "secret"}, {"source": "random-blog"}):
            with self.subTest(kw=kw):
                before = self.snapshot()
                status, _ = self.post("/api/conflicts/ingest",
                                      {"changes": [self.new_change(**kw)], "confirm": True})
                self.assertEqual(status, 400)
                self.assertEqual(before, self.snapshot())

    def calendar_feed(self, events):
        berlin_now = web.planner.berlin_now
        instant = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
        clock = patch.object(web.planner, "berlin_now", side_effect=lambda when=None: berlin_now(when or instant))
        clock.start()
        self.addCleanup(clock.stop)
        calls = []

        def fake_calendar(**arguments):
            calls.append(arguments)
            return {"events": events}

        self.app.app.state.api.tools["tumonline_calendar"] = fake_calendar
        return calls

    @staticmethod
    def calendar_event(**fields):
        return {"id": "42", "module_code": "MGTHN0133", "title": "虚构课程",
                "start": "2026-12-03T13:00:00+00:00", "end": "2026-12-03T15:00:00+00:00",
                "locations": ["HN · Bildungscampus"], **fields}

    def test_calendar_first_import_previews_then_detects_conflicts(self):
        path = "/api/conflicts/calendar"
        ledger = self.planner_dir / "安排基线.json"
        ledger.unlink()
        period = self.data["semester"]
        calls = self.calendar_feed([self.calendar_event(), self.calendar_event(id="99", cancelled=True)])
        before = self.snapshot()
        self.assertTrue(self.get("/api/conflicts")[1]["setup_required"])
        self.assertEqual(calls, [])
        status, preview = self.post(path, period)
        self.assertEqual(status, 200)
        self.assertEqual((preview["new"], preview["skipped"]), (1, 1))
        self.assertEqual((preview["examples"][0]["start"], preview["examples"][0]["end"]), ("14:00", "16:00"))
        self.assertEqual(before, self.snapshot())
        save = {**period, "preview": preview["preview"]}
        self.assertEqual(self.post(path, save)[0], 400)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.post(path, {**save, "confirm": True})[1]["imported"], 1)
        after = self.snapshot()
        self.assertEqual(set(after) - set(before), {"安排基线.json"})
        self.assertEqual(before, {k: after[k] for k in before})
        self.assertEqual(self.get("/api/conflicts")[1]["summary"]["blocking"], 1)

    def test_calendar_preserves_manual_rows_and_previous_imports(self):
        path = "/api/conflicts/calendar"
        events = [self.calendar_event(), self.calendar_event(id="43", module_code="INHN9999", exam=True,
                                                           locations=["Room 1", "Room 2"])]
        self.calendar_feed(events)
        period = self.data["semester"]
        _, preview = self.post(path, period)
        self.assertEqual((preview["new"], preview["existing"]), (1, 1))
        self.assertEqual(preview["examples"][0]["type"], "exam")
        self.assertIsNone(preview["examples"][0]["location"])
        self.assertEqual(self.post(path, {**period, "preview": preview["preview"], "confirm": True})[0], 200)
        ledger = json.loads((self.planner_dir / "安排基线.json").read_text(encoding="utf-8"))
        self.assertEqual(ledger["commitments"][:2], self.data["commitments"])
        _, repeat = self.post(path, period)
        self.assertEqual((repeat["new"], repeat["existing"]), (0, 2))
        events[1]["locations"] = ["Room 3"]
        before = self.snapshot()
        _, changed = self.post(path, period)
        self.assertEqual((changed["new"], changed["different"]), (0, 1))
        self.assertEqual(before, self.snapshot())

    def test_calendar_rejects_a_stale_preview_and_out_of_range_dates(self):
        path = "/api/conflicts/calendar"
        events = [self.calendar_event(module_code="INHN9999")]
        calls = self.calendar_feed(events)
        period = self.data["semester"]
        before = self.snapshot()
        self.assertEqual(self.post(path, {**period, "start": "2026-01-01"})[0], 400)
        self.assertEqual(calls, [])
        _, preview = self.post(path, period)
        events[0]["locations"] = ["Room 4"]
        status, error = self.post(path, {**period, "preview": preview["preview"], "confirm": True})
        self.assertEqual(status, 400)
        self.assertIn("Preview it again", error["error"])
        self.assertEqual(before, self.snapshot())

    def write_commute(self):
        (self.planner_dir / "通勤时间.json").write_text(json.dumps(
            {"version": 1, "source": "人工测量（步行 / 骑车）", "measured_at": "2026-12-01",
             "safety_buffer_minutes": 3, "fallback_minutes": 20,
             "locations": {"HN · Campus": {}, "HN · Bahnhof": {}},
             "aliases": {"Bahnhof": "HN · Bahnhof"},
             "matrix": {"HN · Bahnhof|HN · Campus": {"walk": 18, "bike": 8}}},
            ensure_ascii=False), encoding="utf-8")

    def test_get_exposes_offline_commute_table(self):
        self.write_commute()
        before = self.snapshot()
        status, body = self.get("/api/conflicts")
        self.assertEqual(status, 200)
        self.assertEqual(before, self.snapshot())
        view = body["commute"]
        self.assertTrue(view["loaded"])
        self.assertEqual(len(view["rows"]), 1)
        self.assertEqual([m["id"] for m in view["modes"]], ["walk", "bike"])
        self.assertTrue(body["sources"]["commute"])

    def test_commute_import_requires_confirm(self):
        before = self.snapshot()
        status, body = self.post("/api/conflicts/commute", {"entries": [
            {"from": "Campus", "to": "Bahnhof", "walk": 18, "bike": 8}]})
        self.assertEqual(status, 400)
        self.assertIn("Confirm", body["error"])
        self.assertEqual(before, self.snapshot())

    def test_commute_import_writes_only_commute_file(self):
        self.write_commute()
        before = self.snapshot()
        status, body = self.post("/api/conflicts/commute", {
            "entries": [{"from": "Campus", "to": "Bahnhof", "walk": 17, "bike": 6,
                         "source": "实测", "measured_at": "2026-12-01"}],
            "confirm": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        after = self.snapshot()
        self.assertNotEqual(before["通勤时间.json"], after["通勤时间.json"])
        for key in ("安排基线.json", "变更.json", "计划/2026-12-03.json"):
            self.assertEqual(before[key], after[key])
        self.assertEqual(set(after) - set(before), set())
        row = self.get("/api/conflicts")[1]["commute"]["rows"][0]
        self.assertEqual((row["walk"], row["bike"]), (17, 6))

    def test_commute_import_rejects_bad_values_without_writing(self):
        self.write_commute()
        before = self.snapshot()
        for entries in ([], [{"from": "A", "to": "A", "walk": 1, "bike": 1}],
                        [{"from": "A", "to": "B", "walk": -1, "bike": 1}]):
            with self.subTest(entries=str(entries)[:50]):
                status, _ = self.post("/api/conflicts/commute", {"entries": entries, "confirm": True})
                self.assertEqual(status, 400)
        self.assertEqual(before, self.snapshot())

    def new_change(self, **kw):
        item = {"id": "chg-003", "course_key": "INHN0011", "title": "数据库基础 习题课",
                "type": "reschedule", "scope": "once",
                "original": {"date": "2026-12-08", "start": "16:00", "end": "18:00", "location": "HN · Campus"},
                "new": {"date": "2026-12-10", "start": "16:00", "end": "18:00", "location": "HN · Campus"},
                "source": "moodle:100003", "confidence": 0.9, "confirmed_by": "professor"}
        item.update(kw)
        return item


if __name__ == "__main__":
    unittest.main(verbosity=2)
