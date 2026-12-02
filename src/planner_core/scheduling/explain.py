"""排程解释：把「为什么排在这个时间」落成可核对的事实。

不调用 LLM，也不事后编故事：每条理由都来自固定课表、已排任务、每日额度和截止时间。
The web interface shows the summary first and expands each supporting fact on demand.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ..core.config import SchedulingConfig
from ..core.model import CanonicalTask, PlanResult
from ..core.timeutil import WEEKDAY_LABELS, clock_minutes, minutes_clock, parse_date
from . import common


def _gaps(window_start: int, window_end: int, blocked: list[tuple[int, int]]) -> list[tuple[int, int]]:
    gaps = []
    cursor = window_start
    for begin, end in common.merge_intervals(blocked):
        if end <= cursor:
            continue
        if begin >= window_end:
            break
        if begin > cursor:
            gaps.append((cursor, min(begin, window_end)))
        cursor = max(cursor, end)
        if cursor >= window_end:
            break
    if cursor < window_end:
        gaps.append((cursor, window_end))
    return [(begin, end) for begin, end in gaps if end > begin]


def _largest_gap(window_start: int, window_end: int, blocked: list[tuple[int, int]]) -> int:
    return max((end - begin for begin, end in _gaps(window_start, window_end, blocked)), default=0)


def _blocked_for_day(day: int, plan: PlanResult, commitments, config: SchedulingConfig,
                     week_start: str):
    start_limit = day * 1440 + clock_minutes(config.day_start)
    end_limit = day * 1440 + clock_minutes(config.day_end)
    first = []
    second = []
    for block in common.commitment_blocks(commitments, config, week_start):
        if block.end <= start_limit or block.start >= end_limit:
            continue
        first.append((max(block.start, start_limit), min(block.end, end_limit)))
    for item in plan.items:
        if item.end <= start_limit or item.start >= end_limit:
            continue
        second.append((max(item.start, start_limit), min(item.end, end_limit)))
    return start_limit, end_limit, first, second


def _minutes_until(week_start: str, deadline: datetime, end_minutes: int) -> int:
    base = datetime.combine(parse_date(week_start), datetime.min.time())
    ended = base + timedelta(minutes=end_minutes)
    return int(round((deadline - ended).total_seconds() / 60))


def _slot_text(chunks) -> str:
    parts = []
    for item in chunks:
        day = item.start // 1440
        parts.append(f"{WEEKDAY_LABELS[day]} {minutes_clock(item.start % 1440)}–"
                     f"{minutes_clock(item.end % 1440)}")
    return " + ".join(parts)


def explain(plan: PlanResult, tasks, commitments,
            config: SchedulingConfig | None = None) -> dict[str, list[dict]]:
    config = config or SchedulingConfig()
    tasks = [task if isinstance(task, CanonicalTask) else CanonicalTask.from_dict(task)
             for task in tasks]
    by_id = {task.task_id: task for task in tasks}
    week_start = plan.week_start
    usage = {day: 0 for day in range(7)}
    for item in plan.items:
        usage[item.start // 1440] += item.minutes
    result: dict[str, list[dict]] = {}
    min_chunk = config.min_chunk_minutes

    for task_id in sorted({item.task_id for item in plan.items}):
        chunks = sorted((item for item in plan.items if item.task_id == task_id),
                        key=lambda item: item.start)
        task = by_id.get(task_id)
        start, end = chunks[0].start, chunks[-1].end
        day = start // 1440
        slot = _slot_text(chunks)
        facts: list[dict] = []
        reasons: list[str] = []

        deadline = task.deadline_at() if task else None
        if task is None:
            facts.append({"kind": "deadline", "text": "Task details are missing. This slot was chosen based on availability."})
        elif deadline is None:
            facts.append({"kind": "deadline", "text": "A task without a deadline is scheduled by priority and availability."})
        else:
            slack = _minutes_until(week_start, deadline, end)
            if slack >= 0:
                facts.append({"kind": "deadline",
                              "text": f"The deadline ({deadline.strftime('%Y-%m-%d %H:%M')}) is "
                                      f"{slack / 60:.1f} h after this slot ends."})
            else:
                facts.append({"kind": "deadline",
                              "text": f"The deadline ({deadline.strftime('%Y-%m-%d %H:%M')}) is "
                                      f"{-slack / 60:.1f} h before this slot ends."})
                reasons.append("no suitable slot before the deadline")
        if task is not None:
            facts.append({"kind": "priority", "text": f"Priority P{task.priority}."})

        day_start, day_end, commit_rows, _ = _blocked_for_day(
            day, plan, commitments, config, week_start)
        commitment_before = sum(max(0, min(finish, start) - max(begin, day_start))
                                for begin, finish in commit_rows if begin < start and finish > day_start)
        task_before = sum(max(0, min(item.end, start) - max(item.start, day_start))
                          for item in plan.items
                          if item.task_id != task_id and item.end <= start
                          and item.start >= day_start)
        if commitment_before:
            facts.append({"kind": "prior_commitments",
                          "text": f"Earlier commitments use {commitment_before // 60} h "
                                  f"{commitment_before % 60} min."})
            reasons.append("fixed commitments take up earlier slots")
        if task_before:
            facts.append({"kind": "prior_tasks",
                          "text": f"Earlier tasks use {task_before // 60} h "
                                  f"{task_before % 60} min."})
            reasons.append("other work takes up earlier slots")
        if usage[day]:
            facts.append({"kind": "daily_load",
                          "text": f"This day has {usage[day] / 60:.1f} h of planned work (cap "
                                  f"{config.daily_cap_minutes / 60:.1f} h)."})

        blocked_days = []
        for earlier in range(0, day):
            earlier_start, earlier_end, earlier_commit, earlier_tasks = _blocked_for_day(
                earlier, plan, commitments, config, week_start)
            if usage[earlier] >= config.daily_cap_minutes:
                blocked_days.append(f"{WEEKDAY_LABELS[earlier]} is at the daily limit")
            elif _largest_gap(earlier_start, earlier_end, earlier_commit + earlier_tasks) < min_chunk:
                blocked_days.append(f"{WEEKDAY_LABELS[earlier]} has no gap of at least {min_chunk} min")
        if blocked_days:
            facts.append({"kind": "earlier_days", "text": ". ".join(blocked_days[:3]) + "."})
            reasons.append(blocked_days[0])

        if not reasons:
            reasons.append("earliest slot that fits the required duration and daily limit")
        facts.insert(0, {"kind": "summary",
                         "text": f"Scheduled for {slot} · {' · '.join(reasons[:2])}."})
        result[task_id] = facts
    return result
