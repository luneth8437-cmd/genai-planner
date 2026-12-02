"""Course board: per course, the dates, lectures (slides) and exercises still to study.

Replaces the generated daily plan as the home page (2026-11-21 the user asked for it:
the assistant cannot judge their level or urgency, so it only lists what exists and
the user decides what to do first). Everything here is read from local files; nothing
talks to Moodle or Artemis and opening the board never logs in:

    <study root>\\课程对照表.md          courses, order, finished courses
    <planner>\\规划设定.md               Chinese course names (optional)
    <planner>\\材料索引.json             synced files (slides, exercise sheets, other)
    <planner>\\检查记录.json             deadlines, tests, registrations, Artemis exercises
    <planner>\\Artemis练习.json          the user's own Artemis ticks (artemis_checks)
    <planner>\\清单进度.json             the user's own ticks for lectures and sheets

Only set_mark() writes: lectures and sheets into 清单进度.json
({"version": 1, "marks": {"<item id>": {"state": "done", "at": ISO}}}), Artemis
exercises into Artemis练习.json, so the Artemis page and the board show the same tick.
Writes are atomic and serialised; a damaged or unknown file is never overwritten.

Item ids are stable across new file versions: a lecture is "m:<course>:slides:<n>",
an exercise sheet "x:<course>:sheet:<n>", a file without a lecture/sheet number
"m:" / "x:" + "<course>:f:<hash of its sync identity>", an Artemis exercise
"a:<artemis course>:<exercise>". A tick stays when the teacher uploads a new version;
the board then says "有新文件" instead of hiding it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import artemis_checks  # noqa: E402
import course_map  # noqa: E402
import local_lock  # noqa: E402
import planner  # noqa: E402

MARKS_FILE = "清单进度.json"
POINTS_FILE = "知识点.json"
MATERIALS_FILE = "材料索引.json"
# Knowledge points stay coarse (2026-11-21 the user: too fine makes the page too busy):
# 2–4 big topics per lecture, short names; enforced when they are written.
MAX_POINTS = 4
MAX_POINT_TITLE = 20
MAX_POINT_DETAIL = 200
POINT_STATES = ("known", "fuzzy", "unknown")   # 会 / 模糊 / 不会
POINT_ID = re.compile(r"^[0-9a-f]{10}$")
SETTINGS_FILE = "规划设定.md"
NEW_DAYS = 7          # a file first seen this recently is "新"
UPCOMING_DAYS = 14    # the strip at the top of the board
# Files listed as lectures or sheets; anything else (yaml, sql, svg …) goes to "其他资料".
DOCUMENTS = {".pdf", ".pptx", ".ppt", ".ipynb", ".zip", ".docx", ".doc"}
# Moodle text snapshots (labels, pages) are kept for the nightly reader, not for studying.
SNAPSHOT = re.compile(r"^(?:label|page) \[\d+\]\.md$", re.I)
# Lecture / sheet numbers, tried in order on the file name without extension, e.g.
# "Slide Set 3 – …", "Tutorial Notes - Tutorial 3", "Lecture S01 - Session 1", "FoP04 - …",
# "DB-L02-ER", "DB_E01-Solution", "ds26w_hn__2_cardinality…", "ds26w-hn-01".
NUMBERS = (
    re.compile(r"(?:lectures?|lec|slide\s*set|slides|chapter|kapitel|tutorial|sheet|blatt|session|woche|week|übung)"
               r"[\s_-]*0*(\d{1,2})(?!\d)", re.I),
    re.compile(r"(?<![A-Za-z])(?:FoP|L|E|S|T)[\s_-]?0*(\d{1,2})(?!\d)"),
    re.compile(r"(?:^|[\s_-])0*(\d{1,2})(?=[\s_.-]|$)"),
)
ARTEMIS_EXERCISE = re.compile(r"^https://artemis\.tum\.de/courses/(\d+)/exercises/(\d+)(?:[/?#]|$)")
ITEM_ID = re.compile(r"^(?:[mx]:[A-Za-z0-9_-]{1,40}:(?:slides|sheet):\d{1,3}"
                     r"|[mx]:[A-Za-z0-9_-]{1,40}:f:[0-9a-f]{16}|a:\d{1,9}:\d{1,12})$")
EXERCISE_KINDS = ("assignment", "quiz", "project")
# A check-record item without an exact time may still know its day: raw_due starting with "YYYY-MM-DD".
DATE_ONLY = re.compile(r"\s*(\d{4}-\d{2}-\d{2})(?!\d)")
WEEK_OF = re.compile(r"\s*\d{4}-\d{2}-\d{2}\s*那周")
# Items with no date at all are still listed ("日期未定") when they are a test, registration or project.
UNDATED_KINDS = ("exam", "registration", "withdrawal", "project")
_lock = threading.Lock()


class BoardError(Exception):
    pass


# ---------------------------------------------------------------- small helpers

def _now(now=None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _parse(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _date_only(raw):
    match = DATE_ONLY.match(raw) if isinstance(raw, str) else None
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def lecture_number(name: str) -> int | None:
    """The lecture or sheet number in a file name, or None (pure)."""
    stem = PureWindowsPath(name).stem
    for pattern in NUMBERS:
        match = pattern.search(stem)
        if match:
            return int(match.group(1))
    return None


def _identity_hash(identity) -> str:
    text = identity if isinstance(identity, str) else json.dumps(identity, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _kind_folder(path: str) -> str:
    parts = PureWindowsPath(path).parts
    lowered = [p.lower() for p in parts]
    if "official" in lowered:
        index = lowered.index("official")
        if index + 1 < len(parts) - 1:
            return parts[index + 1]
    return "Other"


def course_key(entry: dict) -> str:
    return entry["folder"].split(" ", 1)[0]


# ---------------------------------------------------------------- reading the sources

def load_points(root) -> dict:
    """{"version": 1, "items": {<lecture item id>: {material, version, updated_at, points: [...]}}}."""
    path = Path(root) / POINTS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "items": {}}
    except (OSError, UnicodeDecodeError, ValueError):
        raise BoardError("The concept file (知识点.json) could not be read. Existing entries are safe.")
    if (not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("items"), dict)
            or any(not isinstance(v, dict) or not isinstance(v.get("points"), list) for v in data["items"].values())):
        raise BoardError("Unrecognized concept file format. Existing entries are safe.")
    return data


def load_marks(root) -> dict:
    path = Path(root) / MARKS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "marks": {}}
    except (OSError, UnicodeDecodeError, ValueError):
        raise BoardError("The board progress file (清单进度.json) could not be read. Existing entries are safe.")
    if (not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("marks"), dict)
            or any(not isinstance(v, dict) for v in data["marks"].values())):
        raise BoardError("Unrecognized board progress format. Existing entries are safe.")
    return data


def _course_names(root, warnings) -> dict:
    """course_key → Chinese name from 规划设定.md (optional: without it the English name is used)."""
    path = Path(root) / SETTINGS_FILE
    if not path.exists():
        return {}
    try:
        import study_settings
        return {k: v["name"] for k, v in study_settings.load_settings(path)["courses"].items() if v.get("name")}
    except (ValueError, OSError, KeyError, TypeError):
        warnings.append("Could not read the planning settings. Showing course names from the course map.")
        return {}


def _materials(root, warnings) -> list[dict]:
    path = Path(root) / MATERIALS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        warnings.append("Sync course materials to see slides and exercises here.")
        return []
    except (OSError, UnicodeDecodeError, ValueError):
        warnings.append("Could not read the materials index. Slides and exercises are unavailable.")
        return []
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("items"), dict):
        warnings.append("Unrecognized materials index format. Slides and exercises are unavailable.")
        return []
    by_place = {}
    for item in data["items"].values():
        if (not isinstance(item, dict) or not item.get("current") or not isinstance(item.get("path"), str)
                or not isinstance(item.get("course_key"), str)):
            continue
        place = os.path.normcase(item["path"])
        kept = by_place.get(place)
        # One file shared by two sources (Entrepreneurship readings) is listed once. An index written
        # before 2026-11-27 can also hold an old version still marked current at the new version's
        # path: keep the one whose content matches the file on disk (only such collisions are hashed).
        if kept is None:
            by_place[place] = item
        elif not _matches_disk(kept) and _matches_disk(item):
            by_place[place] = item
    return list(by_place.values())


def _matches_disk(item) -> bool:
    try:
        if os.path.getsize(item["path"]) != item.get("size"):
            return False
        digest = hashlib.sha256()
        with open(item["path"], "rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest() == item.get("sha256")
    except (OSError, TypeError):
        return False


def _checks(root, warnings) -> tuple[dict, dict]:
    """({key: grouped item}, raw sources) from 检查记录.json; empty with a warning when unreadable."""
    try:
        import study_check
        data = study_check.read(root)
        return study_check.grouped(data), data["sources"]
    except (ValueError, OSError):
        warnings.append("Could not read the check records. Deadlines and Artemis exercises are unavailable.")
        return {}, {}


def _artemis_ticks(root, warnings) -> dict:
    try:
        checks = artemis_checks.load(root)["checks"]
    except artemis_checks.CheckError as exc:
        warnings.append(str(exc))
        return {}
    return {k: v for k, v in checks.items() if isinstance(v, dict)}


# ---------------------------------------------------------------- building the board

def _file_view(item, now) -> dict:
    path = item["path"]
    local_path = Path(path)
    first = _parse(item.get("first_seen"))
    return {"name": PureWindowsPath(path).name, "path": path, "folder": str(local_path.parent),
            "material": item.get("id"), "status": item.get("status"),
            "pages": item.get("page_count") if isinstance(item.get("page_count"), int) else None,
            "first_seen": item.get("first_seen"), "updated_at": item.get("updated_at"),
            "new": bool(first and now - first <= timedelta(days=NEW_DAYS)),
            "missing": not local_path.is_file()}


def _mark_state(item, marks):
    mark = marks.get(item["id"])
    item["done"] = bool(mark and mark.get("state") == "done")
    item["done_at"] = mark.get("at") if item["done"] else None
    newest = max((_parse(f["first_seen"]) for f in item.get("files", []) if _parse(f["first_seen"])), default=None)
    done_at = _parse(item["done_at"])
    item["new"] = not item["done"] and any(f["new"] for f in item.get("files", []))
    item["changed_since_done"] = bool(item["done"] and newest and done_at and newest > done_at)


def _groups(files, key, kind, prefix, marks, now) -> list[dict]:
    """Lecture or sheet rows: files sharing a number form one row, the others one row each."""
    numbered, single = {}, []
    for item in sorted(files, key=lambda i: (i.get("first_seen") or "", i["path"])):
        number = lecture_number(item["path"])
        if number is None:
            single.append(item)
        else:
            numbered.setdefault(number, []).append(item)
    label = "Lecture {}" if kind == "slides" else "Exercise {}"
    rows = [{"id": f"{prefix}:{key}:{kind}:{number}", "kind": kind, "number": number,
             "label": label.format(number), "files": [_file_view(i, now) for i in items]}
            for number, items in sorted(numbered.items())]
    rows += [{"id": f"{prefix}:{key}:f:{_identity_hash(i.get('identity') or i['path'])}", "kind": kind,
              "number": None, "label": PureWindowsPath(i["path"]).stem, "files": [_file_view(i, now)]}
             for i in single]
    for row in rows:
        _mark_state(row, marks)
    return rows


def _attach_points(rows, points, marks) -> None:
    """Knowledge points of each lecture row with the user's marks; None means not written yet."""
    for row in rows:
        entry = points.get(row["id"])
        if entry is None:
            row["points"], row["points_stale"] = None, False
            continue
        updated = _parse(entry.get("updated_at"))
        current = {f["material"] for f in row["files"]}
        newer = any(_parse(f["first_seen"]) and updated and _parse(f["first_seen"]) > updated for f in row["files"])
        row["points_stale"] = entry.get("material") not in current or newer
        row["points"] = []
        for point in entry["points"]:
            mark = marks.get("p:" + point["id"]) or {}
            state = mark.get("state") if mark.get("state") in POINT_STATES else None
            row["points"].append({**point, "state": state, "state_at": mark.get("at") if state else None})


