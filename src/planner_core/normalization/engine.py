"""归一化 + 去重 / 实体对齐 + 字段采信。

输入是 ``Observation``（每条来源记录），输出是 ``CanonicalTask``（合并后的一条任务）。
做法分三步：

1. **实体对齐**：同一门课 + 同一类型 + 同一题号视为强同一实体；没有题号时用
   「标题相似度 + 截止日期接近」做弱匹配。跨课程从不合并（邮件里课程缺失时会要求人工确认）。
2. **字段采信**：每个字段按「来源可信度 → 时间精度 → 新旧」排序，官方教务系统优先；
   两条同样可信的来源给出不同截止时间时，保留更可信的一条并标记 ``E_N_DUE_CONFLICT``，
   交给冲突引擎和人工确认，而不是悄悄挑一个。
3. **可解释**：``field_choice`` 记录每个字段选了哪条证据、为什么；``observation_ids``
   保留合并前的全部记录，评测可以按「观测对」算去重的准确率/召回率。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime

from ..core.config import NormalizationConfig
from ..core.model import CanonicalTask, Evidence, Observation
from ..core.text import (
    canonical_kind, extract_number, normalize_text, similarity, title_key, title_tokens, type_family,
)
from ..core.timeutil import digest, local_naive
from . import source as source_rules

NORMALIZATION_CODES = {
    "E_N_DUE_CONFLICT": "Sources disagree on the deadline.",
    "E_N_COURSE_CONFLICT": "Sources disagree on the course.",
    "E_N_TYPE_CONFLICT": "Sources disagree on the task type.",
    "E_N_NUMBER_CONFLICT": "Sources disagree on the exercise number.",
    "E_N_MISSING_COURSE": "Course unknown.",
    "E_N_MISSING_DUE": "No deadline.",
    "E_N_DATE_AMBIGUOUS": "The date is ambiguous or has an inferred year.",
    "E_N_DATE_PRECISION": "The deadline has a date only.",
    "E_N_LOW_CONFIDENCE": "Confidence is below the review threshold.",
    "E_N_SOURCE_MISMATCH": "The source gives different titles or IDs.",
    "E_N_TASK_TYPE_UNKNOWN": "Task type unknown.",
}

_REVIEW_ISSUES = {
    "E_N_DUE_CONFLICT", "E_N_COURSE_CONFLICT", "E_N_TYPE_CONFLICT", "E_N_NUMBER_CONFLICT",
    "E_N_MISSING_COURSE", "E_N_DATE_AMBIGUOUS", "E_N_TASK_TYPE_UNKNOWN",
}


@dataclass
class _Feature:
    index: int
    observation: Observation
    course: str
    semester: str
    kind: str
    number: int | None
    due: datetime | None
    due_date: str | None
    tokens: tuple[str, ...]

    @property
    def strong_key(self):
        if not self.course or self.number is None or self.kind == "unknown":
            return None
        return (self.semester, self.course, self.kind, self.number)


def _coerce(item) -> Observation:
    if isinstance(item, Observation):
        return item
    if isinstance(item, dict):
        return Observation.from_dict(item)
    raise ValueError("观测必须是 Observation 或对象。")


def _due_moment(observation: Observation) -> datetime | None:
    value = observation.due_at or observation.due_date
    if not value:
        return None
    try:
        return local_naive(value)
    except (TypeError, ValueError):
        return None


def _features(index: int, observation: Observation) -> _Feature:
    kind = canonical_kind(observation.task_type, observation.title)
    number = observation.task_number
    if type(number) is not int:
        number = extract_number(observation.title)
    due = _due_moment(observation)
    return _Feature(
        index=index, observation=observation,
        course=normalize_text(observation.course_key or observation.course or ""),
        semester=normalize_text(observation.semester or ""),
        kind=kind, number=number, due=due,
        due_date=due.date().isoformat() if due else None,
        tokens=title_tokens(observation.title),
    )


def _same_entity(left: _Feature, right: _Feature, config: NormalizationConfig) -> bool:
    """两条观测是否指向同一份任务。"""
    if left.semester and right.semester and left.semester != right.semester:
        return False
    if left.course and right.course and left.course != right.course:
        return False
    same_course = left.course == right.course
    if not same_course:
        return False  # 课程缺失/不同一律不自动合并，宁可多一条待确认
    if left.number is not None and right.number is not None and left.number != right.number:
        return False
    if left.strong_key is not None and left.strong_key == right.strong_key:
        return True
    score = similarity(left.observation.title, right.observation.title)
    same_number = left.number is not None and left.number == right.number
    compatible = _due_compatible(left.due, right.due, config.date_tolerance_days)
    if same_number and left.kind != "unknown" and left.kind == right.kind and score >= 0.45:
        return True
    if same_number and type_family(left.kind) == type_family(right.kind) and score >= 0.45:
        return True
    if left.kind == right.kind and left.kind != "unknown" and compatible and score >= 0.5:
        return True
    if score >= config.title_similarity and compatible:
        return True
    if score >= 0.92 and compatible:
        return True
    return False


def _due_compatible(left: datetime | None, right: datetime | None, tolerance_days: int) -> bool:
    if left is None or right is None:
        return True
    return abs((left.date() - right.date()).days) <= tolerance_days


def _cluster(features: list[_Feature], config: NormalizationConfig) -> list[list[int]]:
    parent = list(range(len(features)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    sizes = [1] * len(features)

    def union(a: int, b: int) -> None:
        root_a, root_b = find(a), find(b)
        if root_a == root_b:
            return
        if sizes[root_a] + sizes[root_b] > config.max_cluster_size:
            return
        if root_a > root_b:
            root_a, root_b = root_b, root_a
        parent[root_b] = root_a
        sizes[root_a] += sizes[root_b]

    # 1) 强身份 / 同一平台编号 / 同一 URL 直接合并
    buckets: dict[tuple, list[int]] = {}
    for feature in features:
        if feature.strong_key:
            buckets.setdefault(("strong",) + feature.strong_key, []).append(feature.index)
        platform = source_rules.platform(feature.observation.source)
        if feature.observation.source_id:
            buckets.setdefault(("source", platform, feature.observation.source_id), []).append(feature.index)
        if feature.observation.url:
            buckets.setdefault(("url", feature.observation.url), []).append(feature.index)
    for group in buckets.values():
        for other in group[1:]:
            union(group[0], other)

    # 2) 同课程内的弱匹配；先用词倒排缩小候选，课程记录较少时直接两两比较
    by_course: dict[str, list[int]] = {}
    for feature in features:
        by_course.setdefault(feature.course, []).append(feature.index)
    for indexes in by_course.values():
        if len(indexes) < 2:
            continue
        pairs: set[tuple[int, int]] = set()
        if len(indexes) <= 80:
            for position, left in enumerate(indexes):
                for right in indexes[position + 1:]:
                    pairs.add((left, right))
        else:
            inverted: dict[str, list[int]] = {}
            for index in indexes:
                for token in set(features[index].tokens):
                    inverted.setdefault(token, []).append(index)
            for group in inverted.values():
                for position, left in enumerate(group):
                    for right in group[position + 1:]:
                        pairs.add((left, right) if left < right else (right, left))
        for left, right in sorted(pairs):
            if find(left) == find(right):
                continue
            if _same_entity(features[left], features[right], config):
                union(left, right)

    groups: dict[int, list[int]] = {}
    for index in range(len(features)):
        groups.setdefault(find(index), []).append(index)
    return sorted(groups.values(), key=lambda group: min(group))


def _issue(code: str, field: str | None, detail: str, *, review: bool | None = None,
           values=None, sources=None) -> dict:
    return {"code": code, "field": field, "detail": detail,
            "review": _REVIEW_ISSUES.get(code, False) if review is None else review,
            "values": values or [], "sources": sources or []}


def _observation_issues(observation: Observation) -> list[dict]:
    issues = []
    labels = {"ambiguous_date": "the date is ambiguous", "year_inferred": "the year was inferred",
              "unrecognized_date": "the date was not recognized", "invalid_date": "the date is invalid",
              "ambiguous_local_time": "the local time is ambiguous", "nonexistent_local_time": "the local time does not exist"}
    for field, reason in (observation.issues or {}).items():
        if field == "due":
            issues.append(_issue("E_N_DATE_AMBIGUOUS", "due",
                                 f"Deadline from {observation.source} · {labels.get(reason, reason)}.",
                                 review=True, sources=[observation.source]))
        elif field == "course":
            issues.append(_issue("E_N_COURSE_CONFLICT", "course",
                                 f"Could not match {observation.source} to one course ({reason}).",
                                 review=True, sources=[observation.source]))
        elif field == "task_type":
            issues.append(_issue("E_N_TASK_TYPE_UNKNOWN", "task_type",
                                 f"Could not infer a task type from {observation.source}.",
                                 review=True, sources=[observation.source]))
    return issues


def _due_view(observation: Observation) -> str | None:
    return observation.due_at or observation.due_date


def _merge(cluster: list[_Feature], config: NormalizationConfig, now: datetime | None) -> CanonicalTask:
    observations = [feature.observation for feature in cluster]
    ordered = sorted(cluster, key=lambda feature: (
        source_rules.choice_score(feature.observation, config, now),
        len(feature.observation.title),
    ), reverse=True)
    issues: list[dict] = []
    field_choice: dict[str, dict] = {}

    # 标题：最可信来源的写法；同样可信时 ordered 已按标题长度从长到短排序
    best_title = ordered[0].observation.title.strip() or "Untitled task"

    # 课程 / 类型 / 题号：以最可信来源为准，冲突时进入人工确认
    course_candidates = [feature for feature in ordered if feature.course]
    course_key = next((feature.observation.course_key for feature in ordered
                       if feature.observation.course_key), None)
    course_name = next((feature.observation.course for feature in ordered
                        if feature.observation.course), None)
    semester = next((feature.observation.semester for feature in ordered
                     if feature.observation.semester), None)
    if course_candidates:
        chosen = course_candidates[0]
        conflicts = [feature for feature in course_candidates[1:]
                     if feature.course != chosen.course
                     and source_rules.effective_trust(feature.observation, config)
                     >= source_rules.effective_trust(chosen.observation, config) - 0.08]
        field_choice["course"] = {
            "source": chosen.observation.source, "value": chosen.course,
            "reason": "来源可信度最高" + ("；官方来源" if source_rules.is_official(chosen.observation) else ""),
            "alternatives": [
                {"value": feature.course, "source": feature.observation.source,
                 "trust": source_rules.effective_trust(feature.observation, config)}
                for feature in course_candidates if feature is not chosen
            ],
        }
        if conflicts:
            issues.append(_issue(
                "E_N_COURSE_CONFLICT", "course",
                "This task was matched to different courses · " + ", ".join(sorted({feature.course for feature in conflicts})),
                review=True, sources=[feature.observation.source for feature in conflicts],
                values=[chosen.course] + sorted({feature.course for feature in conflicts})))
        if course_key is None and course_name is None:
            pass
    else:
        course_key = course_name = None

    kind_feature = next((feature for feature in ordered if feature.kind != "unknown"), ordered[0])
    kind = kind_feature.kind
    field_choice["task_type"] = {"source": kind_feature.observation.source, "value": kind,
                                 "reason": "来源可信度最高"}
    type_conflicts = [feature for feature in ordered
                      if feature.kind not in ("unknown", kind)
                      and type_family(feature.kind) != type_family(kind)
                      and source_rules.effective_trust(feature.observation, config)
                      >= source_rules.effective_trust(kind_feature.observation, config) - 0.08]
    if type_conflicts:
        issues.append(_issue(
            "E_N_TYPE_CONFLICT", "task_type",
            "This task was assigned different types · " + ", ".join(sorted({feature.kind for feature in type_conflicts})),
            review=True, sources=[feature.observation.source for feature in type_conflicts],
            values=[kind] + sorted({feature.kind for feature in type_conflicts})))

    number_candidates = [feature for feature in ordered if feature.number is not None]
    task_number = number_candidates[0].number if number_candidates else None
    if number_candidates:
        chosen_number = number_candidates[0]
        field_choice["task_number"] = {"source": chosen_number.observation.source,
                                       "value": chosen_number.number,
                                       "reason": "来源可信度最高"}
        other_numbers = sorted({feature.number for feature in number_candidates
                                if feature.number != chosen_number.number})
        if other_numbers:
            issues.append(_issue("E_N_NUMBER_CONFLICT", "task_number",
                                 f"Different exercise numbers · {chosen_number.number} / " + ", ".join(map(str, other_numbers)),
                                 review=True, values=[chosen_number.number] + other_numbers,
                                 sources=[feature.observation.source for feature in number_candidates]))

    # 截止时间：可信度 → 时间精度 → 新旧
    due_candidates = [feature for feature in ordered if feature.observation.due_at or feature.observation.due_date]
    due_reviews = [item.raw.get("source_date_review") for item in observations]
    review = next((item for item in due_reviews if item), None)
    confirmation = (review["confirmation"] if review and all(item == review for item in due_reviews)
                    else None)
    confirmed_due = None
    if confirmation:
        confirmed_due = next((feature for feature in due_candidates
                              if feature.observation.due_at == confirmation["at"]
                              and feature.observation.due_date == confirmation["date"]), None)
    unresolved_due_review = review is not None and confirmed_due is None
    due_at = due_date = due_precision = None
    if due_candidates:
        chosen = confirmed_due or due_candidates[0]
        due_at = chosen.observation.due_at
        due_date = chosen.observation.due_date
        due_precision = chosen.observation.due_precision or ("datetime" if due_at else "date")
        if due_at and not due_date:
            try:
                due_date = local_naive(due_at).date().isoformat()
            except ValueError:
                due_date = None
        if due_date and not due_precision:
            due_precision = "date"
        field_choice["due"] = {
            "source": chosen.observation.source, "value": due_at or due_date,
            "precision": due_precision,
            "reason": "用户确认采用" if confirmed_due else
            "来源可信度最高" + ("；时间精确到分钟" if due_at else "；只有日期"),
            "alternatives": [
                {"value": _due_view(feature.observation), "source": feature.observation.source,
                 "precision": feature.observation.due_precision,
                 "trust": source_rules.effective_trust(feature.observation, config)}
                for feature in due_candidates if feature is not chosen
            ],
        }
        for feature in due_candidates:
            if feature is chosen:
                continue
            if not _same_due(chosen.observation, feature.observation):
                trust = source_rules.effective_trust(feature.observation, config)
                needs_review = not confirmed_due and (
                    unresolved_due_review or trust >= source_rules.effective_trust(chosen.observation, config) - 0.08)
                issues.append(_issue(
                    "E_N_DUE_CONFLICT", "due",
                    f"Conflicting deadlines · {chosen.observation.source} gives {_due_view(chosen.observation)}, "
                    f"{feature.observation.source} gives {_due_view(feature.observation)}.",
                    review=needs_review,
                    values=[_due_view(chosen.observation), _due_view(feature.observation)],
                    sources=[chosen.observation.source, feature.observation.source]))
    else:
        issues.append(_issue("E_N_MISSING_DUE", "due", "None of the sources gives a deadline.",
                             review=kind in ("assignment", "exercise", "quiz", "exam", "project")))

    if unresolved_due_review and not any(issue["code"] == "E_N_DUE_CONFLICT" for issue in issues):
        issues.append(_issue("E_N_DUE_CONFLICT", "due", "Choose the deadline in Date Review.", review=True))

    if not course_key and not course_name:
        issues.append(_issue("E_N_MISSING_COURSE", "course", "The course could not be determined from the sources.", review=True))

    # 完成 / 取消：任一可信来源说取消就取消；说完成则完成
    cancelled = _truth_from_sources(observations, "cancelled", config)
    completed = _truth_from_sources(observations, "completed", config)
    if cancelled:
        completed = False

    for feature in ordered:
        if feature.observation.due_precision == "date" and (feature.observation.due_date or feature.observation.due_at):
            issues.append(_issue("E_N_DATE_PRECISION", "due",
                                 f"{feature.observation.source} gives a date without a time.",
                                 review=False, sources=[feature.observation.source]))
            break

    for feature in ordered:
        issues.extend(_observation_issues(feature.observation))

    # 同一来源的标题/编号前后矛盾（例如 Moodle 页面改过标题）
    by_platform = {}
    for feature in ordered:
        by_platform.setdefault(source_rules.platform(feature.observation.source), []).append(feature)
    for platform, group in by_platform.items():
        names = {normalize_text(feature.observation.title) for feature in group}
        if len(names) > 1 and len(group) > 1 and platform in ("moodle", "artemis"):
            issues.append(_issue("E_N_SOURCE_MISMATCH", "title",
                                 f"The same task has multiple titles on {platform}. The page may have changed.",
                                 review=False, sources=[f"{platform}:*"]))

    # 置信度：取最可信证据，按独立来源数小幅加成
    trust = max(source_rules.effective_trust(feature.observation, config) * feature.observation.confidence
                for feature in ordered)
    platforms = {source_rules.platform(feature.observation.source) for feature in ordered}
    confidence = min(0.99, trust + 0.05 * max(0, len(platforms) - 1))
    review_issues = [issue for issue in issues if issue["review"]]
    if review_issues:
        confidence = min(confidence, 0.5)
    confidence = round(confidence, 4)
    requires_review = bool(review_issues) or confidence < config.confidence_floor
    if requires_review and not review_issues:
        issues.append(_issue("E_N_LOW_CONFIDENCE", None,
                             f"The merged confidence of {confidence:.2f} is below {config.confidence_floor:.2f}.",
                             review=True, sources=sorted(platforms)))

    title = best_title
    identity = ([semester or "", course_key or course_name or "", kind, task_number]
                if task_number is not None and kind != "unknown"
                else [semester or "", course_key or course_name or "", title_key(title), due_date or ""])
    task_id = "t-" + digest(identity)
    return CanonicalTask(
        task_id=task_id, title=title, course_key=course_key, course=course_name, semester=semester,
        task_type=kind, task_number=task_number, due_at=due_at, due_date=due_date,
        due_precision=due_precision, location=next((feature.observation.location for feature in ordered
                                                     if feature.observation.location), None),
        completed=completed, cancelled=cancelled, confidence=confidence,
        requires_review=requires_review, issues=issues,
        evidence=[feature.observation.evidence() for feature in ordered],
        observation_ids=sorted(feature.observation.stable_id() for feature in ordered),
        field_choice=field_choice,
    )


def _same_due(left: Observation, right: Observation) -> bool:
    """比较截止时间；只有日期时按日期比，不再发明午夜。"""
    left_date, right_date = _date_of(left), _date_of(right)
    if left_date is None or right_date is None:
        return left_date == right_date
    if left_date != right_date:
        return False
    if left.due_at and right.due_at:
        try:
            left_moment, right_moment = local_naive(left.due_at), local_naive(right.due_at)
        except ValueError:
            return False
        return left_moment == right_moment
    return True


def _date_of(observation: Observation) -> date | None:
    value = observation.due_date or observation.due_at
    if not value:
        return None
    try:
        return local_naive(value).date()
    except ValueError:
        return None


def _truth_from_sources(observations: list[Observation], field: str, config: NormalizationConfig):
    values = [(observation, getattr(observation, field)) for observation in observations
              if getattr(observation, field) is not None]
    if not values:
        return None
    if any(value is True and source_rules.effective_trust(observation, config) >= 0.6
           for observation, value in values):
        return True
    if all(value is False for _, value in values):
        return False
    return None


def align(observations, config: NormalizationConfig | None = None, *,
          now: datetime | None = None) -> list[CanonicalTask]:
    """把一批来源观测合并成去重后的任务列表。"""
    config = config or NormalizationConfig()
    if not isinstance(observations, (list, tuple)):
        raise ValueError("observations 必须是数组。")
    items = [_coerce(item) for item in observations]
    if not items:
        return []
    features = [_features(index, observation) for index, observation in enumerate(items)]
    clusters = _cluster(features, config)
    tasks = []
    used = Counter()
    for cluster in clusters:
        task = _merge([features[index] for index in cluster], config, now)
        used[task.task_id] += 1
        if used[task.task_id] > 1:
            task.task_id = f"{task.task_id}-{used[task.task_id]}"
        tasks.append(task)
    tasks.sort(key=lambda task: (task.due_date or "9999-12-31", task.course_key or "",
                                 task.task_type, task.title))
    return tasks


def summarize(observations, tasks: list[CanonicalTask]) -> dict:
    """给网页/评测用的对齐摘要。"""
    codes = Counter(issue["code"] for task in tasks for issue in task.issues)
    return {
        "observations": len(observations), "tasks": len(tasks),
        "merged": max(0, len(observations) - len(tasks)),
        "requires_review": sum(task.requires_review for task in tasks),
        "conflicts": sum(sum(1 for issue in task.issues if issue["review"]) for task in tasks),
        "error_counts": dict(sorted(codes.items())),
        "error_labels": {code: NORMALIZATION_CODES.get(code, code) for code in codes},
    }
