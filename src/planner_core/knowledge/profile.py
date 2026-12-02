"""知识点掌握画像与考前复习预算。

两件事：

* ``build_profile`` 把一条条学习事件按 ``(course_key, topic)`` 分组，组内按时间排序，
  把「测验正确度 / 理解程度 / 任务完成度 / 考试得分」换算成 0–1 的软观测，
  用 :class:`~planner_core.knowledge.bkt.BKTModel` 拟合每组，输出逐课程、逐知识点的画像；
* ``review_plan`` 用画像里的掌握度、考试权重和遗忘速度算「复习需求」，按需求比例
  把预算分给最该复习的知识点，返回 :class:`~planner_core.core.model.ReviewAllocation`。

时间约定（与 ``planner_core.core`` 一致）：字符串按 ``YYYY-MM-DD`` 或 ISO 8601 解析，
带时区的转成柏林本地时间，不带时区的视为本地时间；``now`` 缺省为柏林当前时间。
同样的输入（含 ``now``）必然得到同样的输出，不使用随机数。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import datetime

from ..core.config import KnowledgeConfig
from ..core.model import ReviewAllocation
from ..core.timeutil import berlin_now, digest, local_naive
from .bkt import BKTModel

__all__ = ["KnowledgeEvent", "build_profile", "review_plan"]

#: 允许的事件类型。
_KINDS = ("quiz", "understanding", "task", "exam")
#: 理解程度可以写成这三个字符串（也可以用 0 / 0.5 / 1 表示）。
_UNDERSTANDING_CODES = ("understood", "hard", "not_understood")
#: 画像与预算的固定上限。
_SUMMARY_ITEMS = 5
_MAX_REVIEW_TOPICS = 8
_DEFAULT_EXAM_WEIGHT = 0.5
_ROUND_MINUTES = 5


# ------------------------------------------------------------------ 小工具

def _coerce_config(config: KnowledgeConfig | None) -> KnowledgeConfig:
    if config is None:
        return KnowledgeConfig()
    if not isinstance(config, KnowledgeConfig):
        raise ValueError("config 必须是 KnowledgeConfig 或 None。")
    return config


def _number(value, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数字，收到 {type(value).__name__}。")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数字。")
    return number


def _unit_number(value, *, name: str) -> float:
    number = _number(value, name=name)
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{name} 必须在 0–1 之间。")
    return number


def _non_empty_text(value, *, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空字符串。")
    return value


def _as_local_naive(value, *, name: str) -> datetime:
    """把 ISO 字符串 / datetime 统一成柏林本地 naive 时间。"""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return berlin_now(value).replace(tzinfo=None)
        return value
    if isinstance(value, str) and value.strip():
        return local_naive(value)
    raise ValueError(f"{name} 必须是 ISO 时间字符串或 datetime。")


def _resolve_now(now) -> datetime:
    if now is None:
        return berlin_now().replace(tzinfo=None)
    return _as_local_naive(now, name="now")


def _round_to_five(value: float) -> int:
    """四舍五入到 5 分钟的整数倍（.5 向上，避免银行家舍入带来的意外）。"""
    return int(math.floor(value / _ROUND_MINUTES + 0.5)) * _ROUND_MINUTES


def _floor_to_five(value: float) -> int:
    return int(math.floor(value / _ROUND_MINUTES)) * _ROUND_MINUTES


def _block_minutes(ideal: float, config: KnowledgeConfig) -> int:
    """把理想分钟数夹到 ``[min_block, max_block]`` 并取整到 5 分钟。"""
    low = int(config.min_block_minutes)
    high = int(config.max_block_minutes)
    minutes = _round_to_five(min(high, max(low, float(ideal))))
    return min(high, max(low, minutes))


# ------------------------------------------------------------------ 事件

@dataclass
class KnowledgeEvent:
    """一条学习事件。

    ``kind`` 决定 ``value`` 的含义：

    * ``quiz``：本次测验的正确度，0–1；
    * ``understanding``：理解程度，0 / 0.5 / 1（或 ``understood`` / ``hard`` /
      ``not_understood``），建画像时按 ``config.understanding_weights`` 映射成软观测；
    * ``task``：任务完成度，0–1；
    * ``exam``：考试得分率，0–1，当作强证据。

    ``weight`` 是 0–1 的证据权重（例如低置信度的自评可以给小权重），``at`` 为 ISO
    时间，``None`` 表示用建画像时的 ``now``。
    """

    course_key: str
    topic: str
    kind: str
    value: float
    weight: float = 1.0
    at: str | None = None
    source: str = "manual"
    detail: str | None = None

    def __post_init__(self) -> None:
        self.course_key = _non_empty_text(self.course_key, name="course_key")
        self.topic = _non_empty_text(self.topic, name="topic")
        if self.kind not in _KINDS:
            raise ValueError(f"kind 只能是 {'/'.join(_KINDS)}，收到 {self.kind!r}。")
        self.value = _event_value(self.kind, self.value)
        self.weight = _unit_number(self.weight, name="weight")
        if self.at is not None:
            if not isinstance(self.at, str) or not self.at.strip():
                raise ValueError("at 必须是 ISO 时间字符串或 None。")
            local_naive(self.at)
            self.at = self.at.strip()
        self.source = _non_empty_text(self.source, name="source")
        if self.detail is not None and not isinstance(self.detail, str):
            raise ValueError("detail 必须是字符串或 None。")

    def to_dict(self) -> dict:
        return asdict(self)


def _event_value(kind: str, value) -> float:
    """校验并规范化 ``KnowledgeEvent.value``。"""
    if isinstance(value, str):
        # 只允许理解程度用分类名写法；数值语义仍以 config.understanding_weights 为准。
        if kind != "understanding" or value not in _UNDERSTANDING_CODES:
            raise ValueError("只有 understanding 事件可以用 understood/hard/not_understood 取值。")
        return value
    return _unit_number(value, name="value")


def _understanding_observation(value, config: KnowledgeConfig) -> float:
    """把理解程度换算成 0–1 软观测。

    ``config.understanding_weights`` 给出三个锚点（not_understood / hard / understood），
    0 与 0.5、0.5 与 1 之间线性插值，所以传 0.7 这样的连续值也能得到合理结果。
    """
    weights = config.understanding_weights or {}
    fallback = KnowledgeConfig().understanding_weights or {}
    if isinstance(value, str):
        weight = weights.get(value, fallback.get(value))
        if weight is None:
            raise ValueError(f"understanding_weights 缺少 {value!r} 的取值。")
        return _unit_number(weight, name="understanding_weights")
    low = float(weights.get("not_understood", fallback.get("not_understood", 0.15)))
    mid = float(weights.get("hard", fallback.get("hard", 0.5)))
    high = float(weights.get("understood", fallback.get("understood", 0.85)))
    if value <= 0.5:
        result = low + (mid - low) * (value / 0.5)
    else:
        result = mid + (high - mid) * ((value - 0.5) / 0.5)
    return _unit_number(result, name="understanding 观测")


# ------------------------------------------------------------------ 画像

def _coerce_event(raw, index: int) -> KnowledgeEvent:
    """接受 ``KnowledgeEvent`` 或同名字段的对象。"""
    if isinstance(raw, KnowledgeEvent):
        return raw
    if isinstance(raw, dict):
        known = set(KnowledgeEvent.__dataclass_fields__)
        unknown = set(raw) - known
        if unknown:
            raise ValueError(f"第 {index} 个事件有不认识的字段：{', '.join(sorted(unknown))}。")
        try:
            return KnowledgeEvent(**raw)
        except TypeError as exc:
            raise ValueError(f"第 {index} 个事件缺少必要字段。") from exc
    raise ValueError(f"第 {index} 个事件必须是 KnowledgeEvent 或对象字典。")


def _observation(event: KnowledgeEvent, config: KnowledgeConfig) -> float:
    if event.kind == "understanding":
        return _understanding_observation(event.value, config)
    return float(event.value)


def _validate_courses(courses) -> dict[str, str]:
    if courses is None:
        return {}
    if not isinstance(courses, dict):
        raise ValueError("courses 必须是 {course_key: 显示名} 的对象。")
    result: dict[str, str] = {}
    for key, value in courses.items():
        result[_non_empty_text(key, name="courses 的键")] = _non_empty_text(
            value, name=f"courses[{key!r}]")
    return result


def _topic_payload(course_key: str, topic: str, model: BKTModel, result: dict | None,
                   values: list[float], weights: list[float],
                   events: int, last_at: str) -> dict:
    """组装单个知识点的画像条目（证据不足时给先验和不确定度 1）。"""
    if result is None or not values:
        mastery = float(model.p_l0)
        uncertainty = 1.0
        params = {
            "p_l0": float(model.p_l0),
            "p_transit": float(model.p_transit),
            "p_slip": float(model.p_slip),
            "p_guess": float(model.p_guess),
            "log_likelihood": 0.0,
            "iterations": 0,
        }
    else:
        mastery = model.mastery(values, weights)
        uncertainty = model.uncertainty(values, weights)
        params = {
            "p_l0": float(result["p_l0"]),
            "p_transit": float(result["p_transit"]),
            "p_slip": float(result["p_slip"]),
            "p_guess": float(result["p_guess"]),
            "log_likelihood": float(result["log_likelihood"]),
            "iterations": int(result["iterations"]),
        }
    return {
        "topic_id": digest([course_key, topic]),
        "topic": topic,
        "mastery": round(float(mastery), 6),
        "uncertainty": round(float(uncertainty), 6),
        "evidence_count": int(len(values)),
        "last_practiced_at": last_at,
        "params": params,
        "events": int(events),
    }


def build_profile(events, *, courses=None, config=None, now=None) -> dict:
    """把学习事件汇总成逐课程、逐知识点的掌握画像。

    参数
    ----
    events
        可迭代的 :class:`KnowledgeEvent`（也接受同名字段的对象字典）。
    courses
        可选的 ``{course_key: 显示名}``，命中时在课程条目里多给一个 ``course`` 字段。
    config
        可选的 :class:`~planner_core.core.config.KnowledgeConfig`。
    now
        当前时间（ISO 字符串或 datetime），缺省为柏林当前时间；既是 ``generated_at``，
        也是 ``at=None`` 事件的练习时间。

    返回
    ----
    ``{"version": 1, "generated_at": ..., "courses": [...], "summary": {...}}``，
    课程按 ``course_key`` 排序，课程内知识点按掌握度从低到高（薄弱的在前）。
    """
    cfg = _coerce_config(config)
    moment = _resolve_now(now)
    names = _validate_courses(courses)
    if isinstance(events, (str, bytes)):
        raise ValueError("events 必须是事件的可迭代对象。")
    try:
        raw_events = list(events)
    except TypeError:
        raise ValueError("events 必须是事件的可迭代对象。") from None

    groups: dict[tuple[str, str], list[tuple[datetime, int, KnowledgeEvent]]] = {}
    for index, raw in enumerate(raw_events):
        event = _coerce_event(raw, index)
        moment_of = moment if event.at is None else local_naive(event.at)
        groups.setdefault((event.course_key, event.topic), []).append((moment_of, index, event))

    course_topics: dict[str, list[dict]] = {}
    for (course_key, topic), rows in sorted(groups.items(), key=lambda item: item[0]):
        rows.sort(key=lambda row: (row[0], row[1]))
        ordered = [row[2] for row in rows]
        values = [_observation(event, cfg) for event in ordered]
        weights = [float(event.weight) for event in ordered]
        usable = [(value, weight) for value, weight in zip(values, weights) if weight > 0.0]

        model = BKTModel(cfg)
        result = None
        if usable:
            usable_values = [item[0] for item in usable]
            usable_weights = [item[1] for item in usable]
            result = model.fit([usable_values], weights=[usable_weights])
        else:
            usable_values = []
            usable_weights = []

        last_at = rows[-1][0].isoformat(timespec="seconds")
        payload = _topic_payload(course_key, topic, model, result, usable_values,
                                 usable_weights, len(ordered), last_at)
        course_topics.setdefault(course_key, []).append(payload)

    courses_payload: list[dict] = []
    for course_key in sorted(course_topics):
        topics = sorted(course_topics[course_key],
                        key=lambda item: (item["mastery"], item["topic"]))
        total_weight = sum(topic["evidence_count"] if topic["evidence_count"] > 0 else 1
                           for topic in topics)
        if total_weight > 0:
            mastery = sum(topic["mastery"] * (topic["evidence_count"] or 1) for topic in topics)
            mastery = mastery / total_weight
            uncertainty = sum(topic["uncertainty"] * (topic["evidence_count"] or 1)
                              for topic in topics) / total_weight
        else:  # pragma: no cover - 每个课程至少有一个知识点
            mastery, uncertainty = float(cfg.p_l0), 1.0
        payload = {
            "course_key": course_key,
            "mastery": round(float(mastery), 6),
            "uncertainty": round(float(uncertainty), 6),
            "evidence_count": sum(topic["evidence_count"] for topic in topics),
            "topics": topics,
        }
        if course_key in names:
            payload["course"] = names[course_key]
        courses_payload.append(payload)

    flat = [(course["course_key"], topic) for course in courses_payload
            for topic in course["topics"]]
    weakest = sorted(flat, key=lambda item: (item[1]["mastery"], item[0], item[1]["topic"]))
    strongest = sorted(flat, key=lambda item: (-item[1]["mastery"], item[0], item[1]["topic"]))
    summary = {
        "weakest": [_summary_item(course_key, topic) for course_key, topic in weakest[:_SUMMARY_ITEMS]],
        "strongest": [_summary_item(course_key, topic)
                      for course_key, topic in strongest[:_SUMMARY_ITEMS]],
        "coverage": round(
            sum(1 for _course, topic in flat if topic["evidence_count"] > 0) / len(flat), 6
        ) if flat else 0.0,
    }
    return {
        "version": 1,
        "generated_at": moment.isoformat(timespec="seconds"),
        "courses": courses_payload,
        "summary": summary,
    }


def _summary_item(course_key: str, topic: dict) -> dict:
    return {
        "course_key": course_key,
        "topic": topic["topic"],
        "mastery": topic["mastery"],
        "uncertainty": topic["uncertainty"],
    }


# ------------------------------------------------------------------ 复习预算

def _validate_exam_weights(exam_weights) -> dict[str, float]:
    if exam_weights is None:
        return {}
    if not isinstance(exam_weights, dict):
        raise ValueError("exam_weights 必须是 {course_key: 0–1} 的对象。")
    result: dict[str, float] = {}
    for key, value in exam_weights.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("exam_weights 的键必须是非空字符串。")
        result[key] = _unit_number(value, name=f"exam_weights[{key!r}]")
    return result


def _resolve_budget(budget_minutes, config: KnowledgeConfig) -> int:
    if budget_minutes is None:
        return int(config.review_budget_minutes)
    minutes = _number(budget_minutes, name="budget_minutes")
    if minutes <= 0.0:
        raise ValueError("budget_minutes 必须为正数。")
    return int(round(minutes))


def _days_since(last_at, moment: datetime) -> float | None:
    """距上次练习的天数；``None`` 表示时间未知，非法时间视为输入错误。"""
    if last_at is None:
        return None
    last = _as_local_naive(last_at, name="last_practiced_at")
    return max(0.0, (moment - last).total_seconds() / 86400.0)


def review_plan(profile, *, exam_weights=None, budget_minutes=None, config=None,
                now=None) -> list[ReviewAllocation]:
    """按「薄弱程度 × 考试权重 × 遗忘速度」分配考前复习预算。

    需求 ``needs = (1 − mastery) × exam_weight × forgetting_factor``：掌握度越低、
    考试权重越高、距上次练习越久（遗忘系数越大）的知识点越靠前。预算按需求比例分，
    单块夹在 ``config.min_block_minutes`` 与 ``config.max_block_minutes`` 之间、按 5 分钟
    取整，最多 8 个知识点，总量不超过 ``budget_minutes``。

    返回 ``ReviewAllocation`` 列表，按需求从高到低排列，``priority`` 取 1–5
    （越弱越靠前，超出 5 个的都用 5）。
    """
    cfg = _coerce_config(config)
    if not isinstance(profile, dict):
        raise ValueError("profile 必须是 build_profile 返回的对象。")
    courses = profile.get("courses")
    if not isinstance(courses, list):
        raise ValueError("profile 缺少 courses 列表。")
    weights = _validate_exam_weights(exam_weights)
    budget = _resolve_budget(budget_minutes, cfg)
    moment = _resolve_now(now)

    candidates: list[dict] = []
    for course in courses:
        if not isinstance(course, dict):
            raise ValueError("profile.courses 里的每一项必须是对象。")
        course_key = _non_empty_text(course.get("course_key"), name="course_key")
        exam_weight = weights.get(course_key, _DEFAULT_EXAM_WEIGHT)
        topics = course.get("topics", [])
        if topics is None:
            continue
        if not isinstance(topics, list):
            raise ValueError(f"课程 {course_key} 的 topics 必须是列表。")
        for topic in topics:
            if not isinstance(topic, dict):
                raise ValueError(f"课程 {course_key} 的 topics 每一项必须是对象。")
            name = _non_empty_text(topic.get("topic"), name="topic")
            mastery = _unit_number(topic.get("mastery"), name=f"{course_key}/{name} 的 mastery")
            uncertainty = _unit_number(topic.get("uncertainty", 0.0),
                                       name=f"{course_key}/{name} 的 uncertainty")
            days = _days_since(topic.get("last_practiced_at"), moment)
            forgetting = _forgetting_factor(days, cfg)
            needs = (1.0 - mastery) * exam_weight * forgetting
            if needs <= 0.0:
                continue
            candidates.append({
                "course_key": course_key,
                "topic": name,
                "topic_id": _topic_id(topic, course_key, name),
                "mastery": mastery,
                "uncertainty": uncertainty,
                "exam_weight": exam_weight,
                "days": days,
                "forgetting": forgetting,
                "needs": needs,
            })

    candidates.sort(key=lambda item: (-item["needs"], item["mastery"],
                                      item["course_key"], item["topic"]))
    chosen = candidates[:_MAX_REVIEW_TOPICS]
    if not chosen:
        return []

    allocations = _allocate_minutes(chosen, budget, cfg)
    result: list[ReviewAllocation] = []
    for index, (candidate, minutes) in enumerate(zip(chosen, allocations)):
        if minutes <= 0:
            continue
        priority = min(5, index + 1)
        result.append(ReviewAllocation(
            topic_id=candidate["topic_id"],
            course_key=candidate["course_key"],
            title=candidate["topic"],
            mastery=float(candidate["mastery"]),
            uncertainty=float(candidate["uncertainty"]),
            exam_weight=float(candidate["exam_weight"]),
            minutes=int(minutes),
            priority=int(priority),
            reason=_reason(candidate, minutes, cfg),
        ))
    return result


def _topic_id(topic: dict, course_key: str, name: str) -> str:
    raw = topic.get("topic_id")
    if isinstance(raw, str) and raw.strip():
        return raw
    return digest([course_key, name])


def _forgetting_factor(days: float | None, config: KnowledgeConfig) -> float:
    """遗忘系数：1 表示刚练过，越大越该复习。

    超过 ``config.forgetting_base_days`` 之后才开始上升，上升速度由
    ``config.forgetting_scale_days`` 控制，上限趋近 2。上次练习时间未知时按
    「最久未练」处理。
    """
    base = max(0.0, float(getattr(config, "forgetting_base_days", 7.0)))
    scale = max(1e-9, float(getattr(config, "forgetting_scale_days", 21.0)))
    if days is None:
        return 1.0 + (1.0 - math.exp(-1.0))
    stale = max(0.0, float(days) - base)
    return 1.0 + (1.0 - math.exp(-stale / scale))


def _allocate_minutes(chosen: list[dict], budget: int, config: KnowledgeConfig) -> list[int]:
    """按需求比例分预算：先按比例给，再夹紧取整，最后把剩余零头补给缺口最大者。"""
    low = int(config.min_block_minutes)
    high = int(config.max_block_minutes)
    total_needs = sum(item["needs"] for item in chosen)
    allocations = [0] * len(chosen)
    remaining = budget
    for index, item in enumerate(chosen):
        if remaining < low:
            break
        ideal = budget * item["needs"] / total_needs
        minutes = _block_minutes(ideal, config)
        if minutes > remaining:
            minutes = _floor_to_five(remaining)
        if minutes < low:
            if remaining >= low:
                minutes = low
            else:
                break
        if minutes <= 0 or minutes > remaining:
            break
        allocations[index] = minutes
        remaining -= minutes

    # 比例分配可能因为取整/上限留下零头，按缺口补到没到上限的知识点上。
    guard = 0
    while remaining >= _ROUND_MINUTES and guard < 10000:
        room = [index for index in range(len(chosen))
                if 0 < allocations[index] and allocations[index] + _ROUND_MINUTES <= high]
        if not room:
            break
        ideals = {index: budget * chosen[index]["needs"] / total_needs for index in room}
        best = max(room, key=lambda index: (ideals[index] - allocations[index],
                                            chosen[index]["needs"], -index))
        allocations[best] += _ROUND_MINUTES
        remaining -= _ROUND_MINUTES
        guard += 1
    return allocations


def _reason(candidate: dict, minutes: int, config: KnowledgeConfig) -> str:
    """Explain the basis for this allocation."""
    days = candidate["days"]
    if days is None:
        days_text = "unknown (treated as the longest gap)"
    else:
        days_text = f"{days:.1f} days"
    return (
        f"Mastery {candidate['mastery']:.2f}, exam weight {candidate['exam_weight']:.2f}. "
        f"Time since last practice {days_text}, forgetting factor {candidate['forgetting']:.2f} "
        f"(rises after {config.forgetting_base_days:g} days on a {config.forgetting_scale_days:g}-day scale). "
        f"Review need = (1 − {candidate['mastery']:.2f}) × {candidate['exam_weight']:.2f} "
        f"× {candidate['forgetting']:.2f} = {candidate['needs']:.3f}. "
        f"Allocated {minutes} min proportionally."
    )