def _point_counts(rows) -> dict:
    counts = {"known": 0, "fuzzy": 0, "unknown": 0, "unmarked": 0, "total": 0}
    for row in rows:
        for point in row.get("points") or []:
            counts[point["state"] or "unmarked"] += 1
            counts["total"] += 1
    return counts


def _date_view(item, names, ticks) -> dict:
    view = {k: item.get(k) for k in ("key", "title", "kind", "due_at", "url", "completed", "details", "source", "raw_due")}
    view["course_key"] = item.get("course_key")
    view["course"] = names.get(item.get("course_key")) or item.get("course_key")
    view["conflict"] = item.get("conflict") or []
    match = ARTEMIS_EXERCISE.match(item.get("url") or "")
    if match:
        view["done"] = f"{int(match.group(1))}:{int(match.group(2))}" in ticks
    return view


# Words that say nothing about *which* assessment a title means.
_GENERIC_TITLE = re.compile(
    r"\b(?:exams?|tests?|klausur|prüfung|date|datum|termin|time|zeit|the|of|on|and|und|der|die|das|am)\b"
    r"|考试|日期|时间|时刻|具体|待定|公布|正式|课程|已确认", re.I)


def _title_marks(view) -> set:
    """What tells one assessment's title from another's: Latin words and digits, and single CJK
    characters, without the course code, the course name and generic words (pure)."""
    text = view.get("title") or ""
    for name in (view.get("course_key"), view.get("course")):
        if name:
            text = text.replace(name, " ")
    text = re.sub(r"[（(][^）)]*[）)]", " ", text)          # notes: "（已确认12:15，C.0.50）"
    text = re.sub(r"[A-Z]{2,}\d{3,}", " ", text)
    # "Test1", "离散结构Short" → separate words, so generic words are found.
    text = re.sub(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])|(?<=[一-鿿])(?=[a-zA-Z])|(?<=[a-zA-Z])(?=[一-鿿])",
                  " ", text)
    text = _GENERIC_TITLE.sub(" ", text.lower())
    return set(re.findall(r"[a-zäöüß]+|\d+", text)) | set(re.findall(r"[一-鿿]", text))


