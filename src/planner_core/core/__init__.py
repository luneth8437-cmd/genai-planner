"""共享核心：领域模型、时间坐标、配置、存储。

各功能子包只依赖 ``core`` 和标准库；跨子包调用统一走 ``pipeline``，
避免五个功能互相 import 成一团。
"""

from .config import ConflictConfig, KnowledgeConfig, NormalizationConfig, SchedulingConfig
from .errors import CoreError, StorageError, ValidationError
from .model import (
    CanonicalTask, Commitment, Conflict, DroppedTask, Evidence, Observation, PlanResult,
    ReviewAllocation, ScheduledChunk, to_jsonable,
)
from .store import assert_safe_data, read_json, report_dir, write_json
from .timeutil import (
    DAYS_PER_WEEK, MINUTES_PER_DAY, WEEKDAY_LABELS, berlin_now, clock_minutes, day_hhmm,
    digest, iso_now, local_naive, minutes_clock, overlap, parse_date, span, week_minutes,
    week_start_of, weekday_index,
)

__all__ = [
    "ConflictConfig", "KnowledgeConfig", "NormalizationConfig", "SchedulingConfig",
    "CoreError", "StorageError", "ValidationError",
    "CanonicalTask", "Commitment", "Conflict", "DroppedTask", "Evidence", "Observation",
    "PlanResult", "ReviewAllocation", "ScheduledChunk", "to_jsonable",
    "assert_safe_data", "read_json", "report_dir", "write_json",
    "DAYS_PER_WEEK", "MINUTES_PER_DAY", "WEEKDAY_LABELS", "berlin_now", "clock_minutes",
    "day_hhmm", "digest", "iso_now", "local_naive", "minutes_clock", "overlap", "parse_date",
    "span", "week_minutes", "week_start_of", "weekday_index",
]
