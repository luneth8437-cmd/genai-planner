"""排程的公共部分：任务规格、固定时间块、容量、目标函数。

CP-SAT 与纯 Python 兜底求解器共用这里的定义，保证「同一套约束、同一个目标」，
评测才能比较两种求解器的结果。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..core.config import SchedulingConfig
from ..core.model import CanonicalTask, Commitment, ScheduledChunk
from ..core.timeutil import clock_minutes, local_naive, minutes_clock, parse_date

MINUTES_PER_WEEK = 7 * 24 * 60


@dataclass
class TaskSpec:
    """排程器眼里的一个任务（不依赖 CP-SAT 类型）。"""

    task_id: str
    title: str
    course_key: str | None
    kind: str
    priority: int
    duration: int
    chunk_sizes: list[int]
    deadline_minutes: int | None
    deadline: datetime | None
    release_minutes: int = 0

    @property
    def chunk_count(self) -> int:
        return len(self.chunk_sizes)

    def end_minutes(self, starts: list[int]) -> int:
        return starts[-1] + self.chunk_sizes[-1]


@dataclass
class Block:
    start: int
    end: int
    label: str
    kind: str = "fixed"


def week_bounds(week_start: str) -> tuple[datetime, datetime]:
    start = parse_date(week_start)
    return datetime.combine(start, datetime.min.time()), datetime.combine(start, datetime.min.time()) + timedelta(days=7)


def minutes_from_week(week_start: str, moment: datetime) -> int:
    """把柏林本地时刻换算成「从周一 00:00 起的分钟数」，允许为负或超过一周。"""
    base = datetime.combine(parse_date(week_start), datetime.min.time())
    return int(round((moment - base).total_seconds() / 60))


def week_end_minutes(week_start: str) -> int:
    return minutes_from_week(week_start, week_bounds(week_start)[1])


def _chunk_sizes(duration: int, config: SchedulingConfig) -> list[int]:
    if duration <= 0:
        return []
    max_chunk = max(1, min(config.max_chunk_minutes, duration))
    count = min(config.max_chunks, max(1, math.ceil(duration / max_chunk)))
    while count > 1 and duration < count * config.min_chunk_minutes:
        count -= 1
    base, remainder = divmod(duration, count)
    return [base + (1 if index < remainder else 0) for index in range(count)]


def build_specs(tasks, config: SchedulingConfig, week_start: str) -> list[TaskSpec]:
    specs = []
    for task in tasks:
        if not isinstance(task, CanonicalTask):
            task = CanonicalTask.from_dict(task)
        if task.completed is True or task.cancelled is True:
            continue
        duration = task.effective_duration()
        if duration <= 0:
            continue
        deadline = task.deadline_at()
        deadline_minutes = minutes_from_week(week_start, deadline) if deadline else None
        release = 0
        if task.release_at:
            try:
                release = max(0, minutes_from_week(week_start, local_naive(task.release_at)))
            except (TypeError, ValueError):
                release = 0
        specs.append(TaskSpec(
            task_id=task.task_id, title=task.title, course_key=task.course_key,
            kind=task.task_type, priority=task.priority, duration=duration,
            chunk_sizes=_chunk_sizes(duration, config),
            deadline_minutes=deadline_minutes, deadline=deadline,
            release_minutes=min(release, MINUTES_PER_WEEK - 1),
        ))
    return specs


def merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """合并重叠/相接的区间；固定块互相重叠时不能让 CP-SAT 直接判 infeasible。"""
    rows = sorted((max(0, min(MINUTES_PER_WEEK, start)), max(0, min(MINUTES_PER_WEEK, end)))
                  for start, end in intervals if end > start)
    merged = []
    for start, end in rows:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def night_blocks(config: SchedulingConfig) -> list[tuple[int, int]]:
    """每天不可用的睡眠时段：00:00–day_start、day_end–24:00。"""
    start, end = clock_minutes(config.day_start), clock_minutes(config.day_end)
    blocks = []
    for day in range(7):
        blocks.append((day * 1440, day * 1440 + start))
        blocks.append((day * 1440 + end, (day + 1) * 1440))
    return blocks


def commitment_blocks(commitments, config: SchedulingConfig, week_start: str) -> list[Block]:
    """把固定安排展开到本周，并加上前后缓冲；跨出本周的部分裁掉。"""
    base = datetime.combine(parse_date(week_start), datetime.min.time())
    rows = []
    for commitment in commitments:
        if not isinstance(commitment, Commitment):
            commitment = Commitment(**commitment)
        moment = parse_date(commitment.date)
        offset = (moment - base.date()).days
        if not 0 <= offset < 7:
            continue
        begin = offset * 1440 + clock_minutes(commitment.start)
        finish = offset * 1440 + clock_minutes(commitment.end)
        if finish <= begin:
            finish += 1440
        begin = max(0, begin - config.commitment_buffer_minutes)
        finish = min(MINUTES_PER_WEEK, finish + config.commitment_buffer_minutes)
        if finish > begin:
            rows.append(Block(begin, finish, commitment.title, "commitment"))
    return rows


def fixed_blocks(commitments, config: SchedulingConfig, week_start: str) -> list[Block]:
    """固定块 = 睡眠 + 固定安排（含缓冲）；返回合并后的结果。"""
    blocks = [Block(start, end, "睡眠", "night") for start, end in night_blocks(config)]
    blocks.extend(commitment_blocks(commitments, config, week_start))
    merged = merge_intervals([(block.start, block.end) for block in blocks])
    return [Block(start, end, "不可用", "merged") for start, end in merged]


def free_minutes(blocks: list[Block], config: SchedulingConfig) -> dict[int, int]:
    """每天在 07:00–23:00 内、扣掉固定块后的可用分钟数（不超过每日上限）。"""
    start_limit, end_limit = clock_minutes(config.day_start), clock_minutes(config.day_end)
    usage = {}
    for day in range(7):
        free = 0
        cursor = day * 1440 + start_limit
        end_of_day = day * 1440 + end_limit
        for block in sorted(blocks, key=lambda item: item.start):
            if block.end <= cursor:
                continue
            if block.start >= end_of_day:
                break
            if block.start > cursor:
                free += min(block.start, end_of_day) - cursor
            cursor = max(cursor, block.end)
            if cursor >= end_of_day:
                break
        if cursor < end_of_day:
            free += end_of_day - cursor
        usage[day] = max(0, min(config.daily_cap_minutes, free))
    return usage


def available_minutes(blocks: list[Block], config: SchedulingConfig) -> int:
    return sum(free_minutes(blocks, config).values())


def demand_minutes(specs: list[TaskSpec], week_start: str) -> int:
    limit = week_end_minutes(week_start)
    return sum(spec.duration for spec in specs
               if spec.deadline_minutes is None or spec.deadline_minutes <= limit)


def late_window_minutes(config: SchedulingConfig) -> int:
    """超过截止多久还值得做：迟到收益降到 0 之前的时间。"""
    return max(0, int(config.late_reward * 60 / max(1, config.late_penalty_per_hour)))


def utility(spec: TaskSpec, end_minutes: int, config: SchedulingConfig) -> int:
    """与 CP-SAT 目标一致的整数分：按时完成 > 迟到完成 > 放弃。"""
    late = 0 if spec.deadline_minutes is None else max(0, end_minutes - spec.deadline_minutes)
    if spec.deadline_minutes is None or late == 0:
        base = config.on_time_reward
    else:
        base = config.late_reward
    penalty = late * config.late_penalty_per_hour // 60
    extra = config.chunk_penalty * (spec.chunk_count - 1)
    return int(spec.priority * (base - penalty - extra))


def dropped_reason(spec: TaskSpec, week_start: str, config: SchedulingConfig,
                   available: int, demand: int, blocks: list[Block]) -> tuple[str, str]:
    """给放弃的任务一个可核对的理由，而不是只写「没排进去」。"""
    limit = week_end_minutes(week_start)
    if spec.deadline_minutes is not None and spec.deadline_minutes + late_window_minutes(config) < 0:
        return ("DEADLINE_TOO_OLD",
                f"The deadline ({spec.deadline.strftime('%Y-%m-%d %H:%M') if spec.deadline else 'unknown'}) was "
                f"more than {late_window_minutes(config) / 60:.0f} h ago, outside the late-work window.")
    if spec.duration > sum(free_minutes(blocks, config).values()):
        return ("TASK_TOO_LONG", f"This task needs {spec.duration} min, more than the remaining time this week.")
    if demand > available:
        return ("CAPACITY_DEFICIT",
                f"This week needs {demand / 60:.1f} h with {available / 60:.1f} h available. "
                f"The gap is {(demand - available) / 60:.1f} h.")
    if spec.deadline_minutes is not None and spec.deadline_minutes < 0 and \
            spec.deadline_minutes + late_window_minutes(config) < limit:
        return ("DEADLINE_PASSED", "The deadline is before this week, so only slots within the late-work window qualify.")
    return ("NO_FREE_SLOT", "No slot fits the required duration, daily limit, and fixed commitments.")


def make_chunk(spec: TaskSpec, start: int, size: int, index: int, chunk_count: int) -> ScheduledChunk:
    return ScheduledChunk(
        task_id=spec.task_id, title=spec.title, start=start, end=start + size,
        course_key=spec.course_key, priority=spec.priority, kind=spec.kind,
        chunk_index=index, chunk_count=chunk_count,
        deadline=spec.deadline.isoformat() if spec.deadline else None,
    )


def diagnostics(specs: list[TaskSpec], items: list[ScheduledChunk], dropped: int,
                blocks: list[Block], config: SchedulingConfig, week_start: str) -> dict:
    usage = {day: 0 for day in range(7)}
    for item in items:
        usage[item.start // 1440] += item.minutes
    demand = demand_minutes(specs, week_start)
    available = available_minutes(blocks, config)
    return {
        "demand_minutes": demand,
        "available_minutes": available,
        "deficit_minutes": max(0, demand - available),
        "scheduled_minutes": sum(item.minutes for item in items),
        "unscheduled_tasks": dropped,
        "capacity_utilization": round(sum(usage.values()) / max(1, available), 4),
        "daily_usage": {str(day): usage[day] for day in range(7)},
        "daily_limit": config.daily_cap_minutes,
        "chunk_count": len(items),
    }


def clock_range(start: int, end: int) -> str:
    return f"{minutes_clock(start % 1440)}–{minutes_clock(end % 1440)}"
