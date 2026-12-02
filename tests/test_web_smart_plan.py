"""离线测试：/api/smart-plan 只读接口。

直接驱动 ASGI（不启动服务器、不联网、不登录）。演示模式的日期相对本周，所以断言
只看结构与不变量，不写死具体排到星期几。
"""

import asyncio
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1] / "src"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("moodle_web", ROOT / "moodle_web.py")
web = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = web
SPEC.loader.exec_module(web)

PORT = 48124
TOKEN = "unit-test-token-smart-plan-0123456789"
GOOD = {"host": f"127.0.0.1:{PORT}", "x-ui-token": TOKEN}


def request(app, method, path, body=None, headers=GOOD):
    path, _, query = path.partition("?")
    data = b"" if body is None else json.dumps(body).encode()
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
             "scheme": "http", "path": path, "raw_path": path.encode(),
             "query_string": query.encode(), "root_path": "",
             "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", PORT),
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
    payload = b"".join(message.get("body", b"") for message in messages[1:])
    return start["status"], {k.decode(): v.decode() for k, v in start["headers"]}, payload


def snapshot(folder: Path) -> dict:
    return {str(path.relative_to(folder)): path.stat().st_mtime_ns
            for path in sorted(folder.rglob("*")) if path.is_file()}


class SmartPlanWebTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.map_path = self.tmp / "custom-course-map.md"
        self.map_path.write_text((FIXTURES / "course_map.md").read_text(encoding="utf-8"), encoding="utf-8")
        self.planner_dir = self.tmp / "Planner"
        shutil.copytree(FIXTURES / "planner", self.planner_dir)
        self.app = web.create_app({}, token=TOKEN, port=PORT, map_path=self.map_path,
                                  planner_dir=self.planner_dir)

    def get(self, path, headers=GOOD):
        status, _, body = request(self.app, "GET", path, headers=headers)
        return status, json.loads(body)

    def test_demo_report_has_all_sections_and_is_read_only(self):
        before = snapshot(self.planner_dir)
        status, data = self.get("/api/smart-plan?mode=demo&week=2026-11-30")
        self.assertEqual(status, 200)
        self.assertEqual(data["mode"], "demo")
        self.assertEqual(data["week_start"], "2026-11-30")
        self.assertEqual(data["week_end"], "2026-12-06")
        for key in ("summary", "normalization", "plan", "profile", "review_plan",
                    "conflicts", "commitments", "sources"):
            self.assertIn(key, data)
        self.assertGreater(len(data["plan"]["items"]), 0)
        self.assertGreater(len(data["profile"]["courses"]), 0)
        self.assertGreater(len(data["commitments"]), 0)
        first = data["plan"]["items"][0]
        for field in ("task_id", "title", "date", "weekday", "start", "end", "minutes", "priority"):
            self.assertIn(field, first)
        # 排入的段必须从 0 开始编号，且同任务段数一致
        grouped = {}
        for item in data["plan"]["items"]:
            grouped.setdefault(item["task_id"], []).append(item)
        for chunks in grouped.values():
            self.assertEqual([chunk["chunk_index"] for chunk in sorted(chunks, key=lambda c: c["chunk_index"])],
                             list(range(len(chunks))))
        self.assertEqual(before, snapshot(self.planner_dir))

    def test_rejects_bad_week_and_mode(self):
        status, data = self.get("/api/smart-plan?week=2026-13-40")
        self.assertEqual(status, 400)
        self.assertTrue("week" in data.get("error", "") or "date" in data.get("error", ""))
        status, data = self.get("/api/smart-plan?week=2026-12-01")
        self.assertEqual(status, 200)  # non-Monday is normalized to that week
        self.assertEqual(data["week_start"], "2026-11-30")
        status, data = self.get("/api/smart-plan?mode=whatever")
        self.assertEqual(status, 400)

    def test_requires_token_and_host(self):
        status, _, body = request(self.app, "GET", "/api/smart-plan", headers={"host": f"127.0.0.1:{PORT}"})
        self.assertEqual(status, 403)
        self.assertNotIn(TOKEN.encode(), body)

    def test_live_mode_without_records_does_not_invent_tasks(self):
        status, data = self.get("/api/smart-plan?mode=live&week=2026-11-30")
        self.assertEqual(status, 200)
        self.assertEqual(data["mode"], "live")
        self.assertEqual(data["plan"]["items"], [])
        self.assertEqual(data["plan"]["dropped"], [])

    def test_source_deadline_confirmation_controls_the_scheduled_task(self):
        today = date.today()
        monday = today + timedelta(days=7 - today.weekday())
        original = (monday + timedelta(days=2)).isoformat() + "T20:00:00+00:00"
        adopted = (monday + timedelta(days=3)).isoformat() + "T20:00:00+00:00"
        moodle = {"title": "Problem Set 07", "course_key": "IMG0001", "kind": "assignment",
                  "url": "https://www.moodle.tum.de/mod/assign/view.php?id=123",
                  "due_at": original}
        mail = {"title": "Assignment 7", "course_key": "IMG0001", "kind": "assignment",
                "url": "https://mail.google.com/mail/#all/0000000000000001", "due_at": adopted}
        reports = [{"source": source, "ok": True, "items": [item]}
                   for source, item in (("moodle:900001", moodle), ("gmail:watch-demo", mail))]
        web.study_check.update(self.planner_dir, reports)
        endpoint = f"/api/smart-plan?mode=live&week={monday}"

        status, review_data = self.get("/api/date-review")
        self.assertEqual(status, 200)
        review = review_data["items"][0]["source_date_review"]
        early, late = review["candidates"]

        status, pending = self.get(endpoint)
        self.assertEqual(status, 200)
        held, = pending["held_tasks"]
        self.assertEqual(pending["plan"]["items"], [])

        for revision, candidate in enumerate((late, early)):
            choice = {"id": review["id"], "candidate_id": candidate["id"],
                      "revision": revision, "confirm": True}
            code, _, body = request(self.app, "POST", "/api/date-review/confirm-source", choice)
            self.assertEqual(code, 200, body)
            status, report = self.get(endpoint)
            self.assertEqual(status, 200)
            task, = report["tasks"]
            self.assertEqual(task["task_id"], held["task_id"])
            self.assertEqual(task["observation_ids"], held["observation_ids"])
            self.assertEqual(task["due_at"], candidate["at"])
            self.assertEqual(task["field_choice"]["due"]["reason"], "用户确认采用")
            self.assertEqual(report["held_tasks"], [])
            self.assertTrue(any(item["task_id"] == task["task_id"] for item in report["plan"]["items"]))

        mail["due_at"] = (monday + timedelta(days=4)).isoformat() + "T20:00:00+00:00"
        web.study_check.update(self.planner_dir, [reports[1]])
        status, changed = self.get(endpoint)
        self.assertEqual(status, 200)
        self.assertEqual(len(changed["held_tasks"]), 1)
        self.assertEqual(changed["plan"]["items"], [])

    def test_explanation_facts_are_present_for_scheduled_tasks(self):
        status, data = self.get("/api/smart-plan?mode=demo&week=2026-11-30")
        self.assertEqual(status, 200)
        explanations = data["plan"]["explanations"]
        for item in data["plan"]["items"]:
            facts = explanations.get(item["task_id"])
            self.assertTrue(facts, item["task_id"])
            self.assertEqual(facts[0]["kind"], "summary")
            self.assertTrue(facts[0]["text"])
            self.assertTrue(all("text" in fact for fact in facts))


if __name__ == "__main__":
    unittest.main()
