"""复用仓库已有模块的适配层（薄封装，不复制业务逻辑）。"""

from .legacy import (
    default_course_map, legacy_conflict_report, legacy_observations, progress_events,
    read_commute, read_timetable,
)

__all__ = [
    "legacy_observations", "read_timetable", "read_commute", "progress_events",
    "legacy_conflict_report", "default_course_map",
]
