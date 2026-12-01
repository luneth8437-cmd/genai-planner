"""冲突检测规则引擎（纯函数，不写盘、不联网、不调 LLM）。

和仓库原有的 ``conflict_engine`` 分工不同：那一个处理「调课通知 vs 安排基线」，
这里处理**计划本身**和「归一化后的任务」的一致性：

    C1  数据不确定          低置信 / 日期歧义，进人工确认队列（不算冲突）
    C2  时间不合理          截止在凌晨 00:00–05:00（例如考试排在凌晨三点）
    C3  已经过期            未完成且截止早于现在
    C4  重复未合并          同课程、同标题、同截止，却仍是两条
    C5  时间重叠            计划内部、计划与固定课表互相压时间
    C6  截止倒挂            排到的结束时间晚于截止
    C7  单日超量            某天计划分钟数超过每日学习上限
    C8  通勤不可达          相邻两节在不同地点，间隔小于步行/缓冲时间
    C9  容量缺口            本周任务总量超过可用时间（排程器的诚实诊断）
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
    "C1_REVIEW": "数据不确定，进入人工确认队列",
    "C2_IMPLAUSIBLE_TIME": "截止/考试时间落在凌晨，判定为可疑",
    "C3_PAST_DUE": "任务已经过期但未完成",
    "C4_DUPLICATE_UNMERGED": "同一任务仍有两条未合并",
    "C5_TIME_OVERLAP": "计划与计划/固定课表时间重叠",
    "C6_DEADLINE_LATE": "排到的结束时间晚于截止时间",
    "C7_DAILY_OVERLOAD": "单日计划超过每日学习上限",
    "C8_COMMUTE_GAP": "相邻安排之间的通勤时间不足",
    "C9_CAPACITY_DEFICIT": "本周任务总量超过可用时间",
    "C10_HIGH_PRIORITY_DROPPED": "高优先级任务没有排入",
    "C11_OUTSIDE_WAKING": "计划块落在睡眠/休息时段",
    "C12_COMMITMENT_OVERLAP": "固定课表内部有重叠",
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
                rule, "blocking", "时间重叠",
                f"「{left['title']}」（{minutes_clock(left['start'] % 1440)}–{minutes_clock(left['end'] % 1440)}）"
                f"与「{right['title']}」（{minutes_clock(right['start'] % 1440)}–"
                f"{minutes_clock(right['end'] % 1440)}）重叠。",
                affected=[left["id"], right["id"]], date=date,
                suggestions=[{"action": "reschedule", "target": right["id"],
                              "requires_confirm": True,
                              "note": "由排程器重排其中一条；系统不自动改动。"}]))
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
                    "C8_COMMUTE_GAP", "warning", "通勤时间不足",
                    f"「{left['title']}」结束后只有 {gap} 分钟就要到「{right['title']}」，"
                    f"两地之间至少需要 {required} 分钟。",
                    affected=[left["id"], right["id"]],
                    date=left["date"],
                    suggestions=[{"action": "review_manually", "requires_confirm": True,
                                  "note": "确认能否骑车/换地点，或调整其中一节的安排。"}]))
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
            "C6_DEADLINE_LATE", "blocking", "排程晚于截止",
            f"「{item.title}」排到 {ended.strftime('%m-%d %H:%M')} 才结束，"
            f"比截止 {deadline.strftime('%m-%d %H:%M')} 晚 {lateness // 60} 小时 {lateness % 60} 分钟。",
            affected=[item.task_id], date=ended.date().isoformat(),
            evidence=_task_evidence(task) if task else (),
            suggestions=[{"action": "reschedule", "target": item.task_id, "requires_confirm": True,
                          "note": "换到更早的空档，或与用户确认是否放弃这项。"}],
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
            "C7_DAILY_OVERLOAD", "blocking", "单日超量",
            f"{date} 安排了 {minutes / 60:.1f} 小时，超过每日上限 "
            f"{config.daily_cap_minutes / 60:.1f} 小时。",
            date=date, affected=[item.task_id for item in plan.items if item.start // 1440 == day],
            suggestions=[{"action": "spread_out", "requires_confirm": True,
                          "note": "把部分任务挪到本周其他天，或提高当日上限。"}]))
    return result


def _outside_waking(plan: PlanResult, config: ConflictConfig, week_start: str) -> list[dict]:
    result = []
    start_limit, end_limit = clock_minutes(config.day_start), clock_minutes(config.day_end)
    for item in plan.items:
        begin, finish = item.start % 1440, item.end % 1440
        if item.end - item.start > 24 * 60 or finish < begin or begin < start_limit or finish > end_limit:
            date = (parse_date(week_start) + timedelta(days=item.start // 1440)).isoformat()
            result.append(_conflict(
                "C11_OUTSIDE_WAKING", "blocking", "落在睡眠时段",
                f"「{item.title}」排在 {minutes_clock(begin)}–{minutes_clock(finish)}，"
                f"不在 {config.day_start}–{config.day_end} 的可安排时间内。",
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
            "confidence": task.confidence, "reasons": reasons or ["置信度低于门槛"],
            "sources": [item.source for item in task.evidence],
            "suggestions": [{"action": "confirm_or_correct", "target": task.task_id,
                             "requires_confirm": True,
                             "note": "在网页上确认正确的日期/课程/类型，再重新排程。"}],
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
                "C2_IMPLAUSIBLE_TIME", "warning", "时间可疑",
                f"「{task.title}」的截止/安排时间是 {deadline.strftime('%m-%d %H:%M')}，"
                f"落在凌晨 {config.implausible_start}–{config.implausible_end}，很可能是抽取错误。",
                affected=[task.task_id], date=deadline.date().isoformat(),
                evidence=_task_evidence(task),
                suggestions=[{"action": "confirm_or_correct", "target": task.task_id,
                              "requires_confirm": True,
                              "note": "先核对原始通知；确认之前不要按这个时间排。"}]))
        if deadline < current and task.completed is not True and not task.cancelled:
            conflicts.append(_conflict(
                "C3_PAST_DUE", "warning", "任务已过期",
                f"「{task.title}」的截止时间 {deadline.strftime('%Y-%m-%d %H:%M')} 已经过去，仍未完成。",
                affected=[task.task_id], date=deadline.date().isoformat(),
                evidence=_task_evidence(task),
                suggestions=[{"action": "carry_forward", "target": task.task_id,
                              "requires_confirm": True,
                              "note": "顺延到本周并标记为欠账，或确认放弃。"}]))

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
            "C4_DUPLICATE_UNMERGED", "warning", "可能有重复任务",
            f"「{group[0].title}」在 {due} 出现了 {len(group)} 条（{course or '课程未知'}），"
            "可能同一件事被不同来源写成了多条。",
            affected=[task.task_id for task in group], date=due,
            suggestions=[{"action": "review_manually", "requires_confirm": True,
                          "note": "核对后保留一条，或补充题号让对齐更准确。"}]))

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
                "C9_CAPACITY_DEFICIT", "warning", "本周时间不够",
                f"本周需要 {diagnostics.get('demand_minutes', 0) / 60:.1f} 小时，"
                f"可用 {diagnostics.get('available_minutes', 0) / 60:.1f} 小时，"
                f"缺口 {deficit / 60:.1f} 小时；{len(plan.dropped)} 项任务没有排入。",
                affected=[item.task_id for item in plan.dropped],
                date=week_start,
                suggestions=[{"action": "choose_what_to_drop", "requires_confirm": True,
                              "note": "系统只能保证在容量内排程；请确认放弃哪些，或提高每日上限。"}]))
        high = [item for item in plan.dropped if item.priority >= 4]
        if high:
            conflicts.append(_conflict(
                "C10_HIGH_PRIORITY_DROPPED", "warning", "高优先级任务被放弃",
                "以下高优先级任务赶不上截止或没有空档：" + "、".join(item.title for item in high[:5]),
                affected=[item.task_id for item in high], date=week_start,
                suggestions=[{"action": "reprioritize", "requires_confirm": True,
                              "note": "确认是否降低优先级、延长截止，或腾出其他时间。"}]))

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
