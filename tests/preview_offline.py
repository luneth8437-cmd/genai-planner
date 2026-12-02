"""Preview the real UI against fictional temporary plans. Never logs in.

python -I -B tests/preview_offline.py [--port 48123] [--today-plan] [--stress [--interrupted]]
The README screenshots (docs/screenshots/) are taken with --today-plan at 1440×900.
Close with Ctrl+C; all progress changes are confined to the system temp folder.
"""
from pathlib import Path
import argparse
import importlib.util
import hashlib
import sys
import json
import os
from datetime import timedelta

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("offline_web_fixture", Path(__file__).with_name("test_web.py"))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


def stress_plan(case):
    """85 fictional tasks, 73 carried; all files are below the test's temp directory."""
    import planner
    today = planner.berlin_now().date()
    day, earlier = today.isoformat(), (today - timedelta(days=1)).isoformat()
    courses = [('INHN0002', 'Fundamentals of Programming'), ('INHN0004', 'Discrete Structures'), ('INHN0011', 'Fundamentals of Databases'),
               ('INHN0014', 'Analysis'), ('INHN0001', 'Introduction to Informatics'), ('INHN0003', 'Computer Architecture'),
               ('CITHN2014', 'Generative AI Fundamentals and Applications'), ('MGTHN0133', 'Entrepreneurship and Family Business')]
    materials = case.tmp / 'Fictional Course' / 'Official' / 'Slides'
    materials.mkdir(parents=True)
    notes = materials / 'Practice Slides.pdf'
    notes.write_bytes(b'%PDF-1.4\n%fictional preview only\n')
    problem = case.tmp / 'Fictional Course' / 'Practice' / 'Past Exercise'
    problem.mkdir(parents=True)
    roots = []
    for i in range(73):
        key, name = courses[i % len(courses)]
        task = {'id': f'root{i}', 'title': f'{name} · Carryover task {i + 1}', 'course_key': key, 'course': name,
                'section': 'course', 'kind': 'exercise', 'minutes': 45, 'required': True, 'origin': 'new',
                'detail': 'Solve the exercise, check it against the slides, and note one question to revisit.'}
        if i == 0:
            task.update(title='Past Java exercise · Class roster', practice={'folder': str(problem), 'tests_total': 9, 'difficulty': 1})
        elif i == 1:
            task['materials'] = [{'path': str(notes), 'pages': [2, 4]}]
        roots.append(task)
    old_states = {d: {task['id']: {'state': 'done'} for task in planner.load_plan(case.planner_dir, d)['tasks']}
                  for d in planner.plan_dates(case.planner_dir)}
    planner._write_json(case.planner_dir / '进度.json', {'version': 1, 'days': old_states})
    planner._write_json(case.planner_dir / '计划' / f'{earlier}.json', {'version': 1, 'date': earlier, 'tasks': roots})
    fresh = []
    for i in range(10):
        key, name = courses[i % len(courses)]
        fresh.append({'id': f'new{i}', 'title': ('Complete the relational model quiz' if i == 0 else f"{name} · This week's notes and exercises"),
                      'section': 'course', 'course_key': key, 'course': name, 'kind': 'deadline' if i == 0 else 'lecture',
                      'minutes': 40, 'required': True, 'origin': 'new',
                      'due_at': f'{day}T23:59:00{planner.berlin_now().strftime("%z")[:3]}:{planner.berlin_now().strftime("%z")[3:]}',
                      'detail': 'Read the assigned pages and solve all three problems with full workings before marking the task complete.',
                      'materials': [{'path': str(notes), 'pages': [1, 5]}]})
        if i != 0:
            fresh[-1].pop('due_at')
    for key, name, minutes in [('research', 'Research', 80), ('extracurricular', 'Independent study', 40)]:
        fresh.append({'id': key, 'title': name + ' (choose your own topic)', 'section': 'research', 'course_key': key, 'course': name,
                      'minutes': minutes, 'required': False, 'origin': 'new'})
    carried = [{'id': f'carry{i}', 'title': t['title'], 'detail': t['detail'], 'course_key': t['course_key'], 'course': t['course'],
                'section': 'course', 'kind': t['kind'], 'minutes': 45, 'required': True, 'origin': 'debt', 'auto_carry': True,
                'debt_from': earlier, 'carry_of': f'{earlier}/{t["id"]}', 'work_span': {'start': 0, 'end': 2700}} for i, t in enumerate(roots)]
    now = planner.berlin_now().isoformat(timespec='seconds')
    plan = {'version': 1, 'date': day, 'run_id': 'fictional-preview', 'generated_at': now, 'targets': {'course_hours': '6–8'},
            'tasks': fresh + carried, 'notices': ["Complete the relational model quiz before starting this week's coursework.", "Bring one open question to tomorrow's tutorial.",
                                                'Check the practice sheet for the grading criteria.', 'Expand the carryover section when you are ready for earlier tasks.'],
            'upcoming': [{'date': earlier, 'course': 'Fundamentals of Databases', 'title': 'Past practice quiz'},
                         {'date': day, 'course': 'Fundamentals of Programming', 'title': "Today's practice exercise deadline", 'time': '23:59'},
                         {'date': (today + timedelta(days=2)).isoformat(), 'course': 'Discrete Structures', 'title': 'Practice quiz registration'}]}
    planner._write_json(case.planner_dir / '计划' / f'{day}.json', plan)
    planner._write_json(case.planner_dir / '状态.json', {'ok': True, 'state': 'published', 'plan_date': day, 'run_id': 'fictional-preview', 'run_at': now})
    planner._write_json(case.planner_dir / '练习记录.json', {'version': 1, 'problems': [{'folder': str(problem), 'skeleton_sha256': 'framework',
                       'last_result': {'code_sha256': 'framework', 'passed': 0, 'total': 9, 'checked_at': now}}]})