def _same_event(day_only: set, exact: set) -> bool:
    """Titles name the same thing when what is left of them is the same, and not empty: "Final
    exam" and "Final exam resit" are two exams."""
    return bool(day_only) and day_only == exact


def build(root, map_path=course_map.DEFAULT_MAP, *, now=None) -> dict:
    """The whole board (read only)."""
    root, now = Path(root), _now(now)
    warnings = []
    try:
        entries = [e.to_dict() for e in course_map.load_course_map(map_path)]
    except FileNotFoundError:
        entries = []
        warnings.append(f"Course map not found at {map_path}.")
    except (OSError, UnicodeDecodeError):
        entries = []
        warnings.append("Could not read the course map.")
    try:
        marks = load_marks(root)["marks"]
    except BoardError as exc:
        marks = {}
        warnings.append(str(exc))
    try:
        points = load_points(root)["items"]
    except BoardError as exc:
        points = {}
        warnings.append(str(exc))
    chinese = _course_names(root, warnings)
    materials = _materials(root, warnings)
    before = len(warnings)
    grouped, sources = _checks(root, warnings)
    checks_readable = len(warnings) == before
    ticks = _artemis_ticks(root, warnings)

    courses, order = {}, []
    for entry in entries:
        key = course_key(entry)
        if key not in courses:
            courses[key] = {"course_key": key, "name": chinese.get(key) or entry["title"].split(" (")[0],
                            "english": entry["title"], "folder": entry["course_dir"], "completed": entry["completed"],
                            "moodle_ids": [], "artemis_ids": []}
            order.append(key)
        course = courses[key]
        course["completed"] = course["completed"] and entry["completed"]
        for field, ids in (("moodle_id", "moodle_ids"), ("artemis_id", "artemis_ids")):
            if entry[field] and entry[field] not in course[ids]:
                course[ids].append(entry[field])
    names = {k: c["name"] for k, c in courses.items()}
    names.update({k: v for k, v in chinese.items() if k not in names})

    by_course = {}
    for item in materials:
        by_course.setdefault(item["course_key"], []).append(item)

    upcoming, horizon = [], now + timedelta(days=UPCOMING_DAYS)
    today = planner.berlin_now(now).date()
    dates_by_course = {}
    for item in grouped.values():
        if item.get("kind") == "grade":
            continue
        due = _parse(item.get("due_at"))
        view = _date_view(item, names, ticks)
        if due:
            if due < now:
                continue
            view["sort_key"], soon = item["due_at"], due <= horizon
        elif (day := _date_only(item.get("raw_due"))):
            # Only the day is known, e.g. "2026-12-10（具体时刻待公告）", or only the week:
            # "2026-12-14 那周（…）" (the Monday of that week), still listed until that Sunday.
            week = bool(WEEK_OF.match(item["raw_due"]))
            if day + timedelta(days=6 if week else 0) < today:
                continue
            view["date_only"] = day.isoformat()
            if week:
                view["week_of"] = True
            view["sort_key"], soon = f"{day.isoformat()}T23:00:00+00:00", day <= today + timedelta(days=UPCOMING_DAYS)
        elif item.get("kind") in UNDATED_KINDS and item.get("completed") is not True:
            view["undated"], view["sort_key"], soon = True, "9999", False   # "日期未定", listed last
        else:
            continue
        view["soon"] = soon
        dates_by_course.setdefault(item.get("course_key"), []).append(view)
    # A day-only note of something another source already gives with its exact time (same course,
    # kind and Berlin day, e.g. the final exam from the forum and from TUMonline) is shown once.
    # Only when the titles name the same thing: an oral exam with a time must not hide a written
    # exam the same day whose time is not known yet.
    for views in dates_by_course.values():
        exact = {}
        for v in views:
            if v.get("due_at"):
                day = planner.berlin_now(_parse(v["due_at"])).date().isoformat()
                exact.setdefault((v["kind"], day), []).append(_title_marks(v))
        views[:] = [v for v in views if not (v.get("date_only") and not v.get("week_of") and any(
            _same_event(_title_marks(v), other) for other in exact.get((v["kind"], v["date_only"]), [])))]
    for key, views in dates_by_course.items():
        if not (key in courses and courses[key]["completed"]):
            upcoming += [v for v in views if v["soon"]]
    upcoming.sort(key=lambda v: (v["sort_key"], v["title"]))

    result = []
    for key in order:
        course = courses[key]
        if course["completed"]:
            continue
        slides, sheets, other = [], [], []
        for item in by_course.get(key, []):
            name = PureWindowsPath(item["path"]).name
            if SNAPSHOT.match(name):
                continue
            folder = _kind_folder(item["path"]).lower()
            document = PureWindowsPath(name).suffix.lower() in DOCUMENTS
            if folder == "slides" and document:
                slides.append(item)
            elif folder == "exercises" and document:
                sheets.append(item)
            else:
                other.append(item)
        lectures = _groups(slides, key, "slides", "m", marks, now)
        _attach_points(lectures, points, marks)
        exercises = _groups(sheets, key, "sheet", "x", marks, now)
        artemis_rows = []
        for artemis_id in course["artemis_ids"]:
            for item in (sources.get(f"artemis:{artemis_id}") or {}).get("items", []):
                match = ARTEMIS_EXERCISE.match(item.get("url") or "")
                if item.get("kind") not in EXERCISE_KINDS or not match or int(match.group(1)) != artemis_id:
                    continue
                tick = ticks.get(f"{artemis_id}:{int(match.group(2))}")
                artemis_rows.append({"id": f"a:{artemis_id}:{int(match.group(2))}", "kind": "artemis", "number": None,
                                     "label": item["title"], "due_at": item.get("due_at"), "url": item.get("url"),
                                     "details": item.get("details"), "files": [], "done": tick is not None,
                                     "done_at": tick.get("at") if tick else None, "new": False,
                                     "changed_since_done": False})
        exercises += sorted(artemis_rows, key=lambda r: (r["due_at"] or "9999", r["label"]))
        others = sorted((_file_view(i, now) for i in other), key=lambda f: (_kind_folder(f["path"]), f["name"].lower()))
        for view in others:
            view["group"] = _kind_folder(view["path"])
        dates = sorted(dates_by_course.get(key, []), key=lambda v: (v["sort_key"], v["title"]))
        result.append({**{k: course[k] for k in ("course_key", "name", "english", "folder", "moodle_ids", "artemis_ids")},
                       "dates": dates, "slides": lectures, "exercises": exercises, "other": others,
                       "stats": {"slides": {"done": sum(r["done"] for r in lectures), "total": len(lectures)},
                                 "exercises": {"done": sum(r["done"] for r in exercises), "total": len(exercises)},
                                 "points": _point_counts(lectures),
                                 "new": sum(r["new"] for r in lectures + exercises)}})
    # 漏录检查: dates the latest snapshots mention that the check record lacks (date_audit.py).
    missing = []
    if checks_readable:
        try:
            import date_audit
            missing = date_audit.audit(root, grouped=grouped, now=now)["candidates"]
        except Exception:
            warnings.append("Could not review missing dates. Check the latest snapshot and dismissed dates file.")
        for candidate in missing:
            candidate["course"] = names.get(candidate["course_key"]) or candidate["course_key"]
    return {"generated_at": now.isoformat(timespec="seconds"), "upcoming": upcoming, "courses": result,
            "possibly_missing": missing, "warnings": warnings, "new_days": NEW_DAYS, "upcoming_days": UPCOMING_DAYS}


