"""冲突检测规则引擎：调课通知进来后，自动发现受影响的既有安排。

    python -I conflict_engine.py detect [--out 冲突报告.json]
    python -I conflict_engine.py init
    python -I conflict_engine.py ingest --input 运行/inputs/调课通知.json
    python -I conflict_engine.py ack <冲突编号> ...
    python -I conflict_engine.py commute-init
    python -I conflict_engine.py commute-check
    python -I conflict_engine.py commute-show
    python -I conflict_engine.py commute-import --input 通勤测量值.json

数据都在 <学习根目录>/Planner/（与 计划/、检查记录.json 同级）：
    安排基线.json   固定课表、地点、组别、学期、特殊日期（用户维护 / init 生成模板）
    通勤时间.json   地点对的步行/骑车分钟数（离线参考表，见 commute.py）
    变更.json       归一化后的调课通知（由公告解读、邮件或队友的实体对齐模块写入）
    冲突回执.json   网页上「标记已处理」的记录（本模块唯一会写的文件）

设计原则（与 AGENTS.md 一致）：
  * detect() 是确定性纯函数：不联网、不调 LLM、不读凭据、不写文件；
  * 网页 GET /api/conflicts 只调用 report()，打开页面绝不产生写入；
  * 引擎只提议，不改写计划。写回计划属于每晚任务 / 排程器，且需用户确认；
  * 每条冲突带 evidence（来源、链接、原文、身份）与中文解释；
  * 冲突 id 由内容摘要生成，重复运行不重复提醒。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import commute
import planner

TIMEZONE = "Europe/Berlin"
BUFFER_MINUTES = 20          # 没配置通勤表时退回的固定缓冲
CONFIDENCE_FLOOR = 0.6       # 低于此值只报「待确认」
DAY_START, DAY_END = 7 * 60, 22 * 60   # 睡眠硬约束
LEDGER = "安排基线.json"
COMMUTE = commute.COMMUTE_FILE
CHANGES = "变更.json"
RECEIPTS = "冲突回执.json"
SOURCE = re.compile(r"(moodle|artemis|tumonline|gmail):[\w-]+")
HOSTS = {"www.moodle.tum.de", "artemis.tum.de", "campus.tum.de", "mail.google.com"}
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

RULES = {
    "R0_UNCERTAIN_INPUT": "信息不全 / 低置信 / 非官方来源，只报待确认",
    "R1_TIME_OVERLAP": "调课后的时段与既有安排时间重叠",
    "R2_COMMUTE": "相邻两节在不同地点，间隔小于步行/骑车通勤时间（按地点对查表）",
    "R3_SOURCE_CONFLICT": "同一课次被多个来源给出不同的新安排",
    "R4_ANCHOR_BROKEN": "依赖该课次的任务仍锚在原来的日期",
    "R5_DEADLINE_INVERSION": "该课次对应的作业/测验截止早于新的上课时间",
    "R6_RECURRENCE": "整学期生效的调课在某一周产生新的重叠",
    "R8_HARD_CONSTRAINT": "新时间落在睡眠 / 休息日 / 学期之外",
}


class ConflictError(planner.PlanError):
    """输入或状态有问题；网页接口会转成可读的 400。"""


# ---------------------------------------------------------------- 基础工具

def _minutes(value, what="Time"):
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        raise ConflictError(f"{what} must use HH:MM, got {value!r}.")
    h, m = value.split(":")
    return int(h) * 60 + int(m)


def _day(value, what="Date"):
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise ConflictError(f"{what} must use YYYY-MM-DD, got {value!r}.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ConflictError(f"{what} is not a valid date ({value!r}).") from exc


def _digest(parts):
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _interval(slot, what="Time slot"):
    start, end = _minutes(slot.get("start"), f"{what} start"), _minutes(slot.get("end"), f"{what} end")
    if end <= start:
        raise ConflictError(f"{what} must end after it starts.")
    return start, end


def _overlap(a, b):
    """半开区间 [start, end)：10:00-12:00 与 12:00-14:00 不算冲突。"""
    return a[0] < b[1] and b[0] < a[1]


def _week_index(day, semester_start):
    return (day - semester_start).days // 7 + 1


def _shown(day, slot):
    return f"{day.isoformat()} {slot['start']}–{slot['end']}"


def _safe(data):
    """敏感字段一律拒绝；转成 ConflictError，网页接口也能给出可读的 400。"""
    try:
        planner.assert_safe_data(data)
    except planner.PlanError as exc:
        raise ConflictError(str(exc)) from None


def _url(value, source):
    """只保留 https 且站点在白名单内的链接；不存 token / 私密日历地址。"""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 500:
        raise ConflictError("Invalid source link.")
    from urllib.parse import urlsplit, parse_qsl
    p = urlsplit(value)
    if (p.scheme != "https" or p.hostname not in HOSTS or p.port not in (None, 443)
            or p.username or p.password
            or re.search(r"token|sesskey|secret|password|cookie", value, re.I)
            or any(re.search(r"token|sesskey|secret", k, re.I) for k, _ in parse_qsl(p.query))):
        raise ConflictError("The source link is outside the permitted sites.")
    return value


# ---------------------------------------------------------------- 输入校验

def normalize_change(raw):
    if not isinstance(raw, dict):
        raise ConflictError("A timetable change must be an object.")
    _safe(raw)
    required = ("id", "course_key", "type", "scope", "original", "source")
    if any(not raw.get(k) for k in required):
        raise ConflictError(f"Missing change fields {[k for k in required if not raw.get(k)]}.")
    if raw["type"] not in ("reschedule", "cancel", "relocate", "mode_change"):
        raise ConflictError(f"Unknown change type {raw['type']!r}.")
    if raw["scope"] not in ("once", "from_now_on", "whole_semester"):
        raise ConflictError(f"Unknown change scope {raw['scope']!r}.")
    if not isinstance(raw["source"], str) or not SOURCE.fullmatch(raw["source"]):
        raise ConflictError("The source must begin with moodle:, artemis:, tumonline:, or gmail:.")
    for key in ("original", "new"):
        slot = raw.get(key)
        if not slot:
            if key == "new":
                continue  # 允许缺新时间，交由 R0 报待确认，绝不猜
            raise ConflictError("The original time slot is missing.")
        if not isinstance(slot, dict):
            raise ConflictError(f"{key} must be an object.")
        _day(slot.get("date"), f"{key}.date")
        _interval(slot, key)
    confidence = raw.get("confidence", 1.0)
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1:
        raise ConflictError("confidence must be a number from 0 to 1.")
    result = {
        "id": str(raw["id"]), "course_key": str(raw["course_key"]),
        "title": str(raw.get("title") or raw["course_key"]),
        "type": raw["type"], "scope": raw["scope"],
        "original": dict(raw["original"]),
        "new": dict(raw["new"]) if raw.get("new") else None,
        "group": raw.get("group"), "source": raw["source"],
        "url": _url(raw.get("url"), raw["source"]), "quote": raw.get("quote"),
        "confidence": float(confidence), "confirmed_by": raw.get("confirmed_by", "unknown"),
        "observed_at": raw.get("observed_at"),
        "anchor_tasks": list(raw.get("anchor_tasks") or []),
        "deadlines": list(raw.get("deadlines") or []),
    }
    _safe(result)
    if len(json.dumps(result, ensure_ascii=False)) > 20000:
        raise ConflictError("A change exceeds the size limit.")
    return result


def normalize_commitment(raw):
    if not isinstance(raw, dict):
        raise ConflictError("A commitment must be an object.")
    required = ("id", "type", "title", "start", "end")
    if any(not raw.get(k) for k in required):
        raise ConflictError(f"Missing commitment fields {[k for k in required if not raw.get(k)]}.")
    if raw["type"] not in ("class", "study_block", "deadline", "exam", "personal"):
        raise ConflictError(f"Unknown commitment type {raw['type']!r}.")
    recurrence = raw.get("recurrence", "weekly")
    if recurrence not in ("weekly", "once"):
        raise ConflictError("recurrence must be weekly or once.")
    if recurrence == "once":
        _day(raw.get("date"), "commitment.date")
    weekday = raw.get("weekday")
    if weekday is not None and (not isinstance(weekday, int) or not 0 <= weekday <= 6):
        raise ConflictError("weekday must be between 0 and 6.")
    _interval(raw, "Commitment")
    return {
        "id": str(raw["id"]), "type": raw["type"], "course_key": raw.get("course_key"),
        "title": str(raw["title"]), "date": raw.get("date"), "weekday": weekday,
        "start": raw["start"], "end": raw["end"], "location": raw.get("location"),
        "recurrence": recurrence, "weeks": list(raw.get("weeks") or []),
        "group": raw.get("group"), "anchor_for": list(raw.get("anchor_for") or []),
        "deadline_at": raw.get("deadline_at"),
    }


def active_commitments(commitments, day, semester_start):
    result = []
    for c in commitments:
        if c["recurrence"] == "once":
            if c["date"] == day.isoformat():
                result.append(c)
            continue
        if c["weekday"] is None or c["weekday"] != day.weekday():
            continue
        if c["weeks"] and _week_index(day, semester_start) not in c["weeks"]:
            continue
        result.append(c)
    return result


def superseded(commitment, change):
    """被这次调课替换掉的原安排 —— 不能让它跟「新的自己」冲突。"""
    old = change["original"]
    if commitment["course_key"] != change["course_key"]:
        return False
    if change["group"] and commitment.get("group") and commitment["group"] != change["group"]:
        return False
    if commitment["start"] != old["start"] or commitment["end"] != old["end"]:
        return False
    if commitment["recurrence"] == "once":
        return commitment["date"] == old["date"]
    return commitment["weekday"] == _day(old["date"]).weekday()


def expand(change, semester):
    """返回 [(原日期, 新日期)]；整学期生效的调课要逐周检查。"""
    start, end = _day(semester["start"]), _day(semester["end"])
    if end < start:
        raise ConflictError("The semester end precedes its start.")
    old_day = _day(change["original"]["date"])
    new_day = _day(change["new"]["date"]) if change.get("new") else None
    if change["scope"] == "once":
        return [(old_day, new_day or old_day)]
    first = start if change["scope"] == "whole_semester" else max(old_day, start)
    result, cursor = [], first
    while cursor <= end:
        if cursor.weekday() == old_day.weekday():
            if new_day is not None and new_day.weekday() != old_day.weekday():
                target = cursor + timedelta(days=new_day.weekday() - old_day.weekday())
            else:
                target = cursor
            if target <= end:
                result.append((cursor, target))
        cursor += timedelta(days=1)
    return result


# ---------------------------------------------------------------- 规则输出

def _conflict(rule, severity, change, day, explanation, *, affected=None,
              interval=None, suggestions=None, confidence=None, extra=None):
    part = {"rule": rule, "severity": severity, "change_id": change["id"],
            "course_key": change["course_key"], "date": day.isoformat(),
            "explanation": explanation, "affected": affected or [], "interval": interval,
            "suggestions": suggestions or [],
            "confidence": confidence if confidence is not None else change["confidence"],
            "evidence": {"source": change["source"], "url": change.get("url"),
                         "quote": change.get("quote"), "confirmed_by": change["confirmed_by"]}}
    if extra:
        part.update(extra)
    part["id"] = "cf-" + _digest([rule, change["id"], day, sorted(part["affected"]),
                                  explanation, part["interval"]])
    return part


def _review(change, reason):
    return {"id": "rv-" + _digest([change["id"], reason]),
            "change_id": change["id"], "course_key": change["course_key"], "reason": reason,
            "confidence": change["confidence"], "source": change["source"],
            "url": change.get("url"), "quote": change.get("quote"),
            "explanation": f"{change['title']} · {reason}. Check this change before running detection again."}


# ---------------------------------------------------------------- 纯函数主流程

def detect(changes, commitments, *, semester, special_dates=None,
           commute_table=None, buffer_minutes=BUFFER_MINUTES,
           confidence_floor=CONFIDENCE_FLOOR,
           day_start=DAY_START, day_end=DAY_END):
    """确定性纯函数：输入数据，输出冲突报告。不写盘、不联网、不调 LLM。

    commute_table 传 None 时退回旧的固定缓冲行为（保持向后兼容）；
    传入 commute.normalize() 的结果时，R2 按地点对分别比较步行与骑车。
    """
    special_dates = special_dates or {}
    table = commute_table if commute_table is not None else commute.legacy_table(buffer_minutes)
    semester_start = _day(semester["start"])
    norm_changes = [normalize_change(c) for c in changes]
    norm_commitments = [normalize_commitment(c) for c in commitments]
    conflicts, reviews, opportunities = [], [], []

    # R3：同一课次被多个来源给出不同新安排，且没有唯一的官方更正
    by_original = {}
    for ch in norm_changes:
        key = (ch["course_key"], ch["original"]["date"], ch["original"]["start"], ch.get("group"))
        by_original.setdefault(key, []).append(ch)
    for group in by_original.values():
        variants = {_digest([c["new"]]) for c in group if c["new"]}
        confirmed = [c for c in group if c["confirmed_by"] in ("professor", "tutor")]
        if len(variants) > 1 and len(confirmed) != 1:
            for ch in group:
                reviews.append(_review(ch, "sources give different times and there is no single official correction"))
            continue

    for ch in norm_changes:
        # R0：不确定性门槛
        if ch["type"] != "cancel" and ch["new"] is None:
            reviews.append(_review(ch, "the new time is missing"))
            continue
        if ch["confidence"] < confidence_floor:
            reviews.append(_review(ch, f"extraction confidence {ch['confidence']:.2f} is below {confidence_floor:.2f}"))
            continue
        if ch["confirmed_by"] in ("student", "unknown"):
            reviews.append(_review(ch, "the source is a student report or its role could not be verified"))
            continue

        for old_day, new_day in expand(ch, semester):
            pair = ch["new"] or ch["original"]
            new_interval = _interval(pair)

            # R7：原时段被释放（机会，不是冲突）
            if ch["type"] in ("reschedule", "cancel") and new_day != old_day:
                opportunities.append({"date": old_day.isoformat(),
                                     "interval": list(_interval(ch["original"])),
                                     "course_key": ch["course_key"],
                                     "explanation": (f"{ch['title']} moved from {_shown(old_day, ch['original'])} "
                                                     f"to {_shown(new_day, pair)}, freeing the original time slot.")})

            # R8：硬约束
            if new_day < semester_start or new_day > _day(semester["end"]):
                conflicts.append(_conflict("R8_HARD_CONSTRAINT", "warning", ch, new_day,
                    f"The new time ({_shown(new_day, pair)}) is outside the semester."))
            if new_interval[0] < day_start or new_interval[1] > day_end:
                conflicts.append(_conflict("R8_HARD_CONSTRAINT", "warning", ch, new_day,
                    f"The new time ({_shown(new_day, pair)}) is outside the 07:00–22:00 scheduling window.",
                    interval=list(new_interval)))
            rule = special_dates.get(new_day.isoformat())
            if rule and "不排任务" in str(rule):
                conflicts.append(_conflict("R8_HARD_CONSTRAINT", "warning", ch, new_day,
                    f"The planner excludes {new_day.isoformat()} from class scheduling.",
                    interval=list(new_interval)))

            todays = [c for c in active_commitments(norm_commitments, new_day, semester_start)
                      if not superseded(c, ch)]
            intervals = [(c, _interval(c)) for c in todays]

            # R1：时间重叠
            for c, iv in intervals:
                if _overlap(new_interval, iv):
                    conflicts.append(_conflict("R1_TIME_OVERLAP", "blocking", ch, new_day,
                        f"{ch['title']} ({_shown(new_day, pair)}) now overlaps "
                        f"{c['title']} ({c['start']}–{c['end']}).",
                        affected=[c["id"]], interval=list(new_interval),
                        suggestions=[{"action": "review_manually", "target": c["id"],
                                      "requires_confirm": True,
                                      "note": "Confirm which event has priority before rescheduling."}]))

            # R2：跨地点通勤不可达（步行 / 骑车分别比较；负间隔是重叠，交给 R1）
            for c, iv in intervals:
                if c.get("location") == pair.get("location"):
                    continue
                cases = (
                    (iv[0] - new_interval[1], pair.get("location"), c.get("location"),
                     f"Only {{gap}} min after {_shown(new_day, pair)} to reach "
                     f"{c['title']} ({c['start']}, {c.get('location') or 'location unknown'}). "),
                    (new_interval[0] - iv[1], c.get("location"), pair.get("location"),
                     f"Only {{gap}} min after {c['title']} ends ({c['end']}) to reach "
                     f"{ch['title']} ({pair['start']}, {pair.get('location') or 'location unknown'}). "),
                )
                for gap, src, dst, template in cases:
                    if gap < 0:
                        continue
                    info = commute.lookup(table, src, dst)
                    if info["same"]:
                        continue
                    walk_need = info["walk"] + info["buffer"]
                    bike_need = info["bike"] + info["buffer"]
                    if gap >= walk_need:
                        continue                      # 步行都来得及
                    # 没测量过的数值只提醒、绝不阻断；实测值下「骑车也来不及」才算阻断
                    severity = ("warning" if info["estimated"]
                                else "blocking" if gap < bike_need else "warning")
                    if table["legacy"]:
                        detail = f"This is below the {buffer_minutes} min travel buffer."
                    else:
                        modes = ", ".join(
                            f"{commute.MODE_LABELS[m]} {info[m] + info['buffer']} min "
                            f"({'enough time' if gap >= info[m] + info['buffer'] else 'too little time'})"
                            for m in commute.MODES)
                        detail = (f"{gap} min available. {src or '?'} → {dst or '?'} requires {modes} "
                                  f"(including a {info['buffer']} min buffer).")
                    suggestions = []
                    if not info["estimated"] and gap >= bike_need:
                        suggestions.append({"action": "switch_to_bike", "requires_confirm": True,
                                            "note": f"Confirm whether cycling can cover the route in about {bike_need} min."})
                    elif not info["estimated"]:
                        suggestions.append({"action": "review_manually", "target": c["id"],
                                            "requires_confirm": True,
                                            "note": "Walking and cycling take too long. Confirm which event has priority before rescheduling."})
                    conflicts.append(_conflict(
                        "R2_COMMUTE", severity, ch, new_day,
                        template.format(gap=gap) + detail,
                        affected=[c["id"]], interval=list(new_interval),
                        suggestions=suggestions,
                        extra={"commute": {**info, "gap_minutes": gap,
                                           "walk_needed": walk_need, "bike_needed": bike_need}}))

            # R4：依赖锚点失效
            for task in ch["anchor_tasks"]:
                anchor = _day(task.get("date"), "linked task.date")
                if anchor == old_day and new_day != old_day:
                    conflicts.append(_conflict("R4_ANCHOR_BROKEN", "warning", ch, new_day,
                        f"{task.get('title', task.get('id'))} is still linked to the class on "
                        f"{old_day.isoformat()}. The class moved to {new_day.isoformat()}, so review the timing of the linked work.",
                        affected=[task.get("id")],
                        suggestions=[{"action": "move_task", "target": task.get("id"),
                                      "from": old_day.isoformat(),
                                      "to": (new_day - timedelta(days=1)).isoformat(),
                                      "requires_confirm": True}]))

            # R5：截止倒挂
            for dl in ch["deadlines"]:
                due = _day(dl.get("date"), "deadline.date")
                if due < new_day or (due == new_day and
                                     _minutes(dl.get("time") or "23:59") <= new_interval[0]):
                    conflicts.append(_conflict("R5_DEADLINE_INVERSION", "blocking", ch, new_day,
                        f"{dl.get('title', dl.get('id'))} is due {due.isoformat()}, at or before the new class time "
                        f"({_shown(new_day, pair)}).",
                        affected=[dl.get("id")], interval=list(new_interval)))

            # R6：重复展开产生的冲突标出周次
            if ch["scope"] != "once":
                for cf in conflicts:
                    if cf["change_id"] == ch["id"] and cf["date"] == new_day.isoformat() \
                            and cf["rule"] in ("R1_TIME_OVERLAP", "R2_COMMUTE"):
                        cf["recurrence_week"] = _week_index(new_day, semester_start)

    uniq = {}
    for cf in conflicts:
        uniq.setdefault(cf["id"], cf)
    conflicts = sorted(uniq.values(), key=lambda c: (c["date"], c["rule"], c["id"]))
    reviews = {r["id"]: r for r in reviews}
    opportunities = {_digest(o): o for o in opportunities}
    return {
        "version": 1, "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "timezone": TIMEZONE, "rules": RULES,
        "changes_seen": len(norm_changes), "commitments_seen": len(norm_commitments),
        "summary": {"blocking": sum(c["severity"] == "blocking" for c in conflicts),
                    "warning": sum(c["severity"] == "warning" for c in conflicts),
                    "needs_review": len(reviews), "opportunities": len(opportunities),
                    "by_rule": {rule: sum(c["rule"] == rule for c in conflicts) for rule in RULES}},
        "conflicts": conflicts,
        "needs_review": sorted(reviews.values(), key=lambda r: r["id"]),
        "opportunities": sorted(opportunities.values(), key=lambda o: (o["date"], o["course_key"])),
    }


# ---------------------------------------------------------------- 本地状态（Planner 目录）

def _empty_summary():
    return {"blocking": 0, "warning": 0, "needs_review": 0, "opportunities": 0,
            "by_rule": {rule: 0 for rule in RULES}}


def _read_json(path, what):
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        planner.assert_safe_data(data)
        return data
    except (ValueError, TypeError, OSError, UnicodeError, planner.PlanError):
        raise ConflictError(f"Could not read {what}. The file is damaged or contains sensitive information.") from None


def read_ledger(root):
    data = _read_json(Path(root) / LEDGER, LEDGER)
    if data is None:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("semester"), dict) \
            or not isinstance(data.get("commitments"), list):
        raise ConflictError(f"{LEDGER} must include semester and commitments.")
    _day(data["semester"].get("start"), "Semester start")
    _day(data["semester"].get("end"), "Semester end")
    return data


def _calendar_period(start, end, ledger=None):
    first, last = _day(start, "Timetable start date"), _day(end, "Timetable end date")
    if first > last:
        raise ConflictError("The timetable end date must be on or after the start date.")
    if ledger and (start < ledger["semester"]["start"] or end > ledger["semester"]["end"]):
        raise ConflictError("Choose dates within the semester in the baseline timetable.")
    return first, last


def tumonline_window(root, start, end):
    first, last = _calendar_period(start, end, read_ledger(root))
    today = planner.berlin_now().date()
    # The calendar tool filters relative to a time of day. Pad both ends, then filter by date here.
    before = max(0, (today - first).days) + 2
    after = max(0, (last - today).days) + 2
    if max(before, after) > 400:
        raise ConflictError("The selected dates are outside the range available from TUMonline.")
    return before, after


def _tumonline_commitment(event):
    """Keep only the calendar fields needed by the local conflict rules."""
    if not isinstance(event, dict) or event.get("cancelled"):
        return None
    event_id, course_key = event.get("id"), event.get("module_code")
    if not isinstance(event_id, str) or not event_id.strip() or not isinstance(course_key, str):
        return None
    course_key = course_key.strip().upper()
    if not course_key:
        return None
    try:
        begin, end = (datetime.fromisoformat(event.get(key)) for key in ("start", "end"))
    except (TypeError, ValueError):
        return None
    if begin.tzinfo is not None:
        begin = planner.berlin_now(begin)
    if end.tzinfo is not None:
        end = planner.berlin_now(end)
    start_time, end_time = begin.strftime("%H:%M"), end.strftime("%H:%M")
    if begin.date() != end.date() or start_time >= end_time:
        return None
    locations = event.get("locations")
    places = {p.strip() for p in locations if isinstance(p, str) and p.strip()} if isinstance(locations, list) else set()
    title = event.get("title")
    return {"id": f"tumonline:{event_id.strip()}", "type": "exam" if event.get("exam") else "class",
            "course_key": course_key, "title": title if isinstance(title, str) and title.strip() else course_key,
            "recurrence": "once", "date": begin.date().isoformat(), "start": start_time, "end": end_time,
            "location": next(iter(places)) if len(places) == 1 else None}


def import_tumonline_calendar(root, events, start, end, *, preview=None):
    """Preview or append dated TUMonline commitments without replacing existing rows."""
    if not isinstance(events, list):
        raise ConflictError("Could not read the timetable returned by TUMonline.")
    root = Path(root)
    with planner.planner_lock(root) if preview is not None else nullcontext():
        ledger = read_ledger(root)
        first, _ = _calendar_period(start, end, ledger)
        if ledger is None:
            ledger = {"version": 1, "timezone": TIMEZONE, "semester": {"start": start, "end": end},
                      "special_dates": {}, "commitments": []}
        semester_start = _day(ledger["semester"]["start"])
        existing = [normalize_commitment(c) for c in ledger["commitments"]]
        by_id = {c["id"]: c for c in existing}
        additions = []
        counts = {"existing": 0, "different": 0, "skipped": 0}
        slot_keys = ("course_key", "type", "start", "end")
        for event in events:
            row = _tumonline_commitment(event)
            if row is None:
                counts["skipped"] += 1
                continue
            if not start <= row["date"] <= end:
                continue
            old = by_id.get(row["id"])
            if old:
                same = all(old.get(key) == row[key] for key in (*slot_keys, "date", "location"))
                counts["existing" if same else "different"] += 1
                continue
            active = active_commitments(existing, _day(row["date"]), semester_start)
            matching = next((c for c in active if all(c[key] == row[key] for key in slot_keys)), None)
            if matching:
                different_place = matching.get("location") and row["location"] and matching["location"] != row["location"]
                counts["different" if different_place else "existing"] += 1
                continue
            additions.append(row)
            saved = normalize_commitment(row)
            by_id[saved["id"]] = saved
            existing.append(saved)
        additions.sort(key=lambda c: (c["date"], c["start"], c["id"]))
        _safe(additions)
        fingerprint = _digest([ledger, first.isoformat(), end, additions, counts])
        if preview is None:
            return {"preview": fingerprint, "new": len(additions), "examples": additions[:8], **counts}
        if fingerprint != preview:
            raise ConflictError("The calendar or baseline changed. Preview it again before confirming.")
        if additions:
            ledger["commitments"].extend(additions)
            planner._write_json(root / LEDGER, ledger)
        return {"ok": True, "imported": len(additions), **counts}


def read_changes(root):
    data = _read_json(Path(root) / CHANGES, CHANGES)
    if data is None:
        return []
    items = data.get("changes") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ConflictError(f"{CHANGES} must include a changes list.")
    return items


def read_receipts(root):
    data = _read_json(Path(root) / RECEIPTS, RECEIPTS)
    if data is None:
        return {"version": 1, "acked": {}}
    if not isinstance(data, dict) or not isinstance(data.get("acked"), dict):
        raise ConflictError(f"Invalid review history in {RECEIPTS}.")
    return data


def read_commute(root):
    """只读通勤参考表；没有文件就返回 None（R2 退回旧的固定缓冲）。"""
    data = _read_json(Path(root) / COMMUTE, COMMUTE)
    if data is None:
        return None
    try:
        return commute.normalize(data)
    except planner.PlanError as exc:
        raise ConflictError(f"Invalid travel times in {COMMUTE}. {exc}") from None


def init_commute(root):
    """生成 通勤时间.json 模板；已有文件绝不覆盖。"""
    target = Path(root) / COMMUTE
    if target.exists():
        return {"ok": False, "reason": f"{COMMUTE} 已存在，未覆盖。"}
    template = Path(__file__).resolve().parents[1] / "examples" / "通勤时间.模板.json"
    data = json.loads(template.read_text(encoding="utf-8"))
    with planner.planner_lock(root):
        if target.exists():
            return {"ok": False, "reason": f"{COMMUTE} 已存在，未覆盖。"}
        planner._write_json(target, data)
    return {"ok": True, "path": str(target),
            "hint": "表里是示例/官方手册数值；用 commute-import 把实测的步行、骑车分钟数写进来。"}


def import_commute(root, entries):
    """把实测的地点对合并进通勤表（按地点对去重）。只写 通勤时间.json。"""
    if not isinstance(entries, list) or not entries:
        raise ConflictError("Provide a list with at least one measured route.")
    root = Path(root)
    with planner.planner_lock(root):
        raw = _read_json(root / COMMUTE, COMMUTE) or {}
        base = dict(raw) if isinstance(raw, dict) else {}
        locations = dict(base.get("locations") or {})
        matrix = dict(base.get("matrix") or {})
        aliases = dict(base.get("aliases") or {})
        alias_table = {"aliases": aliases}
        for item in entries:
            if not isinstance(item, dict):
                raise ConflictError("Each travel-time entry must be an object.")
            try:
                a = commute.canonical(item.get("from"), alias_table)
                b = commute.canonical(item.get("to"), alias_table)
            except planner.PlanError as exc:
                raise ConflictError(str(exc)) from None
            if not a or not b or a == b:
                raise ConflictError("Each route must have different from and to locations.")
            locations.setdefault(a, {"name": a})
            locations.setdefault(b, {"name": b})
            matrix[commute.pair_key(a, b)] = {
                "walk": item.get("walk"), "bike": item.get("bike"),
                "source": item.get("source") or base.get("source") or "人工测量",
                "measured_at": item.get("measured_at") or base.get("measured_at"),
            }
        data = {**base, "version": 1, "locations": locations, "aliases": aliases,
                "matrix": matrix,
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds")}
        try:
            commute.normalize(data)
        except planner.PlanError as exc:
            raise ConflictError(f"Invalid travel time. {exc}") from None
        planner._write_json(root / COMMUTE, data)
    return {"ok": True, "pairs": len(matrix), "imported": len(entries)}


def _commute_view(table, ledger, changes):
    """给网页 /api/conflicts 附带的只读通勤信息（不写盘）。"""
    t = table or commute.legacy_table(BUFFER_MINUTES)
    places = set()
    if ledger:
        places |= {c.get("location") for c in ledger["commitments"] if c.get("location")}
    for ch in changes:
        if not isinstance(ch, dict):
            continue
        for key in ("original", "new"):
            slot = ch.get(key)
            if isinstance(slot, dict) and slot.get("location"):
                places.add(slot["location"])
    return {"loaded": table is not None, "file": COMMUTE,
            "source": t["source"], "measured_at": t["measured_at"],
            "modes": [{"id": m, "label": commute.MODE_LABELS[m]} for m in commute.MODES],
            "safety_buffer_minutes": t["safety_buffer_minutes"],
            "fallback_minutes": t["fallback_minutes"],
            "locations": sorted(t["locations"]),
            "rows": commute.rows(t),
            "missing_pairs": commute.missing_pairs(t, places)}


def _settings_special_dates(root):
    """规划设定.md 里写了「不排任务」的日期也作为硬约束；读不到就忽略。"""
    path = Path(root) / "规划设定.md"
    if not path.exists():
        return {}
    try:
        settings = planner.sibling("study_settings").load_settings(path)
    except Exception:
        return {}
    return {day: f"{entry.get('note') or '特殊日期'} 不排任务"
            for day, entry in settings.get("special_dates", {}).items()
            if entry.get("course_minutes") == 0}


def report(root):
    """网页 GET 用：只读，实时计算，不创建也不改写任何文件。"""
    root = Path(root)
    ledger = read_ledger(root)
    changes = read_changes(root)
    table = read_commute(root)
    if ledger is None:
        return {"version": 1, "setup_required": True,
                "hint": "Set up a baseline timetable by importing from TUMonline or running python -I conflict_engine.py init.",
                "rules": RULES, "summary": _empty_summary(),
                "conflicts": [], "needs_review": [], "opportunities": [],
                "commute": _commute_view(table, None, changes),
                "sources": {"ledger": False, "changes": (root / CHANGES).exists(),
                            "receipts": (root / RECEIPTS).exists(),
                            "commute": (root / COMMUTE).exists()}}
    special = dict(_settings_special_dates(root))
    special.update({k: str(v) for k, v in (ledger.get("special_dates") or {}).items()})
    result = detect(changes, ledger["commitments"], semester=ledger["semester"],
                    special_dates=special, commute_table=table)
    acked = read_receipts(root)["acked"]
    for item in result["conflicts"] + result["needs_review"]:
        item["acked"] = item["id"] in acked
        if item["id"] in acked:
            item["acked_at"] = acked[item["id"]]
    result["setup_required"] = False
    result["semester"] = ledger["semester"]
    result["commute"] = _commute_view(table, ledger, changes)
    result["sources"] = {"ledger": True, "changes": (root / CHANGES).exists(),
                         "receipts": (root / RECEIPTS).exists(),
                         "settings": (root / "规划设定.md").exists(),
                         "commute": (root / COMMUTE).exists()}
    result["open"] = {"conflicts": sum(not c["acked"] for c in result["conflicts"]),
                      "needs_review": sum(not r["acked"] for r in result["needs_review"])}
    return result


def ingest(root, changes):
    """把归一化后的调课通知合并进 变更.json（按 id 去重）。写入需用户确认。"""
    if not isinstance(changes, list) or not changes:
        raise ConflictError("Provide a list with at least one timetable change.")
    normalized = [normalize_change(c) for c in changes]
    root = Path(root)
    with planner.planner_lock(root):
        current = {c["id"]: c for c in (read_changes(root) if (root / CHANGES).exists() else [])}
        for item in normalized:
            current[item["id"]] = item
        planner._write_json(root / CHANGES,
                            {"version": 1, "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                             "changes": list(current.values())})
    return {"ok": True, "total": len(current), "imported": len(normalized)}


def ack(root, ids, *, now=None):
    """标记冲突已处理。只写 冲突回执.json，不改计划、不改课表。"""
    if not isinstance(ids, list) or not ids or any(not isinstance(i, str) or not i for i in ids):
        raise ConflictError("Provide a list of conflict IDs.")
    root = Path(root)
    with planner.planner_lock(root):
        snapshot = report(root)
        known = {item["id"] for item in snapshot["conflicts"] + snapshot["needs_review"]}
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise ConflictError(f"These conflict IDs do not exist. No records changed ({unknown[:3]}).")
        receipts = read_receipts(root)
        stamp = (now or datetime.now().astimezone()).isoformat(timespec="seconds")
        for key in ids:
            receipts["acked"][key] = stamp
        planner._write_json(root / RECEIPTS, receipts)
    return {"ok": True, "acked": len(ids)}


def init(root):
    """生成 安排基线.json 模板；已有文件绝不覆盖。"""
    root = Path(root)
    target = root / LEDGER
    if target.exists():
        return {"ok": False, "reason": f"{LEDGER} 已存在，未覆盖。"}
    template = Path(__file__).resolve().parents[1] / "examples" / "安排基线.模板.json"
    data = json.loads(template.read_text(encoding="utf-8")) if template.exists() else _builtin_template()
    with planner.planner_lock(root):
        if target.exists():
            return {"ok": False, "reason": f"{LEDGER} 已存在，未覆盖。"}
        planner._write_json(target, data)
    return {"ok": True, "path": str(target), "hint": "请按自己的课表填写 commitments（含地点和习题组）。"}


def _builtin_template():
    return {"version": 1, "timezone": TIMEZONE,
            "semester": {"start": "2026-10-19", "end": "2027-02-12"},
            "special_dates": {}, "commitments": []}


# ---------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(description="调课通知 → 受影响既有安排（本地、只读站点）")
    parser.add_argument("--root", type=Path, default=planner.DEFAULT_DIR)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("detect", help="计算冲突报告")
    p.add_argument("--out", type=Path, help="另存为报告文件")
    commands.add_parser("init", help=f"生成 {LEDGER} 模板（不覆盖已有文件）")
    p = commands.add_parser("ingest", help="导入归一化后的调课通知")
    p.add_argument("--input", type=Path, required=True)
    p = commands.add_parser("ack", help="标记冲突已处理")
    p.add_argument("ids", nargs="+")
    commands.add_parser("commute-init", help=f"生成 {COMMUTE} 模板（不覆盖已有文件）")
    commands.add_parser("commute-show", help="打印已录入的步行/骑车通勤参考表（只读）")
    commands.add_parser("commute-check", help="列出课表里还没测量通勤时间的地点对（只读）")
    p = commands.add_parser("commute-import", help="合并实测的步行/骑车分钟数")
    p.add_argument("--input", type=Path, required=True)
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        if args.command == "detect":
            result = report(args.root)
            if args.out:
                planner._write_json(args.out, result)
        elif args.command == "init":
            result = init(args.root)
        elif args.command == "ingest":
            payload = json.loads(args.input.read_text(encoding="utf-8"))
            result = ingest(args.root, payload.get("changes", payload) if isinstance(payload, dict) else payload)
        elif args.command == "commute-init":
            result = init_commute(args.root)
        elif args.command == "commute-show":
            result = _commute_view(read_commute(args.root), read_ledger(args.root), read_changes(args.root))
            result = {"loaded": result["loaded"], "source": result["source"],
                      "measured_at": result["measured_at"],
                      "safety_buffer_minutes": result["safety_buffer_minutes"],
                      "fallback_minutes": result["fallback_minutes"],
                      "rows": result["rows"]}
        elif args.command == "commute-check":
            view = _commute_view(read_commute(args.root), read_ledger(args.root), read_changes(args.root))
            result = {"loaded": view["loaded"], "locations": view["locations"],
                      "missing_pairs": view["missing_pairs"],
                      "hint": "按清单在路线规划工具里分别查步行/骑车，再用 commute-import 录入。"}
        elif args.command == "commute-import":
            payload = json.loads(args.input.read_text(encoding="utf-8"))
            entries = payload.get("entries", payload) if isinstance(payload, dict) else payload
            result = import_commute(args.root, entries)
        else:
            result = ack(args.root, args.ids)
    except Exception:
        print(json.dumps({"error": "冲突检测未完成；已有文件保留。请核对输入格式或目录锁。"}, ensure_ascii=False))
        return 1
    if args.command == "detect":
        result = {"summary": result["summary"], "open": result.get("open"),
                  "setup_required": result.get("setup_required"),
                  "hint": result.get("hint"),
                  "top": [{"id": c["id"], "rule": c["rule"], "severity": c["severity"],
                           "explanation": c["explanation"]} for c in result["conflicts"][:8]]}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