def interrupted_plan(case):
    import planner
    now = planner.berlin_now()
    day, old = now.date().isoformat(), (now - timedelta(hours=2)).isoformat(timespec='seconds')
    formal = case.planner_dir / '计划' / f'{day}.json'
    plan = json.loads(formal.read_text(encoding='utf-8'))
    draft, receipt = case.planner_dir / '草稿' / formal.name, case.planner_dir / '运行' / formal.name
    planner._write_json(draft, plan)
    planner._write_json(receipt, {'version': 1, 'target_date': day, 'run_id': plan['run_id'], 'published': False,
                       'updated_at': old, 'stages': {'practice': {'ok': True, 'at': old}}})
    for path in (draft, receipt):
        seconds = (now - timedelta(hours=2)).timestamp()
        os.utime(path, (seconds, seconds))
    formal.unlink()  # Only the fictional test file inside case.tmp.
    planner._write_json(case.planner_dir / '状态.json', {'ok': None, 'state': 'running', 'plan_date': day,
                       'run_id': plan['run_id'], 'run_at': old})


def artemis_demo(case):
    """Fictional Artemis exercises with clone URLs for the exercise page."""
    git = "https://artemis.tum.de/git/DEMO26{0}/demo26{1}{2}-ab12cde.git"
    def repos(key, practice=True, graded=True):
        return {"practice": git.format(key.upper(), key.lower(), "-practice") if practice else None,
                "graded": git.format(key.upper(), key.lower(), "") if graded else None}
    rows = [
        ("H01E01 - Fictional Course Participant", "programming", "closed", "2026-10-29T22:59:00Z", 100.0, repos("h01e01")),
        ("H01E02 - Fictional Library", "programming", "closed", "2026-10-29T22:59:00Z", 100.0, repos("h01e02", practice=False)),
        ("L01E01 - Fictional Quiz", "quiz", "closed", "2026-10-22T14:00:00Z", 20.0, None),
        ("T03E02 - Fictional Queue Express", "programming", "closed", "2026-11-05T19:00:00Z", None, repos("t03e02", practice=False)),
        ("H04E01 - Fictional Bank With A Rather Long Title To Test Wrapping", "programming", "open", "2026-11-19T22:59:00Z", None, repos("h04e01", practice=False, graded=False)),
        ("T04E03 - Fictional Modelling", "modeling", "open", "2026-11-15T22:59:00Z", None, None),
        ("P04E04 - Fictional Practice Inheritance", "programming", "open", None, None, repos("p04e04", practice=False)),
    ]
    RELEASES = ["2026-10-22T12:50:00Z", "2026-10-29T13:00:00Z", "2026-10-22T12:00:00Z", "2026-11-05T14:00:00Z",
                "2026-11-12T12:00:00Z", "2026-11-11T19:00:00Z", None]
    exercises = []
    for index, (title, kind, status, due, score, repositories) in enumerate(rows):
        exercises.append({"id": 9000 + index, "course_id": 901, "type": kind, "title": title, "status": status,
                          "due_date": due, "release_date": RELEASES[index], "counts": "bonus" if title.startswith("P") else "graded",
                          "difficulty": ["EASY", "MEDIUM", "HARD"][index % 3], "categories": ["Loops"] if index == 3 else [],
                          "score": score, "practice_score": None,
                          "url": f"https://artemis.tum.de/courses/901/exercises/{9000 + index}",
                          "repositories": repositories or {"practice": None, "graded": None}})
    case.results["artemis_courses"] = [{"id": 901, "title": "Fictional Programming 26", "short_name": "demo26"},
                                       {"id": 902, "title": "Fictional Architecture 26", "short_name": "arch26"}]
    case.results["artemis_exercise_repos"] = exercises