def _find(board, item_id):
    for course in board["courses"]:
        for row in course["slides"] + course["exercises"]:
            if row["id"] == item_id:
                return row
    return None


def set_mark(root, map_path, item_id, done, *, now=None) -> dict:
    """Tick (done=True) or untick one lecture, sheet or Artemis exercise of the board."""
    if not isinstance(item_id, str) or not ITEM_ID.match(item_id):
        raise BoardError("Invalid board item ID.")
    if not isinstance(done, bool):
        raise BoardError("done must be true or false.")
    root = Path(root)
    row = _find(build(root, map_path, now=now), item_id)
    if row is None:
        raise BoardError("This item is no longer on the board. Refresh the page.")
    if row["kind"] == "artemis":
        _, course, exercise = item_id.split(":")
        try:
            checks = artemis_checks.set_done(root, int(course), int(exercise), done, row["label"][:artemis_checks.MAX_TITLE])
        except artemis_checks.CheckError as exc:
            raise BoardError(str(exc)) from None
        entry = checks.get(int(exercise))
        return {"item": item_id, "done": entry is not None, "at": entry.get("at") if entry else None}
    at = _write_mark(root, item_id, "done" if done else None, now)
    return {"item": item_id, "done": done, "at": at}


def _write_mark(root, key, state, now):
    """Set (state) or clear (None) one entry of 清单进度.json; returns its time or None."""
    at = _now(now).isoformat(timespec="seconds")
    with _lock, local_lock.directory_lock(Path(root) / MARKS_FILE, wait=True):
        data = load_marks(root)
        if state:
            data["marks"][key] = {"state": state, "at": at}
        elif data["marks"].pop(key, None) is None:
            return None
        try:
            planner._write_json(Path(root) / MARKS_FILE, data)
        except planner.PlanError as exc:
            raise BoardError(str(exc)) from None
    return at if state else None


