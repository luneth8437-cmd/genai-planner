"""Missed-date check (漏录检查): dates of tests, exams, presentations and registrations that
course pages or staff announcements mention but the check record (检查记录.json) does not have.

Added 2026-11-21 after the course board missed Discrete Structures' short tests 2 and 3 and
Generative AI's presentations: they were on the course pages, but nobody ingested them.

Pure reading: the snapshots of the latest collect run (<planner>\\检查\\<run>\\receipt.json lists
them per course) and 检查记录.json. It never adds items itself — a date in a sentence is only a
lead. Each candidate goes to the daily/nightly task (and the board) to be checked against the
source and then ingested, or dismissed as not an assessment. Dismissals are its only write:

    <planner>\\漏录忽略.json = {"version": 1, "dismissed": {"<id>": {"at", "reason", "course_key",
                                                                   "date", "week_of", "text"}}}

A candidate is one (course, day) — or (course, week) for "week of …" — so one dismissal covers
every sentence naming it. A day counts as recorded only for a matching kind (`COVERED_BY`): an
assignment due that day does not hide an exam announced for it. Student posts on Artemis are ignored; Moodle snapshots are the course
page and the announcement forums, which only staff write.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_lock  # noqa: E402
import planner  # noqa: E402

DISMISSED_FILE = "漏录忽略.json"
RUNS_DIR = "检查"
WINDOW_DAYS = 100        # future dates further away are left for later runs
MAX_SNIPPETS = 3
STAFF_ROLES = ("INSTRUCTOR", "TUTOR", "EDITOR")
_lock = threading.Lock()

# What a lead is about, and which kinds of check-record items already cover it: an assignment
# due that day does not cover an exam announced for the same day.
CATEGORIES = {
    "exam": re.compile(
        r"short\s*-?\s*tests?|bonus\s*-?\s*tests?|kurztests?|zwischentests?|probeklausur|klausur|prüfung|\bexams?\b"
        r"|midterm|mid-term|endterm|end-term|retake|wiederholungs|supervised\s+exercise|\btests?\b", re.I),
    "presentation": re.compile(r"presentations?|präsentation", re.I),
    "quiz": re.compile(r"\bquiz(?:zes)?\b", re.I),
    "registration": re.compile(r"registration|anmeldung|abmeldung", re.I),
    "deadline": re.compile(r"assignment\s*\d|deadline|\bdue\b|abgabe", re.I),
}
COVERED_BY = {
    "exam": {"exam"},                    # short/bonus tests and supervised exercises are recorded as exams
    "presentation": {"project", "exam"},
    "quiz": {"quiz", "exam"},
    "registration": {"registration", "withdrawal"},
    "deadline": {"assignment", "quiz", "project", "registration", "withdrawal", "notice"},
}
KEYWORDS = re.compile("|".join(p.pattern for p in CATEGORIES.values()), re.I)
# "week of 07.12.2026", "weeks of 18.01.2027 and …", "KW 50", "Woche vom 7.12." — not "last week of the lecture period".
WEEK = re.compile(r"\bweeks?\s+(?:of|starting(?:\s+on)?)\s+(?:\w+,?\s+)?\d|\bKW\s?\d|\bWoche\s+(?:vom|ab)\s+\d", re.I)
LIST_ITEM = re.compile(r"^(?:[-*•]|\d{1,2}[.)])\s")
_EN = (r"(?P<mon>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
       r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_DE = r"(?P<mon>januar|jänner|februar|märz|maerz|april|mai|juni|juli|august|september|oktober|november|dezember)"
MONTHS = {"jan": 1, "feb": 2, "mar": 3, "mär": 3, "mae": 3, "apr": 4, "may": 5, "mai": 5, "jun": 6, "jul": 7,
          "aug": 8, "sep": 9, "oct": 10, "okt": 10, "nov": 11, "dec": 12, "dez": 12, "jän": 1}
DATES = (
    re.compile(r"\b(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})\b"),
    re.compile(r"(?<![\d.])(?P<d>\d{1,2})\.\s?(?P<m>\d{1,2})\.(?:\s?(?P<y>\d{4}|\d{2})(?!\d))?"),
    re.compile(r"\b" + _EN + r"\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s*(?P<y>\d{4}))?", re.I),
    re.compile(r"\b(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _EN + r"\b\.?(?:,?\s*(?P<y>\d{4}))?", re.I),
    re.compile(r"\b(?P<d>\d{1,2})\.\s*" + _DE + r"\b(?:\s+(?P<y>\d{4}))?", re.I),
)


class AuditError(Exception):
    pass


# ---------------------------------------------------------------- finding dates in text (pure)

def _nearest(day: int, month: int, today: date) -> date | None:
    options = []
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            options.append(date(year, month, day))
        except ValueError:
            pass
    return min(options, key=lambda d: abs((d - today).days)) if options else None


def dates_in(line: str, today: date) -> list[date]:
    """Calendar dates written in one line, in order, without repeats (pure)."""
    found = []
    for pattern in DATES:
        for match in pattern.finditer(line):
            parts = match.groupdict()
            if parts.get("mon"):
                word = parts["mon"]
                if word.lower() == "may" and not word[0].isupper():
                    continue  # the verb, not the month
                month = MONTHS.get(word.lower()[:3])
            else:
                month = int(parts["m"])
            if not month or not 1 <= month <= 12:
                continue
            year = parts.get("y")
            try:
                if year:
                    value = date(int(year) + (2000 if len(year) == 2 else 0), month, int(parts["d"]))
                else:
                    value = _nearest(int(parts["d"]), month, today)
            except ValueError:
                continue
            if value and (match.start(), value) not in found:
                found.append((match.start(), value))
    result = []
    for _, value in sorted(found, key=lambda pair: pair[0]):
        if value not in result:
            result.append(value)
    return result


def leads(text: str, today: date, *, title: str = "") -> list[dict]:
    """[{date, week_of, text}] for lines that name a date in a test/exam/registration context.

    The context is the line itself and the post title, plus for list items the line that
    introduces the list ("The dates for these tests are as follows:").
    """
    lines = [line.strip() for line in text.splitlines()]
    found = []
    for index, line in enumerate(lines):
        if not line:
            continue
        days = dates_in(line, today)
        if not days:
            continue
        intro = ""
        if LIST_ITEM.match(line):
            j = index - 1
            while j >= 0 and (not lines[j] or LIST_ITEM.match(lines[j])):
                j -= 1
            if j >= 0:
                intro = lines[j]
        context = " ".join((title, intro, line))
        if not KEYWORDS.search(context):
            continue
        week = bool(WEEK.search(line))
        snippet = line if KEYWORDS.search(line) or not intro else f"{intro} … {line}"
        kinds = categories(line) or categories(context)
        for day in days:
            start = day - timedelta(days=day.weekday()) if week else day
            found.append({"date": start, "week_of": week, "text": snippet[:300], "kinds": kinds})
    return found


def categories(text: str) -> list[str]:
    """The lead categories a text names (pure). With a registration, "deadline" says when, not
    what: an assignment due that day must not cover "Exam registration deadline"."""
    found = [name for name, pattern in CATEGORIES.items() if pattern.search(text)]
    return [n for n in found if n != "deadline"] if "registration" in found else found


# ---------------------------------------------------------------- snapshots and the check record

def latest_run(root) -> Path | None:
    """The newest collect run that finished (has receipt.json)."""
    folder = Path(root) / RUNS_DIR
    if not folder.is_dir():
        return None
    runs = sorted((p for p in folder.iterdir() if p.is_dir() and re.match(r"\d{4}-\d{2}-\d{2}_", p.name)), reverse=True)
    return next((p for p in runs if (p / "receipt.json").is_file()), None)


def _texts(run: Path):
    """(course_key, text, title, url) for the course pages, announcements and staff posts of one run."""
    receipt = json.loads((run / "receipt.json").read_text(encoding="utf-8"))
    for page in receipt.get("pages") or []:
        key = page.get("course_key")
        if not isinstance(key, str):
            continue
        for raw in page.get("paths") or []:
            path = Path(raw)
            if path.parent.resolve() != run.resolve() or not path.is_file():
                continue  # only files of this run
            name = path.name
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (match := re.fullmatch(r"moodle-(\d+)-page\.json", name)):
                yield key, data.get("text") or "", "", f"https://www.moodle.tum.de/course/view.php?id={match.group(1)}"
            elif (match := re.fullmatch(r"moodle-\d+-discussion-(\d+)\.json", name)):
                yield key, data.get("text") or "", data.get("title") or "", \
                    f"https://www.moodle.tum.de/mod/forum/discuss.php?d={match.group(1)}"
            elif re.fullmatch(r"artemis-\d+-channel-\d+-posts-\d+\.json", name):
                for post in data.get("posts") or []:
                    for entry in [post, *(post.get("answers") or [])]:
                        if str(entry.get("author_role") or "").upper() in STAFF_ROLES:
                            yield key, entry.get("content") or "", post.get("title") or "", post.get("url") or ""


def _recorded(grouped: dict) -> dict:
    """course_key → {day: kinds of the items on it} the check record has (exact, day-only or whole weeks)."""
    import course_board
    days = {}
    for item in grouped.values():
        covered = days.setdefault(item.get("course_key"), {})
        span = set()
        due = course_board._parse(item.get("due_at"))
        if due:
            span.add(planner.berlin_now(due).date())
        start = course_board._date_only(item.get("raw_due"))
        if start:
            week = bool(course_board.WEEK_OF.match(item["raw_due"]))
            span.update(start + timedelta(days=n) for n in range(7 if week else 1))
        for day in span:
            covered.setdefault(day, set()).add(item.get("kind"))
    return days


def _covered(lead_kinds, span, recorded) -> bool:
    """Covered when a day of the lead has an item of a kind matching one of the lead's categories."""
    wanted = set().union(*(COVERED_BY[k] for k in lead_kinds))
    return any(recorded.get(day, set()) & wanted for day in span)


