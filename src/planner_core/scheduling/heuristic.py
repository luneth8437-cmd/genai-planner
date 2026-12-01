"""纯 Python 兜底排程器：多排序贪心 + 局部交换。

没有 OR-Tools 时也能跑通完整闭环和全部测试；有 OR-Tools 时它的结果作为对照
（评测里比较目标值，CP-SAT 应不低于兜底解）。算法刻意保持确定性：
不使用随机数，排序规则固定，同样输入得到同样结果。
"""

from __future__ import annotations

import time as _time

from ..core.config import SchedulingConfig
from ..core.model import DroppedTask, PlanResult, ScheduledChunk
from ..core.timeutil import clock_minutes, iso_now, minutes_clock
from . import common


def _align(value: int, step: int) -> int:
    return ((value + step - 1) // step) * step


def _intervals(blocks, placement) -> list[tuple[int, int]]:
    rows = [(block.start, block.end) for block in blocks]
    for chunks in placement.values():
        rows.extend((start, start + size) for start, size in chunks)
    return sorted(rows)


def _place_spec(spec, occupancy, usage, config: SchedulingConfig) -> list[tuple[int, int]] | None:
    """按顺序为每段找最早的可行空档；返回 None 表示本周放不下。

    不修改传入的 ``usage``，成功时由调用方按返回的段更新当天用量。
    """
    day_start, day_end = clock_minutes(config.day_start), clock_minutes(config.day_end)
    step = config.slot_minutes
    rows = sorted(occupancy)
    earliest = spec.release_minutes
    placed = []
    added = {}
    for size in spec.chunk_sizes:
        chosen = None
        start_day = max(0, earliest // 1440)
        for day in range(start_day, 7):
            if usage.get(day, 0) + added.get(day, 0) + size > config.daily_cap_minutes:
                continue
            window_start = max(day * 1440 + day_start, earliest)
            window_end = day * 1440 + day_end
            cursor = _align(window_start, step)
            if cursor + size > window_end:
                continue
            for begin, end in rows:
                if end <= cursor:
                    continue
                if begin >= window_end:
                    break
                if cursor + size <= begin:
                    chosen = cursor
                    break
                cursor = max(cursor, _align(end, step))
                if cursor + size > window_end:
                    break
            if chosen is None and cursor + size <= window_end:
                chosen = cursor
            if chosen is not None:
                placed.append((chosen, size))
                added[day] = added.get(day, 0) + size
                rows.append((chosen, chosen + size))
                rows.sort()
                earliest = chosen + size
                break
        if chosen is None:
            return None
    if spec.deadline_minutes is not None:
        end = placed[-1][0] + placed[-1][1]
        if end > spec.deadline_minutes + common.late_window_minutes(config):
            return None
        if common.utility(spec, end, config) <= 0:
            return None
    return placed


def _objective(placement, specs, config: SchedulingConfig) -> int:
    total = 0
    for spec in specs:
        chunks = placement.get(spec.task_id)
        if chunks:
            total += common.utility(spec, chunks[-1][0] + chunks[-1][1], config)
    return total


def _orderings(specs):
    by_deadline = sorted(specs, key=lambda spec: (
        spec.deadline_minutes is None,
        spec.deadline_minutes if spec.deadline_minutes is not None else 0,
        -spec.priority, -spec.duration, spec.task_id))
    by_priority = sorted(specs, key=lambda spec: (
        -spec.priority, spec.deadline_minutes is None,
        spec.deadline_minutes if spec.deadline_minutes is not None else 0,
        -spec.duration, spec.task_id))
    by_density = sorted(specs, key=lambda spec: (
        -(spec.priority * 1000 / max(1, spec.duration)),
        spec.deadline_minutes is None,
        spec.deadline_minutes if spec.deadline_minutes is not None else 0,
        spec.task_id))
    unique = []
    seen = set()
    for ordering in (by_deadline, by_priority, by_density):
        key = tuple(spec.task_id for spec in ordering)
        if key not in seen:
            seen.add(key)
            unique.append(ordering)
    return unique


def _usage_of(placement) -> dict[int, int]:
    usage = {day: 0 for day in range(7)}
    for chunks in placement.values():
        for start, size in chunks:
            usage[start // 1440] = usage.get(start // 1440, 0) + size
    return usage


def _greedy(specs, blocks, config):
    placement = {}
    usage = {day: 0 for day in range(7)}
    for spec in specs:
        occupancy = _intervals(blocks, placement)
        chunks = _place_spec(spec, occupancy, usage, config)
        if chunks:
            placement[spec.task_id] = chunks
            for start, size in chunks:
                usage[start // 1440] = usage.get(start // 1440, 0) + size
    return placement, usage


def _improve(placement, specs, blocks, config, iterations: int):
    """局部交换：用低价值已排任务腾出的空档，换入被放弃的高价值任务。"""
    by_id = {spec.task_id: spec for spec in specs}
    dropped = [spec for spec in specs if spec.task_id not in placement]
    if not dropped:
        return placement
    budget = max(0, iterations // 10)
    usage = _usage_of(placement)
    for _ in range(max(1, budget)):
        improved = False
        for spec in sorted(dropped, key=lambda item: (-item.priority, item.task_id)):
            if spec.task_id in placement:
                continue
            occupancy = _intervals(blocks, placement)
            direct = _place_spec(spec, occupancy, usage, config)
            if direct:
                placement[spec.task_id] = direct
                for start, size in direct:
                    usage[start // 1440] = usage.get(start // 1440, 0) + size
                improved = True
                continue
            scheduled = [by_id[task_id] for task_id in placement]
            potential = spec.priority * config.on_time_reward
            victims = sorted(scheduled, key=lambda item: (
                _objective({item.task_id: placement[item.task_id]}, [item], config), item.task_id))
            for victim in victims[:3]:
                victim_chunks = placement[victim.task_id]
                victim_score = _objective({victim.task_id: victim_chunks}, [victim], config)
                if victim_score >= potential:
                    continue
                trial = {key: value for key, value in placement.items() if key != victim.task_id}
                trial_usage = _usage_of(trial)
                trial_occupancy = _intervals(blocks, trial)
                new_chunks = _place_spec(spec, trial_occupancy, trial_usage, config)
                if not new_chunks:
                    continue
                trial[spec.task_id] = new_chunks
                for start, size in new_chunks:
                    trial_usage[start // 1440] = trial_usage.get(start // 1440, 0) + size
                trial_occupancy = _intervals(blocks, trial)
                victim_chunks_new = _place_spec(victim, trial_occupancy, trial_usage, config)
                if not victim_chunks_new:
                    continue
                trial[victim.task_id] = victim_chunks_new
                for start, size in victim_chunks_new:
                    trial_usage[start // 1440] = trial_usage.get(start // 1440, 0) + size
                old_score = _objective(placement, specs, config)
                new_score = _objective(trial, specs, config)
                if new_score > old_score:
                    placement = trial
                    usage = trial_usage
                    dropped = [item for item in dropped if item.task_id not in placement]
                    improved = True
                    break
            if improved:
                break
        if not improved:
            break
    return placement


def solve(tasks, commitments, config: SchedulingConfig | None = None, *, week_start: str,
          time_limit: float | None = None) -> PlanResult:
    config = config or SchedulingConfig()
    started = _time.perf_counter()
    specs = common.build_specs(tasks, config, week_start)
    blocks = common.fixed_blocks(commitments, config, week_start)

    best = None
    for ordering in _orderings(specs):
        placement, usage = _greedy(ordering, blocks, config)
        score = _objective(placement, specs, config)
        on_time = sum(1 for spec in specs
                      if spec.task_id in placement and spec.deadline_minutes is not None
                      and placement[spec.task_id][-1][0] + spec.chunk_sizes[-1] <= spec.deadline_minutes)
        key = (score, on_time, sum(size for chunks in placement.values() for _, size in chunks))
        if best is None or key > best[0]:
            best = (key, placement, usage)

    assert best is not None
    _, placement, usage = best
    placement = _improve(placement, specs, blocks, config, config.heuristics_iterations)

    items = []
    for spec in specs:
        chunks = placement.get(spec.task_id)
        if not chunks:
            continue
        chunks = sorted(chunks)
        for index, (start, size) in enumerate(chunks):
            items.append(common.make_chunk(spec, start, size, index, len(chunks)))
    items.sort(key=lambda item: (item.start, item.task_id, item.chunk_index))

    blocks_all = common.fixed_blocks(commitments, config, week_start)
    available = common.available_minutes(blocks_all, config)
    demand = common.demand_minutes(specs, week_start)
    dropped = []
    for spec in specs:
        if spec.task_id in placement:
            continue
        code, detail = common.dropped_reason(spec, week_start, config, available, demand, blocks_all)
        dropped.append(DroppedTask(task_id=spec.task_id, title=spec.title, course_key=spec.course_key,
                                   priority=spec.priority, duration_min=spec.duration,
                                   deadline=spec.deadline.isoformat() if spec.deadline else None,
                                   reason_code=code, detail=detail))
    diagnostics = common.diagnostics(specs, items, len(dropped), blocks_all, config, week_start)
    return PlanResult(
        solver="heuristic", status="HEURISTIC", objective=_objective(placement, specs, config),
        week_start=week_start, generated_at=iso_now(), items=items, dropped=dropped,
        diagnostics=diagnostics, solve_ms=(_time.perf_counter() - started) * 1000,
    )