# ---------------------------------------------------------------- knowledge points

def point_id(item_id, title) -> str:
    """Stable id of a point: the lecture row and its name, so a rewrite keeps the user's marks."""
    name = re.sub(r"\s+", " ", title.strip()).lower()
    return hashlib.sha256(f"{item_id}|{name}".encode("utf-8")).hexdigest()[:10]


def set_point_mark(root, point, state, *, now=None) -> dict:
    """The user's own judgement of one knowledge point: known / fuzzy / unknown, or None to clear."""
    if not isinstance(point, str) or not POINT_ID.match(point):
        raise BoardError("Invalid concept ID.")
    if state is not None and state not in POINT_STATES:
        raise BoardError("Choose known, fuzzy, unknown, or clear the rating.")
    if not any(p.get("id") == point for entry in load_points(root)["items"].values() for p in entry["points"]):
        raise BoardError("This concept is no longer on the board. Refresh the page.")
    at = _write_mark(root, "p:" + point, state, now)
    return {"point": point, "state": state, "at": at}


def _clean_points(item_id, data, page_count) -> list[dict]:
    if isinstance(data, dict):
        data = data.get("points")
    if not isinstance(data, list) or len(data) > MAX_POINTS:
        raise BoardError(f"知识点必须是列表，每讲最多 {MAX_POINTS} 个（要按大块分，不要细）。空列表表示这份课件不列知识点。")
    result, seen = [], set()
    for raw in data:
        if not isinstance(raw, dict) or set(raw) - {"title", "pages", "detail"}:
            raise BoardError("每个知识点只能有 title、pages、detail。")
        title = raw.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > MAX_POINT_TITLE:
            raise BoardError(f"知识点名称必须是 1–{MAX_POINT_TITLE} 个字。")
        pages = raw.get("pages")
        if pages is not None:
            if (not isinstance(pages, list) or len(pages) != 2 or any(type(p) is not int for p in pages)
                    or not 1 <= pages[0] <= pages[1] or (page_count and pages[1] > page_count)):
                raise BoardError(f"「{title.strip()}」的页码必须是 [起页, 末页]，在课件页数以内。")
        detail = raw.get("detail")
        if detail is not None and (not isinstance(detail, str) or len(detail) > MAX_POINT_DETAIL):
            raise BoardError(f"说明最多 {MAX_POINT_DETAIL} 个字。")
        ident = point_id(item_id, title)
        if ident in seen:
            raise BoardError(f"知识点「{title.strip()}」重复了。")
        seen.add(ident)
        point = {"id": ident, "title": title.strip(), "pages": pages}
        if detail and detail.strip():
            point["detail"] = detail.strip()
        result.append(point)
    return result