def _preview_pdf(title, pages, note=None):
    """Make a small fictional text PDF without requiring the optional PDF package."""
    def stream(label):
        text = label.encode("ascii", "replace").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
        content = b"BT /F1 14 Tf 50 750 Td (" + text + b") Tj ET\n"
        return f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"endstream"

    kids = " ".join(f"{page + 5} 0 R" for page in range(1, pages + 1))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        (f"<< /Type /Pages /Count {pages} /Kids [{kids}] /MediaBox [0 0 612 792] "
         "/Resources << /Font << /F1 3 0 R >> >> >>").encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        stream(title),
        stream(note or title),
    ]
    for page in range(1, pages + 1):
        content = "/Contents 4 0 R" if page == 1 else "/Contents 5 0 R" if note and page == 3 else ""
        objects.append(f"<< /Type /Page /Parent 2 0 R {content} >>".encode("ascii"))

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(pdf)


def board_demo(case):
    """Fictional synced files, dates and ticks for the course board (the home page)."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    when = lambda days, hours=0: (now + timedelta(days=days, hours=hours)).isoformat(timespec="seconds")
    semester = case.tmp.resolve() / "Semester 1 (WS 2030-31)"
    items = {}
    def add(key, folder, name, pages, seen, note=None):
        path = semester / folder / "Official" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = _preview_pdf(path.stem, pages, note) if pages else note.encode("utf-8")
        path.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        number = len(items)
        course_id = {"IMG0001": 900001, "IMG0003": 900003}[key]
        items[f"demo{number}"] = {
            "id": f"demo{number}", "current": True, "source": "moodle", "course_id": course_id,
            "course_key": key, "path": str(path), "filename": path.name, "size": len(raw),
            "identity": json.dumps([course_id, number, "", path.name]), "page_count": pages,
            "url": f"https://www.moodle.tum.de/mod/resource/view.php?id={number + 1}",
            "sha256": digest, "version": digest, "first_seen": when(seen), "status": "pending",
            "summaries": [], "read_ranges": [], "planned_dates": [],
        }
    algo, business = "IMG0001 Imaginary Algorithms", "IMG0003 Fictional Business"
    for n, title, pages, seen in [(1, "Basics", 48, -40), (2, "Sorting", 52, -33), (3, "Searching", 61, -26),
                                  (4, "Graphs I", 44, -19), (5, "Graphs II", 39, -12), (6, "Dynamic Programming", 57, -3)]:
        note = "A truth table lists each assignment of values and the resulting truth value." if n == 1 else None
        add("IMG0001", algo, f"Slides/IA{n:02d} - Lecture {n} - {title}.pdf", pages, seen, note)
    add("IMG0001", algo, "Slides/IA02 - Lecture 2 - Sorting Supplement.pdf", 6, -32)
    add("IMG0001", algo, "Slides/course-notes.pdf", 210, -40)
    for n, seen in [(1, -36), (2, -29), (3, -22), (4, -15), (5, -1)]:
        add("IMG0001", algo, f"Exercises/Tutorial {n:02d} - Exercise Sheet.pdf", 4, seen)
        if n < 5:
            add("IMG0001", algo, f"Exercises/Tutorial {n:02d} - Sample Solution.pdf", 5, seen + 3)
    add("IMG0001", algo, "Exams/Endterm 2029.pdf", 14, -40)
    add("IMG0001", algo, "Other/Review Notes.md", None, -40,
        "Propositions and truth tables. A truth table shows the result for every combination of input truth values.")
    add("IMG0001", algo, "Other/Organisation.pdf", 2, -40)
    for n, seen in [(1, -30), (2, -23), (3, -16), (4, -9), (5, -2)]:
        add("IMG0003", business, f"Slides/Lecture S{n:02d} - Session {n}.pdf", 30 + n, seen)
        add("IMG0003", business, f"Exercises/Exercise S{n:02d} - Session {n}.pdf", 20 + n, seen)
    add("IMG0003", business, "Other/Reading - Fictional (2001) - Effectuation.pdf", 19, -30)
    planner_dir = case.planner_dir
    planner_dir.joinpath("材料索引.json").write_text(json.dumps({"version": 1, "items": items, "sources": {}},
                                                             ensure_ascii=False), encoding="utf-8")
    def event(key, title, kind, url, due, details=None, completed=None):
        return {"title": title, "course_key": key, "kind": kind, "url": url, "due_at": due, "completed": completed,
                "grade": None, "details": details, "raw_due": None, "merge_key": None}
    exercises = [("T05E01 - Fictional Encryption", -5), ("H05E01 - Fictional Macro Profiles", 4),
                 ("H05E02 - Fictional Warehouse", 4), ("L05E01 - Quiz", -6), ("H04E01 - Fictional Bank", -3)]
    sources = {
        "moodle:deadlines": [event("IMG0003", "Task 5 - Fictional sustainability report", "assignment",
                                   "https://www.moodle.tum.de/mod/assign/view.php?id=91", when(1, 2))],
        "moodle:shorttest-900001": [event("IMG0001", "Sample Short Test 1", "exam",
                                          "https://www.moodle.tum.de/mod/forum/discuss.php?d=91", when(2, 6),
                                          "The sample announcement lists lectures 1–4 and a 45-minute closed-book test.")],
        "artemis:901": [event("IMG0001", title, "assignment", f"https://artemis.tum.de/courses/901/exercises/{9100 + i}",
                              when(days, 11), "Submitted · Score 100.0%" if days < 0 else None)
                        for i, (title, days) in enumerate(exercises)],
    }
    planner_dir.joinpath("检查记录.json").write_text(json.dumps({"version": 1, "outbox": {}, "sent": {}, "thresholds": {},
        "sources": {name: {"items": rows, "ok": True, "checked_at": when(0), "last_success": when(0), "error": None}
                    for name, rows in sources.items()}}, ensure_ascii=False), encoding="utf-8")
    planner_dir.joinpath("Artemis练习.json").write_text(json.dumps({"version": 1, "checks": {
        "901:9100": {"at": when(-4), "title": "T05E01"}, "901:9104": {"at": when(-2), "title": "H04E01"}}}), encoding="utf-8")
    # A finished check run whose course page names two dates the record lacks (漏录检查).
    run = planner_dir / "检查" / (now.strftime("%Y-%m-%d") + "_120000_000000")
    run.mkdir(parents=True)
    later = lambda days: (now + timedelta(days=days)).strftime("%d.%m.%Y")
    page = run / "moodle-900001-page.json"
    page.write_text(json.dumps({"title": "Fictional course page", "links": [], "text":
        f"### Short Tests\nThe dates for these tests are as follows:\n- Tue, {later(2)}, 6:30 - 7:30 PM\n"
        f"- Tue, {later(40)}, 6:30 - 7:30 PM\nMid-term presentations: week of {later(16)}\n"}), encoding="utf-8")
    run.joinpath("receipt.json").write_text(json.dumps({"pages": [
        {"course_key": "IMG0001", "course_id": 900001, "paths": [str(page)]}]}), encoding="utf-8")
    # Coarse knowledge points for two lectures; lecture 4 was updated after its points were written.
    import course_board
    lecture = lambda n: next(i for i in items.values() if f"Lecture {n} - " in i["path"])
    topics = {1: [("Propositions and truth tables", [3, 18], "A truth table evaluates a proposition for every combination of input truth values."), ("Sets and operations", [19, 40]), ("Proof by induction", [41, 48])],
              4: [("Graph representations", [2, 15]), ("Traversal with BFS and DFS", [16, 30], "BFS explores level by level. DFS follows each branch before backtracking."), ("Shortest paths", [31, 44])]}
    stored = {}
    for n, rows in topics.items():
        item = f"m:IMG0001:slides:{n}"
        stored[item] = {"material": lecture(n)["id"], "file": Path(lecture(n)["path"]).name,
                        "updated_at": when(-40 if n == 1 else -30),
                        "points": [{"id": course_board.point_id(item, t), "title": t, "pages": p,
                                    **({"detail": rest[0]} if rest else {})} for t, p, *rest in rows]}
    planner_dir.joinpath("知识点.json").write_text(json.dumps({"version": 1, "items": stored}, ensure_ascii=False), encoding="utf-8")
    marks = {f"m:IMG0001:slides:{n}": {"state": "done", "at": when(-30 + 7 * n)} for n in (1, 2, 3)}
    for (n, index), state in {(1, 0): "known", (1, 1): "fuzzy", (4, 2): "unknown"}.items():
        marks["p:" + stored[f"m:IMG0001:slides:{n}"]["points"][index]["id"]] = {"state": state, "at": when(-1)}
    marks["x:IMG0001:sheet:1"] = {"state": "done", "at": when(-30)}
    planner_dir.joinpath("清单进度.json").write_text(json.dumps({"version": 1, "marks": marks}), encoding="utf-8")


def focus_demo(case):
    """Fictional focus sessions across the past two weeks so the stats charts and heatmap render."""
    from datetime import datetime, timezone
    import focus
    now = datetime.now(timezone.utc)
    base_day = now.replace(hour=8, minute=0, second=0, microsecond=0)
    courses = [("INHN0002", "Programming", "Java Exercise"), ("INHN0004", "Discrete Structures", "Lecture 4 Notes"),
               ("INHN0011", "Databases", "SQL Sheet"), ("IMG0001", "Imaginary Algorithms", "Dynamic Programming")]
    sessions = []
    idx = 0
    for days_ago in range(0, 21):
        if days_ago in (3, 7, 12, 16):
            continue
        count = 1 + (days_ago % 4)
        if days_ago == 0:
            count = 2
        day_start = base_day - timedelta(days=days_ago)
        for slot in range(count):
            idx += 1
            start = day_start + timedelta(hours=slot * 2)
            if start + timedelta(minutes=25) > now:
                continue
            end = start + timedelta(minutes=25)
            key, course, title = courses[(days_ago + slot) % len(courses)]
            sessions.append({
                "id": f"deafcafe{idx:08x}", "kind": "pomodoro",
                "start": start.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds"),
                "segments": [[start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")]],
                "focus_seconds": 1500, "planned_seconds": 1500, "completed": True,
                "task": {"course_key": key, "course": course, "title": title},
            })
    data = focus._empty()
    data["sessions"] = sessions
    data["cycle"] = {"date": now.date().isoformat(), "count": sum(1 for s in sessions if s["start"].startswith(now.date().isoformat()))}
    case.planner_dir.joinpath(focus.FILE).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def platform_demo(case):
    """Fictional platform data and a timetable change for the offline presentation."""
    import conflict_engine
    import planner

    today = planner.berlin_now().date()
    original_day = (today + timedelta(days=1)).isoformat()
    moved_day = (today + timedelta(days=2)).isoformat()
    course_key, course_title = "IMG0001", "Imaginary Algorithms"
    course_url = "https://www.moodle.tum.de/course/view.php?id=900001"
    location = "Heilbronn Campus"
    case.results.update(
        list_courses=[{"id": 900001, "name": course_title, "url": course_url}],
        list_activities=[{"type": "resource", "name": "Lecture 1 slides", "section": "Week 1",
                          "available": True, "url": "https://www.moodle.tum.de/mod/resource/view.php?id=91"}],
        list_files=[],
        grades=[{"course_id": 900001, "course_name": course_title, "grade": "1.7"}],
        tumonline_calendar={"events": [{"start": f"{original_day} 10:00", "end": f"{original_day} 11:30",
                                        "title": course_title, "appointment_type": "Lecture", "locations": [location]}]},
        tumonline_courses=[{"course_number": course_key, "title": course_title,
                            "semester": "Winter semester", "type": "Lecture"}],
        tumonline_grades=[{"date": today.isoformat(), "title": course_title, "grade": "1.7", "credits": 6}],
    )
    original = {"date": original_day, "start": "10:00", "end": "11:30", "location": location}
    moved = {"date": moved_day, "start": "14:00", "end": "15:30", "location": location}
    commitments = [
        {"id": "demo-lecture", "type": "class", "recurrence": "once", "course_key": course_key,
         "title": "Algorithms lecture", **original},
        {"id": "demo-tutorial", "type": "class", "recurrence": "once", "course_key": "IMG0003",
         "title": "Business tutorial", "date": moved_day, "start": "14:30", "end": "16:00", "location": location},
    ]
    change = {"id": "demo-reschedule", "course_key": course_key, "title": "Algorithms lecture",
              "type": "reschedule", "scope": "once", "original": original, "new": moved,
              "source": "moodle:demo-announcement", "confidence": 1.0, "confirmed_by": "professor",
              "quote": "The Algorithms lecture has been moved to 14:00."}
    planner._write_json(case.planner_dir / conflict_engine.LEDGER, {
        "version": 1, "timezone": "Europe/Berlin",
        "semester": {"start": today.isoformat(), "end": (today + timedelta(days=30)).isoformat()},
        "commitments": commitments,
    })
    planner._write_json(case.planner_dir / conflict_engine.CHANGES, {"version": 1, "changes": [change]})


def today_plan(case):
    """A fictional plan for today and yesterday, some ticks and a Moodle calendar event (README screenshots)."""
    import planner
    now = planner.berlin_now()
    day = lambda offset: (now.date() + timedelta(days=offset)).isoformat()
    zone = now.strftime("%z")
    zone = f"{zone[:3]}:{zone[3:]}"
    moodle = "https://www.moodle.tum.de/mod/resource/view.php?id="
    def task(id, key, course, kind, minutes, title, detail, **extra):
        return {"id": id, "section": "course", "course": course, "course_key": key, "kind": kind, "required": True,
                "origin": "new", "minutes": minutes, "title": title, "detail": detail, **extra}
    yesterday = [
        task("ds-lec5", "INHN0004", "Pretend Discrete Structures", "lecture", 60, "Lecture 5 · Relations and equivalence classes",
             "Read pages 1–24 and write three examples of equivalence classes.", links=[{"text": "Slides", "url": moodle + "11"}]),
        task("db-sheet4", "INHN0011", "Pretend Databases", "exercise", 70, "Exercise sheet 4 · Relational algebra",
             "Solve exercises 1–3 and draw the query tree for exercise 3.", links=[{"text": "Exercises", "url": moodle + "12"}]),
    ]
    tasks = [
        task("an-test2", "INHN0014", "Pretend Analysis", "test_prep", 90, "Review chapter 3 · Series convergence tests",
             "Rework examples 3.2–3.8 and time yourself on question 2 from a past quiz.", tags=[{"text": "Quiz 2 in 3 days", "hot": True}],
             due_at=f"{day(3)}T12:15:00{zone}"),
        task("fop-h05", "INHN0002", "Pretend Programming", "deadline", 60, "H05E01 · Inventory Management in Artemis",
             "Write the tests first and run the full suite before submitting.", tags=["Graded assignment"], due_at=f"{day(1)}T23:59:00{zone}",
             links=[{"text": "Artemis", "url": "https://artemis.tum.de/courses/901/exercises/9101"}]),
        task("ds-sheet5", "INHN0004", "Pretend Discrete Structures", "exercise", 75, "Tutorial 5 · Exercises 1–4",
             "Write a full induction proof for exercise 4.", links=[{"text": "Exercises", "url": moodle + "13"}]),
        task("db-lec6", "INHN0011", "Pretend Databases", "lecture", 50, "Lecture 6 · SQL joins and grouping",
             "Read pages 1–30 and run four queries on the sample database.", links=[{"text": "Slides", "url": moodle + "14"}]),
        task("in-lec7", "INHN0001", "Pretend Informatics", "lecture", 45, "Lecture 7 · Recursion and induction",
             "Watch the lecture and summarize the three parts of a recursive solution."),
        {"id": "research-1", "section": "research", "course": "Research", "course_key": "research", "kind": "research",
         "required": False, "origin": "new", "minutes": 120, "title": "Read the paper and organize notes"},
    ]
    upcoming = [
        {"date": day(3), "time": "12:15", "course": "Pretend Analysis", "course_key": "INHN0014", "title": "Quiz 2",
         "note": "Counts toward bonus credit", "kind": "test"},
        {"date": day(9), "course": "Pretend Discrete Structures", "course_key": "INHN0004", "title": "Short Test 2", "kind": "test"},
        {"date": day(16), "course": "Pretend Databases", "course_key": "INHN0011", "title": "Final exam registration closes", "kind": "registration"},
    ]
    base = {"version": 1, "targets": {"course_hours": "6–8", "research_hours": 2},
            "sources": [{"name": "Moodle", "ok": True}, {"name": "Artemis", "ok": True}, {"name": "TUMonline", "ok": True}]}
    plans = case.planner_dir / "计划"
    for date, rows, extra in [(day(-1), yesterday, {}), (day(0), tasks, {"upcoming": upcoming, "notices": [
            {"text": "Discrete Structures · The forum announcement confirms that Short Test 2 covers lectures 1–5.", "url": "https://www.moodle.tum.de/mod/forum/discuss.php?d=92"}]})]:
        planner._write_json(plans / f"{date}.json", {**base, "date": date, "generated_at": f"{day(-1)}T23:34:00{zone}",
                                                     "tasks": rows, **extra})
    at = now.isoformat(timespec="seconds")
    progress = {"version": 1, "days": {day(-1): {"ds-lec5": {"state": "done", "at": at}},
                                       day(0): {"fop-h05": {"state": "done", "at": at}, "db-lec6": {"state": "half", "at": at}}}}
    planner._write_json(case.planner_dir / "进度.json", progress)
    runs = sorted((case.planner_dir / "检查").iterdir(), reverse=True)
    if runs:  # board_demo made a finished check run; give it a Moodle calendar event
        planner._write_json(runs[0] / "deadlines.json", [
            {"name": "Lab report 3 due", "course": "Pretend Physics (IMG0002)", "due": f"{day(5)}T18:00:00{zone}",
             "url": "https://www.moodle.tum.de/mod/assign/view.php?id=93", "type": "assign"}])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=fixture.PORT)
    parser.add_argument('--stress', action='store_true', help='85 tasks including 73 carried tasks, in temp files only')
    parser.add_argument('--interrupted', action='store_true', help='With --stress: missing today, stale receipt, unpublished draft')
    parser.add_argument('--today-plan', action='store_true', help='A fictional plan for today and yesterday (README screenshots)')
    args = parser.parse_args()
    if args.interrupted and not args.stress:
        parser.error('--interrupted requires --stress')
    case = fixture.WebTest()
    case.setUp()
    artemis_demo(case)
    board_demo(case)
    focus_demo(case)
    platform_demo(case)
    if args.today_plan:
        today_plan(case)
    if args.stress:
        stress_plan(case)
    if args.interrupted:
        interrupted_plan(case)
    import uvicorn
    try:
        app = fixture.web.create_app(case.tools, token=fixture.TOKEN, port=args.port,
                                     map_path=case.map_path, opener=case.opened.append, planner_dir=case.planner_dir)
        print(f"Offline fictional preview: http://127.0.0.1:{args.port}/#t={fixture.TOKEN}", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)
    finally:
        case.doCleanups()


if __name__ == "__main__":
    main()
