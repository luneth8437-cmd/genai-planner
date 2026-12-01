"""来源可信度：官方教务系统 > 教授/助教通知 > 学生转述；越新的更正越可信。"""

from __future__ import annotations

from datetime import datetime

from ..core.timeutil import local_naive


def platform(source: str) -> str:
    if not isinstance(source, str) or not source:
        return "unknown"
    return source.partition(":")[0].strip().casefold()


def source_trust(observation, config) -> float:
    return float(config.source_trust.get(platform(observation.source), 0.6))


def confirmed_trust(observation, config) -> float:
    return float(config.confirmed_trust.get(observation.confirmed_by or "unknown", 0.45))


def effective_trust(observation, config) -> float:
    """来源与身份可信度的平均；0–1。"""
    return round(0.5 * source_trust(observation, config) + 0.5 * confirmed_trust(observation, config), 4)


def precision_rank(precision: str | None) -> int:
    return {"datetime": 2, "date": 1}.get(precision or "", 0)


def published_moment(observation) -> datetime | None:
    try:
        return local_naive(observation.published_at) if observation.published_at else None
    except (TypeError, ValueError):
        return None


def recency(observation, config, now: datetime | None = None) -> float:
    """0–1；不知道发布时间时为 0，比任何旧记录都差一点。"""
    moment = published_moment(observation)
    if moment is None:
        return 0.0
    reference = local_naive(now) if now is not None else datetime.now()
    age_days = max(0.0, (reference - moment).total_seconds() / 86400)
    if age_days >= config.recency_window_days:
        return 0.0
    return round(1.0 - age_days / config.recency_window_days, 4)


def choice_score(observation, config, now: datetime | None = None) -> tuple[float, int, float]:
    """字段采信排序：可信度优先，其次时间精度，最后新旧。"""
    return (effective_trust(observation, config), precision_rank(observation.due_precision),
            recency(observation, config, now))


def is_official(observation) -> bool:
    return observation.confirmed_by == "official" or platform(observation.source) in (
        "moodle", "artemis", "tumonline")