def _id(key, day, week):
    return hashlib.sha256(f"{key}|{day.isoformat()}|{int(week)}".encode()).hexdigest()[:12]


def load_dismissed(root) -> dict:
    path = Path(root) / DISMISSED_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "dismissed": {}}
    except (OSError, UnicodeDecodeError, ValueError):
        raise AuditError("Could not read the dismissed dates file. Existing records are safe.")
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("dismissed"), dict):
        raise AuditError("Unrecognized dismissed dates format. Existing records are safe.")
    return data


def audit(root, *, grouped=None, now=None, run=None) -> dict:
    """Dates the latest snapshots mention that neither the check record nor a dismissal covers."""
    root = Path(root)
    today = planner.berlin_now(now).date()
    run = run or latest_run(root)
    if run is None:
        return {"run": None, "candidates": [], "note": "还没有检查快照。"}
    if grouped is None:
        import study_check
        grouped = study_check.grouped(study_check.read(root))
    covered = _recorded(grouped)
    dismissed = load_dismissed(root)["dismissed"]
    candidates = {}
    for key, text, title, url in _texts(run):
        for lead in leads(text, today, title=title):
            day, week = lead["date"], lead["week_of"]
            last = day + timedelta(days=6 if week else 0)
            if last < today or day > today + timedelta(days=WINDOW_DAYS):
                continue
            span = {day + timedelta(days=n) for n in range(7 if week else 1)}
            if _covered(lead["kinds"], span, covered.get(key, {})):
                continue
            ident = _id(key, day, week)
            if ident in dismissed:
                continue
            candidate = candidates.setdefault(ident, {"id": ident, "course_key": key, "date": day.isoformat(),
                                                      "week_of": week, "sources": []})
            if len(candidate["sources"]) < MAX_SNIPPETS and all(s["text"] != lead["text"] for s in candidate["sources"]):
                candidate["sources"].append({"text": lead["text"], "url": url})
    ordered = sorted(candidates.values(), key=lambda c: (c["date"], c["course_key"]))
    return {"run": run.name, "candidates": ordered}


