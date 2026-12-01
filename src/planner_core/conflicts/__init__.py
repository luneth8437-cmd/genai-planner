"""冲突检测规则引擎：计划一致性、时间合理性、来源矛盾、容量缺口。"""

from .engine import CONFLICT_RULES, conflict_key, detect, task_deadline

__all__ = ["CONFLICT_RULES", "detect", "task_deadline", "conflict_key"]
