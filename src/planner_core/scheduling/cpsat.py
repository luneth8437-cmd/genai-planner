"""CP-SAT 排程器（OR-Tools 可选依赖）。

模型要点：
* 一周 7×24 小时分钟坐标；睡眠时段和固定课表（含缓冲）是必占区间，统一进 ``NoOverlap``，
  所以不再需要「只在清醒时段」这种容易写错的边界判断；
* 每个任务可拆成 1–2 段（时长固定、总和等于任务时长），段必须是连续区间；
* 任务可选（``done``），因此模型永远可行；「排不下」通过放弃低价值任务表达，
  并在 ``dropped`` 里给出可核对的理由；
* 目标与纯 Python 兜底完全一致：按时完成 1000 分/优先级，迟到完成 200 分，
  迟到每分钟扣 10 分/优先级（权重乘 60 转成整数），拆段扣 20 分。

没有安装 OR-Tools 时 ``available()`` 返回 False，``solve()`` 抛 ``SolverUnavailable``，
由 ``service.solve`` 自动退回 ``heuristic``。
"""

from __future__ import annotations

import time as _time

from ..core.config import SchedulingConfig
from ..core.model import PlanResult, ScheduledChunk
from ..core.timeutil import iso_now
from . import common

try:  # 可选依赖：没装 OR-Tools 也能导入本模块
    from ortools.sat.python import cp_model as _cp_model
except Exception:  # pragma: no cover - 取决于本机是否安装 ortools
    _cp_model = None

SCALE = 60  # 把「每小时」权重放大成整数目标


class SolverUnavailable(RuntimeError):
    """当前环境没有安装 OR-Tools。"""


def available() -> bool:
    return _cp_model is not None


def _status_name(status) -> str:
    names = {
        _cp_model.OPTIMAL: "OPTIMAL", _cp_model.FEASIBLE: "FEASIBLE",
        _cp_model.INFEASIBLE: "INFEASIBLE", _cp_model.MODEL_INVALID: "MODEL_INVALID",
        _cp_model.UNKNOWN: "UNKNOWN",
    }
    return names.get(status, "UNKNOWN")