def dismiss(root, ids, reason, *, now=None) -> dict:
    """Mark candidates of the current audit as "not an assessment"; returns what was dismissed."""
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
        raise AuditError("Enter a reason of up to 200 characters.")
    if not ids or any(not isinstance(i, str) or not re.fullmatch(r"[0-9a-f]{12}", i) for i in ids):
        raise AuditError("Invalid date ID.")
    root = Path(root)
    current = {c["id"]: c for c in audit(root, now=now)["candidates"]}
    unknown = [i for i in ids if i not in current]
    if unknown:
        raise AuditError(f"These dates are no longer in the review list ({', '.join(unknown)}).")
    at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    with _lock, local_lock.directory_lock(root / DISMISSED_FILE, wait=True):
        data = load_dismissed(root)
        for ident in ids:
            c = current[ident]
            data["dismissed"][ident] = {"at": at, "reason": reason.strip(), "course_key": c["course_key"],
                                        "date": c["date"], "week_of": c["week_of"], "text": c["sources"][0]["text"][:300]}
        try:
            planner._write_json(root / DISMISSED_FILE, data)
        except planner.PlanError as exc:
            raise AuditError(str(exc)) from None
    return {"dismissed": list(ids)}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="漏录检查：课程主页和老师公告里提到、但检查记录里没有的日期")
    parser.add_argument("--root", type=Path, default=planner.DEFAULT_DIR)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="列出可能漏录的日期（只读）")
    p = commands.add_parser("dismiss", help="核对原文后，把不是考核的标为忽略")
    p.add_argument("ids", nargs="+")
    p.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        result = audit(args.root) if args.command == "list" else dismiss(args.root, args.ids, args.reason)
    except (AuditError, ValueError, OSError) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, AuditError) else "漏录检查未完成；文件未改动。"},
                         ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
