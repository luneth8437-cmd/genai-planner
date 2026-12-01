"""跨模块共享的领域模型。

设计原则：
* 所有对象都能直接序列化成 JSON（``to_dict``），方便写报告、网页接口和基准数据；
* 时间一律存字符串（ISO 8601 或 ``HH:MM``），避免 pickle 和时区丢失；
* 观测（Observation）是「一条来源记录」，任务（CanonicalTask）是「合并后的实体」，
  两者分开，归一化/去重模块才能解释每个字段最终采信了哪条证据。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

from .timeutil import (
    DAYS_PER_WEEK, WEEKDAY_LABELS, day_hhmm, digest, local_naive, minutes_clock, parse_date,
)


# ---------------------------------------------------------------- 证据与观测

@dataclass
class Evidence:
    """一条来源证据；字段级采信记录也复用它。"""

    source: str
    source_id: str | None = None
    url: str | None = None
    quote: str | None = None
    published_at: str | None = None
    confidence: float = 1.0
    confirmed_by: str = "unknown"  # official / professor / tutor / student / unknown

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Evidence":
        if not isinstance(data, dict) or not isinstance(data.get("source"), str):
            raise ValueError("证据缺少 source。")
        known = {key: data[key] for key in cls.__dataclass_fields__ if key in data}
        return cls(**known)


@dataclass
class Observation:
    """单条来源记录（已做单记录归一化，但尚未与其他记录合并）。"""

    source: str
    title: str
    source_id: str | None = None
    course_key: str | None = None
    course: str | None = None
    semester: str | None = None
    task_type: str = "unknown"
    task_number: int | None = None
    due_at: str | None = None
    due_date: str | None = None
    due_precision: str | None = None
    release_at: str | None = None
    start_at: str | None = None
    end_at: str | None = None
    location: str | None = None
    url: str | None = None
    quote: str | None = None
    published_at: str | None = None
    confidence: float = 1.0
    confirmed_by: str = "unknown"
    completed: bool | None = None
    cancelled: bool | None = None
    issues: dict = field(default_factory=dict)
    requires_review: bool = False
    raw: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("观测必须带来源。")
        if not isinstance(self.title, str) or not self.title.strip():
            raise ValueError("观测必须带标题。")
        if not isinstance(self.issues, dict):
            raise ValueError("issues 必须是对象。")
        self.confidence = _confidence(self.confidence)
        if self.task_number is not None and type(self.task_number) is not int:
            raise ValueError("题号必须是整数或 null。")

    def stable_id(self) -> str:
        return digest([self.source, self.source_id, self.url, self.title,
                       self.due_at or self.due_date, self.published_at])

    def evidence(self) -> Evidence:
        return Evidence(source=self.source, source_id=self.source_id, url=self.url,
                        quote=self.quote, published_at=self.published_at,
                        confidence=self.confidence, confirmed_by=self.confirmed_by)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Observation":
        if not isinstance(data, dict):
            raise ValueError("观测必须是对象。")
        known = {key: data[key] for key in cls.__dataclass_fields__ if key in data}
        return cls(**known)

    @classmethod
    def from_legacy(cls, item: dict, *, confirmed_by: str | None = None) -> "Observation":
        """把 study_check.normalized_tasks 的单条输出转成核心模型。"""
        if not isinstance(item, dict):
            raise ValueError("归一化记录必须是对象。")
        times = item.get("times") or {}
        due = times.get("due") or {}
        platform = str(item.get("source") or "").partition(":")[0]
        issues = item.get("issues") or {}
        confidence = item.get("confidence")
        if confidence is None:
            confidence = max(0.3, 1.0 - 0.15 * len(issues))
        raw = {key: item.get(key) for key in ("source", "source_id", "title", "url", "raw_course",
                                              "raw_due", "course_key", "semester")}
        review = item.get("source_date_review")
        if review:
            raw["source_date_review"] = {"id": review["id"], "confirmation": review["confirmation"]}
        return cls(
            source=item["source"], source_id=item.get("source_id"), title=item.get("title") or "",
            course_key=item.get("course_key"), course=item.get("course"), semester=item.get("semester"),
            task_type=item.get("task_type") or "unknown", task_number=item.get("task_number"),
            due_at=item.get("due_at") or due.get("at"), due_date=item.get("due_date") or due.get("date"),
            due_precision=due.get("precision"), release_at=item.get("release_at"),
            start_at=item.get("start_at"), end_at=item.get("end_at"), location=item.get("location"),
            url=item.get("url"), quote=item.get("quote"), published_at=item.get("published_at"),
            confidence=confidence,
            confirmed_by=confirmed_by or item.get("confirmed_by")
            or ("official" if platform in ("moodle", "artemis", "tumonline") else "unknown"),
            completed=item.get("completed"), cancelled=item.get("cancelled"),
            issues=dict(issues), requires_review=bool(item.get("requires_review")),
            raw=raw,
        )


def _confidence(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("置信度必须是 0–1 的数字。") from None
    if not 0.0 <= number <= 1.0:
        raise ValueError("置信度必须在 0–1 之间。")
    return round(number, 4)


# ---------------------------------------------------------------- 合并后的任务

DEFAULT_DURATION = {
    "assignment": 90, "exercise": 60, "quiz": 30, "exam": 120, "practice_exam": 120,
    "lecture": 60, "tutorial": 90, "project": 180, "reading": 60, "review": 45,
    "registration": 15, "withdrawal": 15, "notice": 10, "schedule": 15, "grade": 10,
}


@dataclass
class CanonicalTask:
    """去重合并后的一个可执行任务（同一份作业/考试只保留一条）。"""

    task_id: str
    title: str
    course_key: str | None
    task_type: str
    task_number: int | None = None
    course: str | None = None
    semester: str | None = None
    due_at: str | None = None
    due_date: str | None = None
    due_precision: str | None = None
    release_at: str | None = None
    location: str | None = None
    priority: int = 3
    duration_min: int | None = None
    completed: bool | None = None
    cancelled: bool | None = None
    confidence: float = 1.0
    requires_review: bool = False
    issues: list[dict] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    observation_ids: list[str] = field(default_factory=list)
    field_choice: dict[str, dict] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id:
            raise ValueError("任务需要编号。")
        self.priority = int(self.priority)
        if not 1 <= self.priority <= 5:
            raise ValueError("优先级必须在 1–5 之间。")
        if self.duration_min is not None:
            self.duration_min = int(self.duration_min)
            if self.duration_min <= 0:
                raise ValueError("任务时长必须为正。")
        self.confidence = _confidence(self.confidence)

    def effective_duration(self) -> int:
        return self.duration_min or DEFAULT_DURATION.get(self.task_type, 60)

    def deadline(self) -> str | None:
        return self.due_at or self.due_date

    def deadline_at(self) -> datetime | None:
        """柏林本地截止时刻；只有日期时按当天 23:59 处理，便于排程和冲突检测。"""
        if self.due_at:
            try:
                return local_naive(self.due_at)
            except (TypeError, ValueError):
                pass
        if self.due_date:
            try:
                return datetime.combine(parse_date(self.due_date), time(23, 59))
            except (TypeError, ValueError):
                return None
        return None

    def to_dict(self) -> dict:
        data = asdict(self)
        data["evidence"] = [item.to_dict() for item in self.evidence]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "CanonicalTask":
        if not isinstance(data, dict):
            raise ValueError("任务必须是对象。")
        payload = dict(data)
        payload["evidence"] = [Evidence.from_dict(e) if isinstance(e, dict) else e
                               for e in payload.get("evidence", [])]
        known = {key: payload[key] for key in cls.__dataclass_fields__ if key in payload}
        return cls(**known)


# ---------------------------------------------------------------- 固定安排与排程结果

@dataclass
class Commitment:
    """固定安排：课程、考试、通勤等不能移动的时间块。"""

    id: str
    title: str
    date: str
    start: str
    end: str
    course_key: str | None = None
    location: str | None = None
    kind: str = "class"
    source: str = "baseline"

    def __post_init__(self) -> None:
        parse_date(self.date)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ScheduledChunk:
    """排程结果里的一段（一个任务可以拆成多段）。"""

    task_id: str
    title: str
    start: int  # 周内绝对分钟数
    end: int
    course_key: str | None = None
    priority: int = 3
    kind: str = "task"
    chunk_index: int = 0
    chunk_count: int = 1
    deadline: str | None = None

    @property
    def minutes(self) -> int:
        return self.end - self.start

    def view(self, week_start: str, slot_minutes: int = 30) -> dict:
        start_day, start_clock = day_hhmm(self.start)
        end_day, end_clock = day_hhmm(self.end)
        return {
            "task_id": self.task_id, "title": self.title, "course_key": self.course_key,
            "date": (parse_date(week_start) + timedelta(days=start_day)).isoformat(),
            "weekday": WEEKDAY_LABELS[start_day], "day": start_day,
            "start": start_clock, "end": end_clock,
            "slot_start": self.start // slot_minutes, "slot_end": self.end // slot_minutes,
            "minutes": self.minutes, "priority": self.priority, "kind": self.kind,
            "chunk_index": self.chunk_index, "chunk_count": self.chunk_count,
            "deadline": self.deadline, "crosses_midnight": end_day != start_day,
        }

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class DroppedTask:
    task_id: str
    title: str
    reason_code: str
    detail: str
    course_key: str | None = None
    priority: int = 3
    duration_min: int = 0
    deadline: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PlanResult:
    solver: str
    status: str
    objective: int
    week_start: str
    generated_at: str
    items: list[ScheduledChunk] = field(default_factory=list)
    dropped: list[DroppedTask] = field(default_factory=list)
    diagnostics: dict = field(default_factory=dict)
    explanations: dict[str, list[dict]] = field(default_factory=dict)
    solve_ms: float = 0.0

    def to_dict(self, slot_minutes: int = 30) -> dict:
        items = [item.view(self.week_start, slot_minutes) for item in self.items]
        return {
            "solver": self.solver, "status": self.status, "objective": self.objective,
            "week_start": self.week_start, "generated_at": self.generated_at,
            "solve_ms": round(self.solve_ms, 3),
            "items": sorted(items, key=lambda row: (row["start"], row["task_id"])),
            "dropped": [item.to_dict() for item in self.dropped],
            "diagnostics": self.diagnostics,
            "explanations": self.explanations,
        }

    def minutes_by_day(self) -> dict[int, int]:
        usage = {day: 0 for day in range(DAYS_PER_WEEK)}
        for item in self.items:
            usage[item.start // 1440] += item.minutes
        return usage

    def task_ids(self) -> set[str]:
        return {item.task_id for item in self.items}


# ---------------------------------------------------------------- 画像与冲突

@dataclass
class ReviewAllocation:
    topic_id: str
    course_key: str
    title: str
    mastery: float
    uncertainty: float
    exam_weight: float
    minutes: int
    priority: int
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Conflict:
    id: str
    rule: str
    severity: str  # blocking / warning
    title: str
    detail: str
    affected: list[str] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)
    suggestions: list[dict] = field(default_factory=list)
    confidence: float = 1.0

    def __post_init__(self) -> None:
        if self.severity not in ("blocking", "warning"):
            raise ValueError("冲突严重度只能是 blocking 或 warning。")
        self.confidence = _confidence(self.confidence)

    def to_dict(self) -> dict:
        return asdict(self)


def to_jsonable(value: Any) -> Any:
    """递归转换 dataclass / date / tuple，供 json.dumps 使用。"""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(item) for item in value]
    if hasattr(value, "to_dict"):
        return to_jsonable(value.to_dict())
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"无法序列化 {type(value).__name__}")
