"""各模块的可调参数。

所有配置都是纯数据类，``from_dict`` 会拒绝不认识的键，避免基准数据里写错参数
却被静默忽略。默认值经过基准集校核，见 ``docs/PLANNER_CORE.md``。
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any


def _check_keys(data: dict, cls) -> dict:
    if not isinstance(data, dict):
        raise ValueError(f"{cls.__name__} 需要对象。")
    known = {item.name for item in fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"{cls.__name__} 不认识的参数：{', '.join(sorted(unknown))}。")
    return {key: value for key, value in data.items()}


def _positive_int(value: int, name: str, *, allow_zero: bool = False) -> int:
    if type(value) is not int or value < (0 if allow_zero else 1):
        raise ValueError(f"{name} 需要{'非负' if allow_zero else '正'}整数。")
    return value


def _ratio(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= float(value) <= 1.0:
        raise ValueError(f"{name} 需要 0–1 的数字。")
    return float(value)


def _clock(value: str, name: str) -> str:
    import re
    if not isinstance(value, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError(f"{name} 需要 HH:MM。")
    return value


@dataclass
class NormalizationConfig:
    """归一化 + 去重/实体对齐。"""

    source_trust: dict = None  # type: ignore[assignment]
    confirmed_trust: dict = None  # type: ignore[assignment]
    recency_window_days: int = 14
    title_similarity: float = 0.72
    date_tolerance_days: int = 1
    confidence_floor: float = 0.6
    max_cluster_size: int = 20

    def __post_init__(self) -> None:
        if self.source_trust is None:
            self.source_trust = {"moodle": 0.95, "artemis": 0.95, "tumonline": 0.98,
                                 "gmail": 0.72, "outlook": 0.72, "exchange": 0.7,
                                 "forum": 0.65, "manual": 0.8}
        if self.confirmed_trust is None:
            self.confirmed_trust = {"official": 1.0, "professor": 0.95, "tutor": 0.9,
                                    "student": 0.5, "unknown": 0.45}
        if not isinstance(self.source_trust, dict) or not isinstance(self.confirmed_trust, dict):
            raise ValueError("来源可信度表必须是对象。")
        for key, value in {**self.source_trust, **self.confirmed_trust}.items():
            if not isinstance(key, str):
                raise ValueError("可信度表的键必须是字符串。")
            _ratio(value, f"可信度 {key}")
        self.recency_window_days = _positive_int(self.recency_window_days, "recency_window_days")
        self.date_tolerance_days = _positive_int(self.date_tolerance_days, "date_tolerance_days", allow_zero=True)
        self.max_cluster_size = _positive_int(self.max_cluster_size, "max_cluster_size")
        self.title_similarity = _ratio(self.title_similarity, "title_similarity")
        self.confidence_floor = _ratio(self.confidence_floor, "confidence_floor")

    def to_dict(self) -> dict:
        return {"source_trust": dict(self.source_trust), "confirmed_trust": dict(self.confirmed_trust),
                "recency_window_days": self.recency_window_days,
                "title_similarity": self.title_similarity,
                "date_tolerance_days": self.date_tolerance_days,
                "confidence_floor": self.confidence_floor,
                "max_cluster_size": self.max_cluster_size}

    @classmethod
    def from_dict(cls, data: dict | None) -> "NormalizationConfig":
        return cls(**_check_keys(data or {}, cls))


@dataclass
class ConflictConfig:
    """冲突规则引擎。"""

    day_start: str = "07:00"
    day_end: str = "23:00"
    daily_cap_minutes: int = 240
    implausible_start: str = "00:00"
    implausible_end: str = "05:00"
    commute_buffer_minutes: int = 10
    low_confidence: float = 0.6

    def __post_init__(self) -> None:
        _clock(self.day_start, "day_start")
        _clock(self.day_end, "day_end")
        _clock(self.implausible_start, "implausible_start")
        _clock(self.implausible_end, "implausible_end")
        self.daily_cap_minutes = _positive_int(self.daily_cap_minutes, "daily_cap_minutes")
        self.commute_buffer_minutes = _positive_int(self.commute_buffer_minutes,
                                                    "commute_buffer_minutes", allow_zero=True)
        self.low_confidence = _ratio(self.low_confidence, "low_confidence")

    def to_dict(self) -> dict:
        return {"day_start": self.day_start, "day_end": self.day_end,
                "daily_cap_minutes": self.daily_cap_minutes,
                "implausible_start": self.implausible_start,
                "implausible_end": self.implausible_end,
                "commute_buffer_minutes": self.commute_buffer_minutes,
                "low_confidence": self.low_confidence}

    @classmethod
    def from_dict(cls, data: dict | None) -> "ConflictConfig":
        return cls(**_check_keys(data or {}, cls))


@dataclass
class KnowledgeConfig:
    """BKT / 简化 IRT 与复习预算。"""

    p_l0: float = 0.3
    p_transit: float = 0.15
    p_slip: float = 0.1
    p_guess: float = 0.2
    em_iterations: int = 60
    em_tolerance: float = 1e-6
    param_floor: float = 0.01
    param_ceiling: float = 0.99
    irt_iterations: int = 120
    irt_learning_rate: float = 0.15
    irt_regularization: float = 0.5
    review_budget_minutes: int = 120
    min_block_minutes: int = 15
    max_block_minutes: int = 90
    forgetting_base_days: float = 7.0
    forgetting_scale_days: float = 21.0
    understanding_weights: dict = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.understanding_weights is None:
            self.understanding_weights = {"understood": 0.85, "hard": 0.5, "not_understood": 0.15}
        for name in ("p_l0", "p_transit", "p_slip", "p_guess"):
            _ratio(getattr(self, name), name)
        self.param_floor = _ratio(self.param_floor, "param_floor")
        self.param_ceiling = _ratio(self.param_ceiling, "param_ceiling")
        if self.param_floor >= self.param_ceiling:
            raise ValueError("param_floor 必须小于 param_ceiling。")
        self.em_iterations = _positive_int(self.em_iterations, "em_iterations")
        self.irt_iterations = _positive_int(self.irt_iterations, "irt_iterations")
        self.review_budget_minutes = _positive_int(self.review_budget_minutes, "review_budget_minutes")
        self.min_block_minutes = _positive_int(self.min_block_minutes, "min_block_minutes")
        self.max_block_minutes = _positive_int(self.max_block_minutes, "max_block_minutes")
        if self.min_block_minutes > self.max_block_minutes:
            raise ValueError("min_block_minutes 不能大于 max_block_minutes。")
        if not isinstance(self.understanding_weights, dict) or any(
                key not in ("understood", "hard", "not_understood") for key in self.understanding_weights):
            raise ValueError("understanding_weights 只接受 understood/hard/not_understood。")
        for key, value in self.understanding_weights.items():
            _ratio(value, f"understanding_weights.{key}")

    def to_dict(self) -> dict:
        return {item.name: getattr(self, item.name) for item in fields(self)}

    @classmethod
    def from_dict(cls, data: dict | None) -> "KnowledgeConfig":
        return cls(**_check_keys(data or {}, cls))


@dataclass
class SchedulingConfig:
    """约束排程。目标里的权重都是「每个优先级点」的整数分。"""

    slot_minutes: int = 30
    days: int = 7
    day_start: str = "07:00"
    day_end: str = "23:00"
    daily_cap_minutes: int = 240
    commitment_buffer_minutes: int = 10
    max_chunks: int = 2
    min_chunk_minutes: int = 30
    max_chunk_minutes: int = 120
    on_time_reward: int = 1000
    late_reward: int = 200
    late_penalty_per_hour: int = 10
    chunk_penalty: int = 20
    time_limit_seconds: float = 5.0
    workers: int = 1  # 单线程保证同一输入得到同一份计划；规模大时可手动调高
    heuristics_iterations: int = 200

    def __post_init__(self) -> None:
        self.slot_minutes = _positive_int(self.slot_minutes, "slot_minutes")
        self.days = _positive_int(self.days, "days")
        if self.days != 7:
            raise ValueError("目前只支持一周 7 天。")
        _clock(self.day_start, "day_start")
        _clock(self.day_end, "day_end")
        if self.day_end <= self.day_start:
            raise ValueError("day_end 必须晚于 day_start。")
        self.daily_cap_minutes = _positive_int(self.daily_cap_minutes, "daily_cap_minutes")
        self.commitment_buffer_minutes = _positive_int(self.commitment_buffer_minutes,
                                                       "commitment_buffer_minutes", allow_zero=True)
        self.max_chunks = _positive_int(self.max_chunks, "max_chunks")
        self.min_chunk_minutes = _positive_int(self.min_chunk_minutes, "min_chunk_minutes")
        self.max_chunk_minutes = _positive_int(self.max_chunk_minutes, "max_chunk_minutes")
        if self.min_chunk_minutes > self.max_chunk_minutes:
            raise ValueError("min_chunk_minutes 不能大于 max_chunk_minutes。")
        for name in ("on_time_reward", "late_reward", "late_penalty_per_hour", "chunk_penalty",
                     "heuristics_iterations"):
            setattr(self, name, _positive_int(getattr(self, name), name, allow_zero=name == "chunk_penalty"))
        if not isinstance(self.time_limit_seconds, (int, float)) or self.time_limit_seconds <= 0:
            raise ValueError("time_limit_seconds 需要正数。")
        self.workers = _positive_int(self.workers, "workers")

    def to_dict(self) -> dict:
        return {item.name: getattr(self, item.name) for item in fields(self)}

    @classmethod
    def from_dict(cls, data: dict | None) -> "SchedulingConfig":
        return cls(**_check_keys(data or {}, cls))
