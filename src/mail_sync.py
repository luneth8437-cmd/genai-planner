"""Shared read-only mail ingestion, deadline extraction, and local checkpoints."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from task_normalization import normalize_time, text_key

MESSAGE_ID = re.compile(r"[a-f0-9]{16,32}")
TASK = re.compile(r"\b(assignment|exercise|problem set|homework|hausaufgabe|übungsblatt|quiz|exam|klausur)\s*"
                  r"(?:#\s*)?([0-9]{1,4})\b", re.I)
DUE = re.compile(r"\b(?:deadline(?:\s+(?:has\s+been\s+)?extended\s+to|\s+is\s+now)?|"
                 r"due(?:\s+(?:date\s+is|on|by|at))?|submit\s+by|abgabefrist|verlängert\s+bis)"
                 r"(?:\s*[:=]\s*|\s+)(.+)", re.I)
KINDS = {"quiz": "quiz", "exam": "exam", "klausur": "exam"}
LOOKBACK = timedelta(days=14)


class MailSyncError(ValueError):
    pass


def course_names(entries):
    names = {}
    for entry in entries:
        if entry.completed:
            continue
        key = entry.folder.split()[0]
        for label in (key, entry.title, re.sub(r"\s*\([^()]+\)\s*$", "", entry.title)):
            name = text_key(label)
            if name:
                names.setdefault(name, set()).add(key)
    return names


def extract(subject, payload, publication, message_id, names, berlin_now, *, source_url):
    """Accept one numbered task with one explicit and parseable deadline."""
    subject = subject[:400]
    payload = payload[:10000]
    lines = []
    for line in payload.splitlines():
        if re.match(r"^\s*(?:>|[- ]*(?:Forwarded message|Original Message)|On .+wrote:|Am .+schrieb)", line, re.I):
            break
        if line.strip():
            lines.append(line.strip())
    task = TASK.search(subject)
    if not task or len(list(TASK.finditer(subject))) != 1:
        return None
    subject_key = " " + text_key(subject) + " "
    matched = set().union(*(keys for name, keys in names.items() if f" {name} " in subject_key))
    if len(matched) != 1:
        return None
    reference = berlin_now(publication).date()
    deadlines = {}
    for line in [subject, *lines]:
        match = DUE.search(line)
        if match:
            raw = match[1].strip().rstrip(".!")
            parsed = normalize_time(raw, reference=reference)
            if parsed["precision"] or parsed["issue"] == "ambiguous_date":
                identity = parsed["at"] or parsed["date"] or raw
                deadlines[identity] = (raw, parsed)
    if len(deadlines) != 1:
        return None
    raw, parsed = next(iter(deadlines.values()))
    label, task_number = task.groups()
    kind = KINDS.get(label.casefold(), "assignment")
    course, = matched
    return {"title": f"{kind.title()} {int(task_number)}", "course_key": course, "kind": kind,
            "url": source_url, "source_id": message_id,
            "published_at": publication.isoformat(), "raw_due": raw,
            "due_at": parsed["at"] if not parsed["issue"] else None}


def collect(root, client, entries, *, now=None):
    """Look back for late label application, fetch unseen messages, and ingest locally."""
    import planner
    import study_check
    from local_lock import directory_lock

    now = now or datetime.now(timezone.utc)
    since = now - LOOKBACK
    path = Path(root) / "邮件同步记录.json"
    try:
        source = f"{client.provider}:watch-{client.account_key}"
    except (requests.RequestException, KeyError, TypeError, ValueError):
        return {"ok": False, "source": client.provider, "error": "无法读取邮件账户，请检查授权或网络。"}
    with directory_lock(path):
        state = planner._read_json(path, "邮件同步记录")
        if state is None:
            state = {}
        if not isinstance(state, dict):
            raise MailSyncError("邮件同步记录损坏。")
        previous = state.get(source, {})
        if not isinstance(previous, dict):
            raise MailSyncError("邮件同步记录损坏。")
        cutoff = study_check.stamp(since)
        if any(not MESSAGE_ID.fullmatch(key) or not isinstance(value, str)
               for key, value in previous.items()):
            raise MailSyncError("邮件同步记录损坏。")
        seen = {key: value for key, value in previous.items() if value >= cutoff}
        before = set(seen)
        items = []
        skipped = 0
        names = course_names(entries)
        try:
            for message_id in client.ids(since):
                if message_id in seen:
                    continue
                subject, body, published, source_url = client.message(message_id)
                item = extract(subject, body, published, message_id, names, planner.berlin_now, source_url=source_url)
                if item:
                    try:
                        item = study_check.normalize(item, source)
                    except (ValueError, planner.PlanError):
                        item = None
                if item:
                    items.append(item)
                else:
                    skipped += 1
                seen[message_id] = study_check.stamp(now)
        except (requests.RequestException, KeyError, TypeError, ValueError):
            study_check.update(root, [{"source": source, "ok": False,
                                       "error": "邮件读取未完成，请检查网络、文件夹或授权。"}], now=now)
            return {"ok": False, "source": client.provider, "checked": len(seen) - len(before)}
        study_check.update(root, [{"source": source, "ok": True, "items": items}], now=now)
        state[source] = seen
        planner._write_json(path, state)
    return {"ok": True, "source": client.provider, "imported": len(items), "skipped": skipped}
