"""约束求解排程器：CP-SAT 为主，纯 Python 贪心 + 局部交换兜底。

对外统一入口：

    from planner_core.scheduling import solve
    plan = solve(tasks, commitments, week_start="2026-11-30")
    print(plan.solver, plan.objective, len(plan.items), len(plan.dropped))
    for task_id, facts in plan.explanations.items():
        print(task_id, facts[0]["text"])
"""

from . import cpsat, heuristic
from .explain import explain
from .service import available, solve, solve_heuristic

__all__ = ["solve", "solve_heuristic", "explain", "available", "cpsat", "heuristic"]