def set_points(root, map_path, item_id, material, data, *, now=None) -> dict:
    """Write (replace) the knowledge points of one lecture row, read from one of its current files."""
    root = Path(root)
    row = _find(build(root, map_path, now=now), item_id) if isinstance(item_id, str) else None
    if row is None or row["kind"] != "slides":
        raise BoardError("只有课程清单里的讲次（课件）可以写知识点。")
    file = next((f for f in row["files"] if f["material"] == material), None)
    if file is None:
        raise BoardError("material 必须是这一讲当前的一个课件（材料索引里的编号）。")
    points = _clean_points(item_id, data, file["pages"])
    planner.assert_safe_data(points)
    entry = {"material": material, "file": file["name"], "updated_at": _now(now).isoformat(timespec="seconds"),
             "points": points}
    with _lock, local_lock.directory_lock(root / POINTS_FILE, wait=True):
        stored = load_points(root)
        stored["items"][item_id] = entry
        try:
            planner._write_json(root / POINTS_FILE, stored)
        except planner.PlanError as exc:
            raise BoardError(str(exc)) from None
    return {"item": item_id, **entry}


def points_todo(root, map_path, course=None, *, now=None) -> list[dict]:
    """Lecture rows whose knowledge points are missing or older than their files (for the nightly task)."""
    board = build(root, map_path, now=now)
    rows = []
    for c in board["courses"]:
        if course and c["course_key"] != course:
            continue
        for row in c["slides"]:
            if row["points"] is None or row["points_stale"]:
                rows.append({"item": row["id"], "course_key": c["course_key"], "label": row["label"],
                             "reason": "stale" if row["points"] is not None else "missing",
                             "files": [{k: f[k] for k in ("material", "name", "path", "pages", "status")} for f in row["files"]]})
    return rows


