"""冲突检测规则引擎（纯函数，不写盘、不联网、不调 LLM）。

和仓库原有的 ``conflict_engine`` 分工不同：那一个处理「调课通知 vs 安排基线」，
这里处理**计划本身**和「归一化后的任务」的一致性：

    C1  数据不确定          低置信 / 日期歧义，进人工确认队列（不算冲突）
    C2  时间不合理          截止在凌晨 00:00–05:00（例如考试排在凌晨三点）
    C3  已经过期            未完成且截止早于现在
    C4  重复未合并          同课程、同标题、同截止，却仍是两条
    C5  时间重叠            计划内部、计划与固定课表互相压时间
    C6  截止倒挂            排到的结束时间晚于截止
    C7  Daily study limit exceeded            某天计划分钟数超过每日学习上限
    C8  通勤不可达          相邻两节在不同地点，间隔小于步行/缓冲时间
    C9  容量缺口            This week's work exceeds the available time.（排程器的诚实诊断）
    C10 高优先级被放弃      P4/P5 任务没排进去
    C11 睡眠时间违规        计划块落在 07:00–23:00 之外
    C12 固定安排重叠        课表本身有两节互相重叠（数据问题）

严重度：``blocking`` 表示计划内部矛盾，必须改；``warning`` 表示需要人看，
但不一定错；不确定的数据只进 ``needs_review``，不冒充冲突。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, time, timedelta

from ..core.config import ConflictConfig
from ..core.model import CanonicalTask, Commitment, PlanResult
from ..core.text import similarity, type_family
from ..core.timeutil import (
    clock_minutes, digest, iso_now, local_naive, minutes_clock, overlap, parse_date, week_start_of,
)

CONFLICT_RULES = {
    "C1_REVIEW": "Confirm uncertain task details before scheduling.",
    "C2_IMPLAUSIBLE_TIME": "The deadline or exam time falls overnight.",
    "C3_PAST_DUE": "The task is still open after its deadline.",
    "C4_DUPLICATE_UNMERGED": "Two entries may refer to the same task.",
    "C5_TIME_OVERLAP": "Scheduled tasks or fixed commitments overlap.",
    "C6_DEADLINE_LATE": "The scheduled end is after the deadline.",
    "C7_DAILY_OVERLOAD": "Planned work exceeds the daily limit.",
    "C8_COMMUTE_GAP": "Consecutive events allow too little travel time.",
    "C9_CAPACITY_DEFICIT": "This week's work exceeds the available time.",
    "C10_HIGH_PRIORITY_DROPPED": "A high-priority task could not be scheduled.",
    "C11_OUTSIDE_WAKING": "Work is planned outside available hours.",
    "C12_COMMITMENT_OVERLAP": "Fixed commitments overlap.",
}


def task_deadline(task: CanonicalTask) -> datetime | None:
    """把 due_at / due_date 变成柏林本地 datetime；只有日期时按当天 23:59。"""
    if task.due_at:
        try:
            return local_naive(task.due_at)
        except (TypeError, ValueError):
            pass
    if task.due_date:
        try:
            return datetime.combine(parse_date(task.due_date), time(23, 59))
        except (TypeError, ValueError):
            return None
    return None


def _conflict(rule: str, severity: str, title: str, detail: str, *, affected=(),
              date: str | None = None, evidence=(), suggestions=(), confidence: float = 1.0,
              extra: dict | None = None) -> dict:
    data = {"id": "", "rule": rule, "severity": severity, "title": title, "detail": detail,
            "affected": list(affected), "evidence": list(evidence),
            "suggestions": list(suggestions), "confidence": confidence,
            "date": date, "explanation": detail}
    data["id"] = "cf-" + digest([rule, date, sorted(map(str, affected)), detail])
    if extra:
        data.update(extra)
    return data


def _task_evidence(task: CanonicalTask) -> list[dict]:
    return [{"source": item.source, "url": item.url, "confidence": item.confidence,
             "confirmed_by": item.confirmed_by} for item in task.evidence]


def _week_datetime(week_start: str, absolute_minutes: int) -> datetime:
    return datetime.combine(parse_date(week_start), time(0, 0)) + timedelta(minutes=absolute_minutes)


def _expand_commitments(commitments, week_start: str) -> list[dict]:
    start = parse_date(week_start)
    rows = []
    for commitment in commitments:
        if not isinstance(commitment, Commitment):
            commitment = Commitment(**commitment)
        day = parse_date(commitment.date)
        offset = (day - start).days
        if not 0 <= offset < 7:
            continue
        begin = clock_minutes(commitment.start)
        finish = clock_minutes(commitment.end)
        if finish <= begin:
            finish += 24 * 60
        rows.append({"id": commitment.id, "title": commitment.title, "kind": "commitment",
                     "start": offset * 1440 + begin, "end": offset * 1440 + finish,
                     "date": commitment.date, "location": commitment.location,
                     "course_key": commitment.course_key,
                     "clock": f"{commitment.start}–{commitment.end}"})
    return rows


def _plan_rows(plan: PlanResult) -> list[dict]:
    return [{"id": f"{item.task_id}#{item.chunk_index}", "title": item.title, "kind": "plan",
             "start": item.start, "end": item.end, "location": None,
             "course_key": item.course_key, "priority": item.priority,
             "clock": f"{minutes_clock(item.start % 1440)}–{minutes_clock(item.end % 1440)}"}
            for item in plan.items]


def _overlaps(rows: list[dict], week_start: str) -> list[dict]:
    result = []
    rows = sorted(rows, key=lambda row: (row["start"], row["end"]))
    for index, left in enumerate(rows):
        for right in rows[index + 1:]:
            if right["start"] >= left["end"]:
                break
            if not overlap(left["start"], left["end"], right["start"], right["end"]):
                continue
            if left["kind"] == "commitment" and right["kind"] == "commitment":
                rule = "C12_COMMITMENT_OVERLAP"
            else:
                rule = "C5_TIME_OVERLAP"
            date = (parse_date(week_start) + timedelta(days=left["start"] // 1440)).isoformat()
            result.append(_conflict(
                rule, "blocking", "Time overlap",
                f"「{left['title']}」（{minutes_clock(left['start'] % 1440)}–{minutes_clock(left['end'] % 1440)}）"
                f"overlaps {right['title']} ({minutes_clock(right['start'] % 1440)}–"
                f"{minutes_clock(right['end'] % 1440)}).",
                affected=[left["id"], right["id"]], date=date,
                suggestions=[{"action": "reschedule", "target": right["id"],
                              "requires_confirm": True,
                              "note": "Consider rescheduling one of these items."}]))
    return result


def _commute_gaps(commitments: list[dict], config: ConflictConfig, commute_minutes) -> list[dict]:
    result = []
    by_day = {}
    for row in commitments:
        by_day.setdefault(row["start"] // 1440, []).append(row)
    for day, rows in by_day.items():
        rows.sort(key=lambda row: row["start"])
        for left, right in zip(rows, rows[1:]):
            if left.get("location") == right.get("location"):
                continue
            if not left.get("location") or not right.get("location"):
                continue
            gap = right["start"] - left["end"]
            if gap < 0:
                continue  # 重叠交给 C5/C12
            required = None
            if isinstance(commute_minutes, dict):
                required = commute_minutes.get((left["location"], right["location"]))
                if required is None:
                    required = commute_minutes.get((right["location"], left["location"]))
            required = int(required) if required is not None else config.commute_buffer_minutes
            if gap < required:
                result.append(_conflict(
                    "C8_COMMUTE_GAP", "warning", "Insufficient travel time",
                    f"Only {gap} min between {left['title']} and {right['title']}. "
                    f"Travel between them takes at least {required} min.",
                    affected=[left["id"], right["id"]],
                    date=left["date"],
                    suggestions=[{"action": "review_manually", "requires_confirm": True,
                                  "note": "Check cycling time, an alternate location, or a schedule change."}]))
    return result


def _deadline_conflicts(plan: PlanResult, tasks: dict, week_start: str) -> list[dict]:
    result = {}
    for item in plan.items:
        task = tasks.get(item.task_id)
        deadline = task_deadline(task) if task else None
        if deadline is None:
            continue
        ended = _week_datetime(week_start, item.end)
        if ended <= deadline:
            continue
        lateness = int((ended - deadline).total_seconds() // 60)
        key = item.task_id
        if key in result:
            continue
        result[key] = _conflict(
            "C6_DEADLINE_LATE", "blocking", "Scheduled after deadline",
            f"{item.title} ends at {ended.strftime('%Y-%m-%d %H:%M')}, "
            f"{lateness // 60} h {lateness % 60} min after the deadline ({deadline.strftime('%Y-%m-%d %H:%M')}).",
            affected=[item.task_id], date=ended.date().isoformat(),
            evidence=_task_evidence(task) if task else (),
            suggestions=[{"action": "reschedule", "target": item.task_id, "requires_confirm": True,
                          "note": "Move the task earlier or confirm it can be skipped."}],
            extra={"lateness_minutes": lateness})
    return list(result.values())


def _daily_overload(plan: PlanResult, config: ConflictConfig, week_start: str) -> list[dict]:
    usage = Counter()
    for item in plan.items:
        usage[item.start // 1440] += item.minutes
    result = []
    for day, minutes in sorted(usage.items()):
        if minutes <= config.daily_cap_minutes:
            continue
        date = (parse_date(week_start) + timedelta(days=day)).isoformat()
        result.append(_conflict(
            "C7_DAILY_OVERLOAD", "blocking", "Daily study limit exceeded",
            f"{date} has {minutes / 60:.1f} h scheduled, above the daily limit of "
            f"{config.daily_cap_minutes / 60:.1f} h.",
            date=date, affected=[item.task_id for item in plan.items if item.start // 1440 == day],
            suggestions=[{"action": "spread_out", "requires_confirm": True,
                          "note": "Move work to another day or increase the daily limit."}]))
    return result


def _outside_waking(plan: PlanResult, config: ConflictConfig, week_start: str) -> list[dict]:
    result = []
    start_limit, end_limit = clock_minutes(config.day_start), clock_minutes(config.day_end)
    for item in plan.items:
        begin, finish = item.start % 1440, item.end % 1440
        if item.end - item.start > 24 * 60 or finish < begin or begin < start_limit or finish > end_limit:
            date = (parse_date(week_start) + timedelta(days=item.start // 1440)).isoformat()
            result.append(_conflict(
                "C11_OUTSIDE_WAKING", "blocking", "Outside available hours",
                f"{item.title} is scheduled at {minutes_clock(begin)}–{minutes_clock(finish)}, "
                f"outside the available hours of {config.day_start}–{config.day_end}.",
                date=date, affected=[item.task_id, f"{item.task_id}#{item.chunk_index}"],
                suggestions=[{"action": "reschedule", "target": item.task_id,
                              "requires_confirm": True}]))
    return result


def detect(tasks, *, plan: PlanResult | None = None, commitments=(),
           config: ConflictConfig | None = None, commute_minutes: dict | None = None,
           week_start: str | None = None, now: datetime | None = None) -> dict:
    """跑全部规则，返回可 JSON 序列化的报告。"""
    config = config or ConflictConfig()
    tasks = [task if isinstance(task, CanonicalTask) else CanonicalTask.from_dict(task) for task in tasks]
    week_start = week_start or (plan.week_start if plan else week_start_of(
        (now or datetime.now()).date()).isoformat())
    current = local_naive(now) if now is not None else datetime.now()
    conflicts: list[dict] = []
    review: list[dict] = []
    task_map = {task.task_id: task for task in tasks}

    # C1 人工确认队列
    for task in tasks:
        if not task.requires_review:
            continue
        reasons = [issue["detail"] for issue in task.issues if issue["review"]]
        review.append({
            "task_id": task.task_id, "title": task.title, "course_key": task.course_key,
            "confidence": task.confidence, "reasons": reasons or ["Confidence below the review threshold"],
            "sources": [item.source for item in task.evidence],
            "suggestions": [{"action": "confirm_or_correct", "target": task.task_id,
                             "requires_confirm": True,
                             "note": "Confirm the date, course, and task type before rescheduling."}],
        })

    # C2 不合理时间
    for task in tasks:
        deadline = task_deadline(task)
        if deadline is None:
            continue
        begin, finish = clock_minutes(config.implausible_start), clock_minutes(config.implausible_end)
        minute = deadline.hour * 60 + deadline.minute
        if begin <= minute < finish:
            conflicts.append(_conflict(
                "C2_IMPLAUSIBLE_TIME", "warning", "Unlikely time",
                f"{task.title} is due at {deadline.strftime('%Y-%m-%d %H:%M')}, "
                f"within the overnight review window of {config.implausible_start}–{config.implausible_end}.",
                affected=[task.task_id], date=deadline.date().isoformat(),
                evidence=_task_evidence(task),
                suggestions=[{"action": "confirm_or_correct", "target": task.task_id,
                              "requires_confirm": True,
                              "note": "Check the original source before scheduling around this time."}]))
        if deadline < current and task.completed is not True and not task.cancelled:
            conflicts.append(_conflict(
                "C3_PAST_DUE", "warning", "Overdue task",
                f"{task.title} is still open after its deadline ({deadline.strftime('%Y-%m-%d %H:%M')}).",
                affected=[task.task_id], date=deadline.date().isoformat(),
                evidence=_task_evidence(task),
                suggestions=[{"action": "carry_forward", "target": task.task_id,
                              "requires_confirm": True,
                              "note": "Carry the task into this week or confirm it can be skipped."}]))

    # C4 重复未合并
    groups = {}
    for task in tasks:
        if task.task_type == "review":  # 复习块本来就是同一门课的多个知识点，不是重复
            continue
        key = (task.course_key, task.due_date, type_family(task.task_type))
        groups.setdefault(key, []).append(task)
    for (course, due, family), group in groups.items():
        if len(group) < 2 or not due:
            continue
        if not any(similarity(left.title, right.title) >= 0.35
                   for index, left in enumerate(group) for right in group[index + 1:]):
            continue
        conflicts.append(_conflict(
            "C4_DUPLICATE_UNMERGED", "warning", "Possible duplicate task",
            f"{group[0].title} has {len(group)} entries for {due} ({course or 'course unknown'}). "
            "The sources may describe the same task.",
            affected=[task.task_id for task in group], date=due,
            suggestions=[{"action": "review_manually", "requires_confirm": True,
                          "note": "Keep one entry if these are duplicates, or add exercise numbers to distinguish them."}]))

    # 计划相关规则
    if plan is not None:
        if plan.week_start != week_start:
            week_start = plan.week_start
        rows = _plan_rows(plan) + _expand_commitments(commitments, week_start)
        conflicts.extend(_overlaps(rows, week_start))
        conflicts.extend(_deadline_conflicts(plan, task_map, week_start))
        conflicts.extend(_daily_overload(plan, config, week_start))
        conflicts.extend(_outside_waking(plan, config, week_start))
        conflicts.extend(_commute_gaps(_expand_commitments(commitments, week_start),
                                       config, commute_minutes))
        diagnostics = plan.diagnostics or {}
        deficit = int(diagnostics.get("deficit_minutes") or 0)
        if deficit > 0:
            conflicts.append(_conflict(
                "C9_CAPACITY_DEFICIT", "warning", "Weekly capacity exceeded",
                f"This week needs {diagnostics.get('demand_minutes', 0) / 60:.1f} h, "
                f"with {diagnostics.get('available_minutes', 0) / 60:.1f} h available. "
                f"The gap is {deficit / 60:.1f} h, leaving {len(plan.dropped)} tasks unscheduled.",
                affected=[item.task_id for item in plan.dropped],
                date=week_start,
                suggestions=[{"action": "choose_what_to_drop", "requires_confirm": True,
                              "note": "Review which tasks to skip or increase the daily limit."}]))
        high = [item for item in plan.dropped if item.priority >= 4]
        if high:
            conflicts.append(_conflict(
                "C10_HIGH_PRIORITY_DROPPED", "warning", "Unscheduled high-priority tasks",
                "High-priority tasks without a suitable slot · " + ", ".join(item.title for item in high[:5]),
                affected=[item.task_id for item in high], date=week_start,
                suggestions=[{"action": "reprioritize", "requires_confirm": True,
                              "note": "Confirm priorities, extend a deadline, or make more time."}]))

    uniq = {}
    for conflict in conflicts:
        uniq.setdefault(conflict["id"], conflict)
    conflicts = sorted(uniq.values(), key=lambda row: (row.get("date") or "", row["rule"], row["id"]))
    counts = Counter(conflict["rule"] for conflict in conflicts)
    return {
        "version": 1, "generated_at": iso_now(), "timezone": "Europe/Berlin",
        "week_start": week_start, "rules": CONFLICT_RULES,
        "summary": {"blocking": sum(row["severity"] == "blocking" for row in conflicts),
                    "warning": sum(row["severity"] == "warning" for row in conflicts),
                    "review": len(review), "total": len(conflicts)},
        "conflicts": conflicts, "needs_review": review,
        "counts": dict(sorted(counts.items())),
        "error_labels": {code: CONFLICT_RULES.get(code, code) for code in counts},
    }


def conflict_key(row: dict) -> tuple:
    """评测用的语义键：忽略内容摘要 id 和解释文字。"""
    return (row["rule"], row.get("date"), tuple(sorted(row.get("affected") or [])))
