"""Turn one structured source observation into a comparable planner record."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta, timezone

from planner_runtime import berlin_now

ZONE = "Europe/Berlin"
UTC = timezone.utc


def text_key(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.findall(r"[^\W_]+", value))


MONTHS = {
    name: number
    for number, names in enumerate((
        "january jan januar", "february feb februar", "march mar märz mär maerz",
        "april apr", "may mai", "june jun juni", "july jul juli", "august aug",
        "september sep sept", "october oct oktober okt", "november nov",
        "december dec dezember dez",
    ), 1)
    for name in names.split()
}
MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
WEEKDAYS = (
    "monday tuesday wednesday thursday friday saturday sunday "
    "montag dienstag mittwoch donnerstag freitag samstag sonntag"
).split()
WEEKDAY = "|".join(WEEKDAYS)
DATE_PATTERNS = re.compile(
    rf"^(?:(?P<weekday>{WEEKDAY}),?\s+)?(?:"
    rf"(?P<year_iso>\d{{4}})-(?P<month_iso>\d{{2}})-(?P<day_iso>\d{{2}})|"
    rf"(?P<day_dot>\d{{1,2}})\.(?P<month_dot>\d{{1,2}})\.(?P<year_dot>\d{{4}})|"
    rf"(?P<month_first>{MONTH})\.?\s+(?P<day_after>\d{{1,2}})|"
    rf"(?P<day_first>\d{{1,2}})\.?\s+(?P<month_after>{MONTH})\.?)"
    rf"(?:(?:,\s*|\s+)(?P<year_name>\d{{4}})(?![:\d]))?"
    rf"(?:(?:,\s*|\s+)(?:(?:at|um)\s+)?(?P<clock>\S.*?)\s*)?$"
)
RELATIVE_DATE = re.compile(rf"^(today|tomorrow|heute|morgen|next (?:{WEEKDAY}))"
                           r"(?:\s+(?:(?:at|um)\s+)?(.+))?$")
ISO_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}"
                          r"(?::\d{2}(?:[.,]\d{1,6})?)?(?:Z|[+-]\d{2}:?[0-5]\d)?")
CLOCK = re.compile(r"(\d{1,2})(?::(\d{2})(?::(\d{2}))?)?\s*(am|pm)?")


def _clock(text):
    if text in ("noon", "midnight"):
        return time(12 if text == "noon" else 0)
    match = CLOCK.fullmatch(text.removesuffix(" uhr"))
    if not match:
        raise ValueError
    hour, minute, second, meridiem = match.groups()
    hour = int(hour)
    if meridiem:
        if not 1 <= hour <= 12:
            raise ValueError
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
    elif minute is None:
        raise ValueError
    return time(hour, int(minute or 0), int(second or 0))


def _berlin_local(value):
    # Reuse the planner's Windows fallback as well as IANA timezone data.
    # Only a round trip can distinguish a nonexistent time from an ambiguous one.
    guess = value.replace(tzinfo=UTC)
    offsets = {berlin_now(guess + timedelta(days=days)).utcoffset() for days in (-1, 1)}
    candidates = [berlin_now(guess - offset) for offset in offsets]
    return [candidate for candidate in candidates if candidate.replace(tzinfo=None) == value]


def _parse_date(value, reference):
    relative = RELATIVE_DATE.fullmatch(value)
    if relative:
        if reference is None:
            return None, None, "missing_reference"
        word, clock = relative.groups()
        if word.startswith("next "):
            weekday = WEEKDAYS.index(word[5:]) % 7
            days = (weekday - reference.weekday()) % 7 or 7
        else:
            days = int(word in ("tomorrow", "morgen"))
        return reference + timedelta(days=days), clock, None

    match = DATE_PATTERNS.fullmatch(value)
    if not match:
        return None, None, "unrecognized_date"
    parts = match.groupdict()
    year = parts["year_iso"] or parts["year_dot"] or parts["year_name"]
    if parts["year_name"] and (parts["year_iso"] or parts["year_dot"]):
        return None, None, "unrecognized_date"
    numeric_month = parts["month_iso"] or parts["month_dot"]
    month = int(numeric_month) if numeric_month else MONTHS[parts["month_first"] or parts["month_after"]]
    day = int(parts["day_iso"] or parts["day_dot"] or parts["day_after"] or parts["day_first"])
    issue = None
    if year:
        parsed = date(int(year), month, day)
    elif reference is None:
        return None, None, "missing_year"
    else:
        # Select the nearest occurrence to the notice, including across New Year.
        occurrences = []
        for year in (reference.year - 1, reference.year, reference.year + 1):
            try:
                occurrences.append(date(year, month, day))
            except ValueError:
                continue
        if not occurrences:
            return None, None, "invalid_date"
        occurrences.sort(key=lambda day: abs(day - reference))
        parsed = occurrences[0]
        if len(occurrences) > 1 and abs(parsed - reference) == abs(occurrences[1] - reference):
            return None, None, "ambiguous_year"
        issue = "year_inferred"
    weekday = parts["weekday"]
    if weekday and WEEKDAYS.index(weekday) % 7 != parsed.weekday():
        return None, None, "weekday_mismatch"
    return parsed, parts["clock"], issue


def slash_date_candidates(value: str) -> list[str]:
    """Return valid day/month and month/day interpretations of a date-only value."""
    match = re.fullmatch(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})", value)
    if not match:
        return []
    first, second, year = map(int, match.groups())
    candidates = []
    for month, day in ((second, first), (first, second)):
        try:
            candidate = date(year, month, day).isoformat()
        except ValueError:
            continue
        if candidate not in candidates:
            candidates.append(candidate)
    return candidates


def normalize_time(value, *, reference: date | None = None) -> dict:
    """Return UTC for an instant, or a local date without inventing a time."""
    result = {"raw": value, "at": None, "date": None, "precision": None, "issue": None}
    if value is None or isinstance(value, str) and not value.strip():
        return result
    if not isinstance(value, str):
        return dict(result, issue="invalid_date")
    value = " ".join(unicodedata.normalize("NFKC", value).split())
    candidates = slash_date_candidates(value)
    if len(candidates) > 1:
        return dict(result, issue="ambiguous_date", candidates=candidates)
    if len(candidates) == 1:
        return dict(result, date=candidates[0], precision="date")
    try:
        if ISO_DATETIME.fullmatch(value):
            instant = datetime.fromisoformat(value)
            day, issue = instant.date(), None
        else:
            day, clock, issue = _parse_date(value.casefold(), reference)
            if day is None:
                return dict(result, issue=issue)
            if clock is None:
                return dict(result, date=day.isoformat(), precision="date", issue=issue)
            try:
                instant = datetime.combine(day, _clock(clock))
            except ValueError:
                return dict(result, date=day.isoformat(), precision="date", issue="invalid_time")

        if instant.tzinfo is None:
            candidates = _berlin_local(instant)
            if len(candidates) != 1:
                return dict(result, date=day.isoformat(), precision="date",
                            issue="ambiguous_local_time" if candidates else "nonexistent_local_time")
            instant = candidates[0]
        local = berlin_now(instant)
        return dict(result, at=local.astimezone(UTC).isoformat(),
                    date=local.date().isoformat(), precision="datetime", issue=issue)
    except (ValueError, OverflowError):
        return dict(result, issue="invalid_date")


TASK_TYPES = {
    "assignment": "assignment", "homework": "assignment", "hausaufgabe": "assignment", "作业": "assignment",
    "exercise": "exercise", "problem set": "exercise", "übungsblatt": "exercise", "练习": "exercise",
    "quiz": "quiz", "测验": "quiz", "exam": "exam", "midterm": "exam", "final exam": "exam",
    "mock exam": "practice_exam", "klausur": "exam", "考试": "exam",
    "lecture": "lecture", "vorlesung": "lecture", "tutorial": "tutorial",
    "project": "project", "notice": "notice", "registration": "registration",
    "withdrawal": "withdrawal", "schedule": "schedule", "grade": "grade",
}


class TaskNormalizer:
    def __init__(self, courses=(), *, course_aliases=None, task_type_aliases=None):
        if course_aliases is None:
            course_aliases = {}
        if task_type_aliases is None:
            task_type_aliases = {}
        if not isinstance(course_aliases, dict) or any(
            not isinstance(names, list) or any(not isinstance(name, str) or not text_key(name) for name in names)
            for names in course_aliases.values()
        ):
            raise ValueError("课程别名须为字符串数组。")
        if not isinstance(task_type_aliases, dict) or any(
            not isinstance(aliases, dict) or any(
                not isinstance(kind, str) or not text_key(alias) or not text_key(kind)
                for alias, kind in aliases.items()
            ) for aliases in task_type_aliases.values()
        ):
            raise ValueError("任务类型规则须为别名到类型的映射。")

        self.courses = {}
        self.course_ids = {}
        self.course_names = {}
        for entry in courses:
            key = entry.folder.split()[0]
            identity = (entry.semester, key)
            self.courses.setdefault(identity, entry)
            for source, platform_id in (("moodle", entry.moodle_id), ("artemis", entry.artemis_id)):
                if platform_id is not None:
                    self.course_ids.setdefault((source, str(platform_id)), set()).add(identity)
            for name in (key, entry.folder, entry.title, re.sub(r"\s*\([^()]+\)\s*$", "", entry.title),
                         *course_aliases.get(key, [])):
                if text_key(name):
                    self.course_names.setdefault(text_key(name), set()).add(identity)
        self.task_types = {
            key: {text_key(alias): text_key(kind).replace(" ", "_") for alias, kind in aliases.items()}
            for key, aliases in task_type_aliases.items()
        }

    def _course(self, record):
        platform, _, scope = record["source"].partition(":")
        raw_id = record.get("course_id")
        platform_id = str(raw_id) if raw_id is not None else scope
        if not platform_id.isascii() or not platform_id.isdecimal():
            platform_id = None
        candidates = set(self.course_ids.get((platform, platform_id), ()))
        for field in ("course_key", "module_code", "course"):
            name = record.get(field)
            if not name:
                continue
            named = self.course_names.get(text_key(name), set())
            if candidates and named and not candidates & named:
                return None, "conflicting_course"
            candidates = candidates & named if candidates and named else candidates or set(named)
        if record.get("semester"):
            candidates = {c for c in candidates if text_key(c[0]) == text_key(record["semester"])}
        if not candidates:
            present = any(record.get(field) for field in ("course_id", "course_key", "module_code", "course"))
            return None, "unknown_course" if present else "missing_course"
        if len(candidates) != 1:
            return None, "ambiguous_course"
        return next(iter(candidates)), None

    def _task(self, record, title, course):
        aliases = TASK_TYPES | self.task_types.get(course[1] if course else None, {})
        if course:
            for prefix in sorted(self.course_names, key=len, reverse=True):
                if self.course_names[prefix] == {course} and title.startswith(prefix + " "):
                    title = title[len(prefix) + 1:]
                    break
        terms = "|".join(re.escape(term) for term in sorted(aliases, key=len, reverse=True))
        match = re.search(rf"(?<!\w)({terms})(?:\s+([0-9]{{1,18}})(?!\w)|\b)", title)
        inferred = aliases[match[1]] if match else None
        number = int(match[2]) if match and match[2] else None
        explicit = text_key(record.get("kind") or record.get("task_type") or "")
        kind = aliases.get(explicit, explicit.replace(" ", "_")) if explicit else inferred or "unknown"
        if match:
            label = inferred.replace("_", " ")
            if number is not None:
                label += f" {number}"
            title = title[:match.start()] + label + title[match.end():]
        return title, kind, number

    def normalize(self, record: dict) -> dict:
        """Normalize one observation without merging it with other observations."""
        if not isinstance(record, dict) or any(
            record.get(field) is not None and not isinstance(record[field], str)
            for field in ("source", "title", "course", "course_key", "module_code", "semester",
                          "kind", "task_type", "url", "published_at", "due_at", "raw_due", "start_at", "end_at")
        ) or not (record.get("source") or "").strip() or not (record.get("title") or "").strip():
            raise ValueError("每条记录须提供来源和标题，日期及课程名称须为文本。")
        course, issue = self._course(record)
        issues = {"course": issue} if issue else {}
        title, kind, number = self._task(record, text_key(record["title"]), course)
        if kind == "unknown":
            issues["task_type"] = "unknown_task_type"
        if record.get("task_number") is not None:
            explicit_number = str(record["task_number"])
            if not re.fullmatch(r"[0-9]{1,18}", explicit_number):
                issues["task_number"] = "invalid_task_number"
            elif number is not None and number != int(explicit_number):
                number = None
                issues["task_number"] = "conflicting_task_number"
            else:
                number = int(explicit_number)
        published = normalize_time(record.get("published_at"))
        reference = (date.fromisoformat(published["date"])
                     if published["date"] and not published["issue"] else None)

        times = {"published": published}
        for field in ("due", "start", "end"):
            value = record.get(field + "_at")
            if field == "due" and not value:
                value = record.get("raw_due")
            times[field] = normalize_time(value, reference=reference)
        issues.update({field: value["issue"] for field, value in times.items() if value["issue"]})
        if times["start"]["at"] and times["end"]["at"]:
            if datetime.fromisoformat(times["end"]["at"]) < datetime.fromisoformat(times["start"]["at"]):
                issues["end"] = "end_before_start"
        return {
            "source": record["source"], "source_id": record.get("source_id"), "url": record.get("url"),
            "title": record["title"], "title_key": title, "task_type": kind, "task_number": number,
            "course_key": course[1] if course else None, "semester": course[0] if course else None,
            "course": self.courses[course].folder.split(maxsplit=1)[-1] if course else None,
            "raw_course": {k: record[k] for k in ("course_id", "course_key", "module_code", "course", "semester")
                           if record.get(k) is not None},
            "timezone": ZONE, "times": times, **{field + "_at": value["at"] for field, value in times.items()},
            "raw_due": record.get("raw_due"), "location": record.get("location"),
            "completed": record.get("completed"), "cancelled": record.get("cancelled"),
            "issues": issues, "requires_review": bool(issues),
        }