def main(argv=None, *, root=None, map_path=course_map.DEFAULT_MAP) -> int:
    """`planner.py points todo [--course KEY]` / `planner.py points set --item ID --material ID --data FILE`."""
    import argparse
    parser = argparse.ArgumentParser(prog="planner.py points", description="课程清单的知识点（每讲 2–4 个大块）")
    commands = parser.add_subparsers(dest="command", required=True)
    todo = commands.add_parser("todo", help="还没写知识点或课件更新过的讲次")
    todo.add_argument("--course")
    written = commands.add_parser("set", help="写入（替换）一讲的知识点")
    written.add_argument("--item", required=True, help="清单编号，例如 m:INHN0002:slides:5")
    written.add_argument("--material", required=True, help="这一讲课件在材料索引里的编号")
    written.add_argument("--data", type=Path, required=True, help="JSON：[{title, pages:[起页,末页], detail?}]，最多 4 个")
    args = parser.parse_args(argv)
    root = Path(root or planner.DEFAULT_DIR)
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if args.command == "todo":
            result = {"todo": points_todo(root, map_path, args.course)}
        else:
            try:
                data = json.loads(args.data.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise BoardError("--data 文件无法读取或不是 JSON。")
            result = set_points(root, map_path, args.item, args.material, data)
    except BoardError as exc:
        result = {"error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if "error" not in result else 1