def solve(tasks, commitments, config: SchedulingConfig | None = None, *,
          week_start: str, time_limit: float | None = None) -> PlanResult:
    if _cp_model is None:
        raise SolverUnavailable("未安装 OR-Tools，改用纯 Python 兜底求解器。")
    config = config or SchedulingConfig()
    started = _time.perf_counter()
    specs = common.build_specs(tasks, config, week_start)
    blocks = common.fixed_blocks(commitments, config, week_start)
    horizon = common.MINUTES_PER_WEEK
    model = _cp_model.CpModel()

    fixed = []
    for index, block in enumerate(blocks):
        size = block.end - block.start
        if size > 0:
            fixed.append(model.NewFixedSizeIntervalVar(block.start, size, f"fixed{index}"))

    intervals = list(fixed)
    done_vars, on_time_vars, late_vars = [], [], []
    chunk_vars = []      # (spec, starts, ends, presences, done)
    forced = []
    for index, spec in enumerate(specs):
        sizes = spec.chunk_sizes
        if spec.duration > horizon or spec.release_minutes + min(sizes) > horizon:
            forced.append(spec)
            continue
        starts, ends, presences = [], [], []
        for chunk, size in enumerate(sizes):
            start = model.NewIntVar(0, horizon - size, f"s{index}_{chunk}")
            end = model.NewIntVar(size, horizon, f"e{index}_{chunk}")
            present = model.NewBoolVar(f"p{index}_{chunk}")
            model.Add(end == start + size)
            if spec.release_minutes:
                model.Add(start >= spec.release_minutes)
            intervals.append(model.NewOptionalIntervalVar(start, size, end, present, f"iv{index}_{chunk}"))
            starts.append(start)
            ends.append(end)
            presences.append(present)
        for chunk in range(len(sizes) - 1):
            model.Add(ends[chunk] <= starts[chunk + 1]).OnlyEnforceIf(
                [presences[chunk], presences[chunk + 1]])

        done = model.NewBoolVar(f"done{index}")
        model.Add(sum(presences) == len(sizes) * done)
        end_last = ends[-1]
        deadline = spec.deadline_minutes
        late_bound = horizon + abs(min(0, deadline or 0))
        late = model.NewIntVar(0, late_bound, f"late{index}")
        model.Add(late == 0).OnlyEnforceIf(done.Not())
        if deadline is not None:
            model.Add(late >= end_last - deadline).OnlyEnforceIf(done)
        on_time = model.NewBoolVar(f"on{index}")
        model.Add(on_time <= done)
        if deadline is None or deadline >= horizon:
            model.Add(on_time == done)
        else:
            model.Add(end_last <= deadline).OnlyEnforceIf([done, on_time])

        # 每日学习上限：按每段开始时刻所在的那一天计入
        day_flags = []
        for chunk, size in enumerate(sizes):
            day_var = model.NewIntVar(0, 6, f"day{index}_{chunk}")
            model.AddDivisionEquality(day_var, starts[chunk], 1440)
            flags = []
            for day in range(7):
                flag = model.NewBoolVar(f"d{index}_{chunk}_{day}")
                model.Add(day_var == day).OnlyEnforceIf(flag)
                model.Add(day_var != day).OnlyEnforceIf([flag.Not(), presences[chunk]])
                flags.append(flag)
            model.Add(sum(flags) == presences[chunk])
            day_flags.append(flags)
        for day in range(7):
            model.Add(sum(sizes[chunk] * day_flags[chunk][day]
                          for chunk in range(len(sizes))) <= config.daily_cap_minutes)

        chunk_vars.append((spec, starts, ends, presences, done))
        done_vars.append(done)
        on_time_vars.append(on_time)
        late_vars.append(late)

    model.AddNoOverlap(intervals)

    terms = []
    for index, (spec, starts, ends, presences, done) in enumerate(chunk_vars):
        priority = spec.priority
        # 按时 = 基础奖励；迟到 = 较低的奖励。用「按时额外奖励 + 完成奖励」表示，
        # 保证与 heuristic.utility 的 1000 / 200 口径完全一致。
        terms.append(priority * ((on_time_vars[index] * max(0, config.on_time_reward - config.late_reward)
                                  + done * config.late_reward) * SCALE
                                 - late_vars[index] * config.late_penalty_per_hour
                                 - done * (spec.chunk_count - 1) * config.chunk_penalty * SCALE))
    model.Maximize(sum(terms))

    solver = _cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit or config.time_limit_seconds)
    solver.parameters.num_search_workers = max(1, int(config.workers))
    solver.parameters.random_seed = 0
    status = solver.Solve(model)
    status_name = _status_name(status)
    elapsed = (_time.perf_counter() - started) * 1000

    items: list[ScheduledChunk] = []
    dropped_specs = list(forced)
    if status in (_cp_model.OPTIMAL, _cp_model.FEASIBLE):
        for index, (spec, starts, ends, presences, done) in enumerate(chunk_vars):
            if not solver.Value(done):
                dropped_specs.append(spec)
                continue
            placed = [(solver.Value(starts[chunk]), spec.chunk_sizes[chunk])
                      for chunk in range(len(spec.chunk_sizes)) if solver.Value(presences[chunk])]
            placed.sort(key=lambda row: row[0])
            for chunk, (start, size) in enumerate(placed):
                items.append(common.make_chunk(spec, start, size, chunk, len(placed)))
        raw_objective = solver.ObjectiveValue() / SCALE
    else:
        raw_objective = 0.0
        dropped_specs = list(specs)

    dropped = []
    available = common.available_minutes(blocks, config)
    demand = common.demand_minutes(specs, week_start)
    for spec in dropped_specs:
        code, detail = common.dropped_reason(spec, week_start, config, available, demand, blocks)
        dropped.append({"task_id": spec.task_id, "title": spec.title, "course_key": spec.course_key,
                        "priority": spec.priority, "duration_min": spec.duration,
                        "deadline": spec.deadline.isoformat() if spec.deadline else None,
                        "reason_code": code, "detail": detail})
    # 统一成 DroppedTask，保持和其它求解器相同的输出类型
    from ..core.model import DroppedTask
    dropped_objects = [DroppedTask(**row) for row in dropped]
    diagnostics = common.diagnostics(specs, items, len(dropped_objects), blocks, config, week_start)
    result = PlanResult(
        solver="cpsat", status=status_name, objective=int(round(raw_objective)),
        week_start=week_start, generated_at=iso_now(), items=items, dropped=dropped_objects,
        diagnostics=diagnostics, solve_ms=elapsed,
    )
    return result
