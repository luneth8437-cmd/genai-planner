"""排程入口：自动选择 CP-SAT 或纯 Python 兜底，并补上解释。"""

from __future__ import annotations

from ..core.config import SchedulingConfig
from ..core.model import PlanResult
from ..core.timeutil import week_start_of
from . import cpsat, heuristic
from .explain import explain as explain_plan


def available() -> bool:
    return cpsat.available()


def solve(tasks, commitments=(), config: SchedulingConfig | None = None, *,
          week_start: str, engine: str = "auto", time_limit: float | None = None) -> PlanResult:
    """排一周的计划。

    ``engine``：``auto``（默认，有 OR-Tools 用 CP-SAT）、``cpsat``（没有就报错）、
    ``heuristic``（强制兜底，测试和对照用）。无论哪种引擎，返回结构和目标函数都一致。
    """
    config = config or SchedulingConfig()
    if engine not in ("auto", "cpsat", "heuristic"):
        raise ValueError("engine 只能是 auto / cpsat / heuristic。")
    week_start = week_start_of(week_start).isoformat()
    if engine == "cpsat" and not cpsat.available():
        raise cpsat.SolverUnavailable("未安装 OR-Tools，无法强制使用 CP-SAT。")
    result = None
    note = None
    if engine in ("auto", "cpsat") and cpsat.available():
        try:
            result = cpsat.solve(tasks, commitments, config, week_start=week_start,
                                 time_limit=time_limit)
        except cpsat.SolverUnavailable:
            if engine == "cpsat":
                raise
        except Exception as exc:  # 模型或 OR-Tools 版本问题：auto 模式退回兜底，不让网页挂掉
            if engine == "cpsat":
                raise
            note = f"CP-SAT 失败（{type(exc).__name__}），已退回纯 Python 兜底求解。"
    if result is None or result.status in ("INFEASIBLE", "MODEL_INVALID", "UNKNOWN"):
        if engine == "cpsat":
            raise RuntimeError("CP-SAT 没有找到可行解。")
        result = heuristic.solve(tasks, commitments, config, week_start=week_start,
                                 time_limit=time_limit)
    result.explanations = explain_plan(result, tasks, commitments, config)
    if note:
        result.diagnostics["engine_note"] = note
    return result


def solve_heuristic(tasks, commitments=(), config: SchedulingConfig | None = None, *,
                    week_start: str) -> PlanResult:
    """只跑兜底求解器，评测里作为 CP-SAT 的对照。"""
    return solve(tasks, commitments, config, week_start=week_start, engine="heuristic")
