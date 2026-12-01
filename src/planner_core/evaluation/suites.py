"""四套基准的执行器：归一化、冲突、知识追踪、排程。

每个执行器接收「基准用例列表」（已经从 JSON 读好、反序列化成 Python 对象），
调用真实模块（``normalization.align``、``conflicts.detect``、``BKTModel``/``RaschModel``、
``scheduling.solve(engine="heuristic")``）跑一遍，再和用例里的 ``gold`` 比较。

统一口径：

* **确定性**：所有用例都显式给出 ``now`` / ``week_start``（缺省用模块常量
  ``_DEFAULT_NOW = "2026-12-01T13:00"``），不读系统时钟、不使用随机数、不依赖 ortools；
  同一份数据每次跑出的报告完全一致。
* **数据错误与预测错误分开**：用例结构不对（缺字段、未知字段、gold 引用不存在的 id）
  抛 ``ValueError``，评测直接停下；产品行为与 gold 不一致只记一条 ``errors``，
  该用例 ``passed=False``，评测继续跑完并统计。
* **错误码**：本文件只产出 ``planner_core.evaluation.taxonomy.ERROR_TAXONOMY`` 里登记过的码。
  归一化用 ``E_N_*``，冲突用 ``E_C_*``，知识用 ``E_K_*``，排程用 ``E_S_*``。
* **不写盘**：只返回字典；报告由调用方决定写到哪。

每个执行器返回的结构相同::

    {"suite": "normalization", "case_count": 3, "passed": 3, "failed": 0,
     "metrics": {...}, "error_counts": {...},
     "errors": [{"case_id": "n1", "code": "E_N_...", "detail": "..."}],
     "cases": [{"case_id": "n1", "passed": true, "metrics": {...}, "errors": [...]}]}
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, time, timedelta

from ..conflicts import conflict_key, detect
from ..core.config import ConflictConfig, KnowledgeConfig, SchedulingConfig
from ..core.model import (
    CanonicalTask, Commitment, DroppedTask, Observation, PlanResult, ScheduledChunk,
)
from ..core.timeutil import clock_minutes, local_naive, parse_date, week_start_of
from ..knowledge import BKTModel, RaschModel
from ..normalization import align
from ..scheduling import solve as solve_week
from . import metrics

__all__ = [
    "check_cases",
    "check_keys",
    "check_object",
    "run_conflicts",
    "run_knowledge",
    "run_normalization",
    "run_scheduling",
]

#: 评测基准时刻（柏林本地时间，周二 13:00）。用例不写 ``now`` 时用它，
#: 保证「已过期 / 时间可疑」这类规则不随运行日期漂移。
_DEFAULT_NOW = "2026-12-01T13:00:00"

#: 数学上「相等」的容差，只用于吸收浮点误差，不是业务容差。
_EPSILON = 1e-9


# ------------------------------------------------------------------ 输入校验

def check_object(value, where: str) -> dict:
    """要求 ``value`` 是对象（dict），否则抛 ``ValueError``。"""
    if not isinstance(value, dict):
        raise ValueError(f"{where} 必须是对象。")
    return value


def check_keys(data: dict, allowed, where: str) -> None:
    """拒绝不认识的字段：基准数据写错参数时不能静默忽略。"""
    unknown = sorted(set(data) - set(allowed))
    if unknown:
        raise ValueError(f"{where} 有不认识的字段：{', '.join(unknown)}。")


def check_cases(cases, suite: str) -> list:
    """要求 ``cases`` 是列表（空列表合法：空用例的比率返回 ``None``）。"""
    if isinstance(cases, (str, bytes)) or not isinstance(cases, (list, tuple)):
        raise ValueError(f"{suite} 的 cases 必须是列表。")
    return list(cases)


def _text(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} 必须是非空字符串。")
    return value.strip()


def _case_id(case: dict, index: int, suite: str) -> str:
    return _text(case.get("case_id"), f"第 {index} 个 {suite} 用例的 case_id")


def _collect_case_ids(cases: list) -> list[str]:
    """先校验 case_id 非空且不重复，再逐个执行；重复 id 会让报告无法定位。"""
    seen: set[str] = set()
    for index, case in enumerate(cases):
        identifier = case.get("case_id") if isinstance(case, dict) else None
        identifier = _text(identifier, f"第 {index} 个用例的 case_id")
        if identifier in seen:
            raise ValueError(f"case_id 重复：{identifier}。")
        seen.add(identifier)
    return [case["case_id"] for case in cases]


def _number(value, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where} 必须是数字。")
    return float(value)


def _number_range(value, where: str, low: float, high: float) -> float:
    number = _number(value, where)
    if not low <= number <= high:
        raise ValueError(f"{where} 必须在 {low:g}–{high:g} 之间，收到 {number!r}。")
    return number


def _now_of(case: dict, where: str) -> datetime:
    """用例的 ``now``；缺省用固定基准时刻，保证规则判定不随运行日期变化。"""
    raw = case.get("now")
    return local_naive(_DEFAULT_NOW if raw is None else _text(raw, where))


def _week_start_of_case(case: dict, now: datetime, where: str) -> str:
    raw = case.get("week_start")
    if raw is None:
        return week_start_of(now.date()).isoformat()
    return parse_date(_text(raw, where)).isoformat()


def _observations(raw, where: str) -> list[Observation]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ValueError(f"{where} 必须是观测对象的列表。")
    allowed = set(Observation.__dataclass_fields__)
    items: list[Observation] = []
    for index, item in enumerate(raw):
        item = check_object(item, f"{where}[{index}]")
        check_keys(item, allowed, f"{where}[{index}]")
        try:
            items.append(Observation.from_dict(item))
        except ValueError as exc:
            raise ValueError(f"{where}[{index}] 不合法：{exc}") from None
    return items


def _canonical_tasks(raw, where: str) -> list[CanonicalTask]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ValueError(f"{where} 必须是任务对象的列表。")
    allowed = set(CanonicalTask.__dataclass_fields__)
    items: list[CanonicalTask] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        item = check_object(item, f"{where}[{index}]")
        check_keys(item, allowed, f"{where}[{index}]")
        try:
            task = CanonicalTask.from_dict(item)
        except ValueError as exc:
            raise ValueError(f"{where}[{index}] 不合法：{exc}") from None
        if task.task_id in seen:
            raise ValueError(f"{where} 里 task_id 重复：{task.task_id}。")
        seen.add(task.task_id)
        items.append(task)
    return items


def _commitments(raw, where: str) -> list[Commitment]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ValueError(f"{where} 必须是固定安排对象的列表。")
    allowed = set(Commitment.__dataclass_fields__)
    items: list[Commitment] = []
    for index, item in enumerate(raw):
        item = check_object(item, f"{where}[{index}]")
        check_keys(item, allowed, f"{where}[{index}]")
        try:
            items.append(Commitment(**item))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{where}[{index}] 不合法：{exc}") from None
    return items


def _plan_from_dict(raw, where: str) -> PlanResult:
    """把 ``PlanResult.to_dict()`` 的输出还原成 ``PlanResult``。

    只读需要的字段（``week_start`` / ``items`` / ``dropped`` / ``diagnostics``），
    其余展示用字段忽略；``items`` 里的 ``day`` + ``start`` + ``minutes`` 换算回
    「周内绝对分钟数」，并核对 ``end`` 没有自相矛盾。
    """
    plan = check_object(raw, where)
    week_start = parse_date(plan.get("week_start")).isoformat()
    items_raw = plan.get("items", [])
    if not isinstance(items_raw, list):
        raise ValueError(f"{where}.items 必须是列表。")
    chunks: list[ScheduledChunk] = []
    for index, item in enumerate(items_raw):
        item = check_object(item, f"{where}.items[{index}]")
        task_id = _text(item.get("task_id"), f"{where}.items[{index}].task_id")
        try:
            begin = clock_minutes(item.get("start"))
        except ValueError:
            raise ValueError(f"{where}.items[{index}].start 必须是 HH:MM。") from None
        minutes = item.get("minutes")
        if type(minutes) is not int or minutes <= 0:
            raise ValueError(f"{where}.items[{index}].minutes 必须是正整数。")
        day = item.get("day")
        if type(day) is not int or not 0 <= day < 7:
            raise ValueError(f"{where}.items[{index}].day 必须是 0–6 的整数。")
        if item.get("date") is not None:
            date_day = parse_date(item["date"]).weekday()
            if date_day != day:
                raise ValueError(f"{where}.items[{index}] 的 date 与 day（{day}）不一致。")
        start = day * 1440 + begin
        end_text = item.get("end")
        expected_end = (begin + minutes) % 1440
        try:
            end_clock = clock_minutes(end_text)
        except ValueError:
            end_clock = None
        if end_text is not None and end_clock != expected_end:
            raise ValueError(f"{where}.items[{index}] 的 end 与 start+minutes 不一致。")
        chunk_index = item.get("chunk_index", 0)
        if type(chunk_index) is not int or chunk_index < 0:
            raise ValueError(f"{where}.items[{index}].chunk_index 必须是非负整数。")
        chunks.append(ScheduledChunk(
            task_id=task_id, title=str(item.get("title") or task_id), start=start,
            end=start + minutes, course_key=item.get("course_key"),
            priority=int(item.get("priority", 3)), kind=str(item.get("kind") or "task"),
            chunk_index=chunk_index, chunk_count=int(item.get("chunk_count", 1)),
            deadline=item.get("deadline"),
        ))
    dropped_raw = plan.get("dropped", [])
    if not isinstance(dropped_raw, list):
        raise ValueError(f"{where}.dropped 必须是列表。")
    dropped: list[DroppedTask] = []
    for index, item in enumerate(dropped_raw):
        item = check_object(item, f"{where}.dropped[{index}]")
        dropped.append(DroppedTask(
            task_id=_text(item.get("task_id"), f"{where}.dropped[{index}].task_id"),
            title=str(item.get("title") or ""), course_key=item.get("course_key"),
            priority=int(item.get("priority", 3)),
            duration_min=int(item.get("duration_min", 0)),
            deadline=item.get("deadline"),
            reason_code=str(item.get("reason_code") or "UNKNOWN"),
            detail=str(item.get("detail") or ""),
        ))
    return PlanResult(
        solver=str(plan.get("solver") or "heuristic"),
        status=str(plan.get("status") or "HEURISTIC"),
        objective=int(plan.get("objective") or 0),
        week_start=week_start,
        generated_at=str(plan.get("generated_at") or _DEFAULT_NOW),
        items=chunks, dropped=dropped,
        diagnostics=dict(plan.get("diagnostics") or {}),
        solve_ms=float(plan.get("solve_ms") or 0.0),
    )


def _suite_payload(suite: str, rows: list[dict], aggregates: dict,
                   errors: list[dict]) -> dict:
    """把逐用例结果和汇总指标拼成统一结构。"""
    counts = Counter(error["code"] for error in errors)
    passed = sum(1 for row in rows if row["passed"])
    return {
        "suite": suite,
        "case_count": len(rows),
        "passed": passed,
        "failed": len(rows) - passed,
        "metrics": aggregates,
        "error_counts": dict(sorted(counts.items())),
        "errors": errors,
        "cases": rows,
    }


def _checked_case(case, index: int, suite: str, allowed) -> dict:
    case = check_object(case, f"第 {index} 个 {suite} 用例")
    check_keys(case, allowed, f"第 {index} 个 {suite} 用例")
    return case


# ------------------------------------------------------------------ 归一化

_NORMALIZATION_CASE_KEYS = ("case_id", "observations", "gold")
_NORMALIZATION_GOLD_KEYS = ("clusters", "tasks", "review_ids")
_NORMALIZATION_GOLD_TASK_KEYS = ("id", "course_key", "task_type", "due_date")
_NORMALIZATION_FIELDS = ("course_key", "task_type", "due_date")


def _point_clusters(raw, where: str) -> list[list[int]]:
    """校验「观测下标列表的列表」（每个观测恰好属于一个簇）。"""
    if isinstance(raw, (str, bytes)) or not isinstance(raw, (list, tuple)):
        raise ValueError(f"{where} 必须是观测下标列表的列表。")
    clusters: list[list[int]] = []
    for index, cluster in enumerate(raw):
        if isinstance(cluster, (str, bytes)) or not isinstance(cluster, (list, tuple)):
            raise ValueError(f"{where} 第 {index} 个簇必须是下标列表。")
        points: list[int] = []
        for point in cluster:
            if type(point) is not int or point < 0:
                raise ValueError(f"{where} 第 {index} 个簇里的下标必须是非负整数。")
            points.append(point)
        if len(set(points)) != len(points):
            raise ValueError(f"{where} 第 {index} 个簇里有重复下标。")
        clusters.append(points)
    return clusters


def _normalization_gold(raw, observation_count: int, where: str):
    """校验并返回 ``(簇, gold 任务, gold 任务 id, 待确认 id)``。

    gold 的簇必须是全部观测的一个划分；``gold.tasks`` 与簇一一对应（下标相同），
    ``id`` 可选（缺省用簇下标字符串），``review_ids`` 引用这些 id。
    """
    gold = check_object(raw, f"{where}.gold")
    check_keys(gold, _NORMALIZATION_GOLD_KEYS, f"{where}.gold")
    clusters = _point_clusters(gold.get("clusters"), f"{where}.gold.clusters")
    covered = sorted(point for cluster in clusters for point in cluster)
    if covered != list(range(observation_count)):
        raise ValueError(f"{where}.gold.clusters 必须恰好覆盖 0–{observation_count - 1} "
                         "的每条观测一次。")
    tasks_raw = gold.get("tasks")
    if not isinstance(tasks_raw, list):
        raise ValueError(f"{where}.gold.tasks 必须是列表。")
    if len(tasks_raw) != len(clusters):
        raise ValueError(f"{where}.gold.tasks 的数量（{len(tasks_raw)}）必须与簇的数量"
                         f"（{len(clusters)}）相同：一个簇对应一条合并后的任务。")
    tasks: list[dict] = []
    ids: list[str] = []
    for index, item in enumerate(tasks_raw):
        item = check_object(item, f"{where}.gold.tasks[{index}]")
        check_keys(item, _NORMALIZATION_GOLD_TASK_KEYS, f"{where}.gold.tasks[{index}]")
        for field in _NORMALIZATION_FIELDS:
            if field not in item:
                raise ValueError(f"{where}.gold.tasks[{index}] 缺少 {field}。")
        _text(item["task_type"], f"{where}.gold.tasks[{index}].task_type")
        for field in ("course_key", "due_date"):
            value = item[field]
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{where}.gold.tasks[{index}].{field} 必须是字符串或 null。")
        identifier = item.get("id")
        identifier = str(index) if identifier is None else _text(
            identifier, f"{where}.gold.tasks[{index}].id")
        ids.append(identifier)
        tasks.append({field: item[field] for field in _NORMALIZATION_FIELDS})
    if len(set(ids)) != len(ids):
        raise ValueError(f"{where}.gold.tasks 的 id 有重复。")
    review_raw = gold.get("review_ids", [])
    if not isinstance(review_raw, list):
        raise ValueError(f"{where}.gold.review_ids 必须是字符串列表。")
    review_ids = [_text(value, f"{where}.gold.review_ids") for value in review_raw]
    unknown = [value for value in review_ids if value not in set(ids)]
    if unknown:
        raise ValueError(f"{where}.gold.review_ids 引用了不存在的任务 id："
                         f"{', '.join(unknown)}。")
    return clusters, tasks, ids, review_ids


def _predicted_clusters(tasks: list[CanonicalTask], stable: dict[str, int]) -> list[list[int]]:
    """把每个任务的 ``observation_ids``（stable_id）映射回输入下标。"""
    clusters: list[list[int]] = []
    for task in tasks:
        clusters.append(sorted({stable[oid] for oid in task.observation_ids if oid in stable}))
    return clusters


def _match_clusters(gold_clusters: list[list[int]],
                    predicted_clusters: list[list[int]]) -> dict[int, int]:
    """贪心匹配 gold 簇 → 预测簇（按共同观测数从大到小）。"""
    candidates = []
    for gold_index, gold_cluster in enumerate(gold_clusters):
        gold_set = set(gold_cluster)
        for predicted_index, predicted_cluster in enumerate(predicted_clusters):
            overlap = len(gold_set & set(predicted_cluster))
            if overlap > 0:
                candidates.append((overlap, gold_index, predicted_index))
    candidates.sort(key=lambda row: (-row[0], row[1], row[2]))
    used_gold: set[int] = set()
    used_predicted: set[int] = set()
    match: dict[int, int] = {}
    for _overlap, gold_index, predicted_index in candidates:
        if gold_index in used_gold or predicted_index in used_predicted:
            continue
        used_gold.add(gold_index)
        used_predicted.add(predicted_index)
        match[gold_index] = predicted_index
    return match


def _same_field(field: str, task: CanonicalTask, gold_task: dict) -> bool:
    if field == "course_key":
        return task.course_key == gold_task["course_key"]
    if field == "task_type":
        return task.task_type == gold_task["task_type"]
    return task.due_date == gold_task["due_date"]


def run_normalization(cases) -> dict:
    """跑归一化基准：聚类配对 P/R/F1、合并后任务数、字段采信、待确认路由。

    ``gold.tasks[].task_type`` 必须是归一化后的规范类型名（``assignment`` /
    ``exercise`` / ``quiz`` / ``lecture`` 等，而不是 ``Homework`` 这类来源写法），
    因为它要和 ``CanonicalTask.task_type`` 直接比较。
    """
    cases = check_cases(cases, "normalization")
    ids = _collect_case_ids(cases)
    rows: list[dict] = []
    errors: list[dict] = []
    cluster_tp = cluster_fp = cluster_fn = 0
    count_correct = 0
    field_correct = {field: 0 for field in _NORMALIZATION_FIELDS}
    field_total = 0
    review_tp = review_fp = review_fn = 0
    now = local_naive(_DEFAULT_NOW)

    for index, raw_case in enumerate(cases):
        case = _checked_case(raw_case, index, "normalization", _NORMALIZATION_CASE_KEYS)
        case_id = ids[index]
        observations = _observations(case.get("observations"), f"{case_id}.observations")
        if not observations:
            raise ValueError(f"{case_id} 至少需要一条观测。")
        gold_clusters, gold_tasks, gold_ids, gold_review = _normalization_gold(
            case.get("gold"), len(observations), case_id)

        stable: dict[str, int] = {}
        for position, observation in enumerate(observations):
            stable_id = observation.stable_id()
            if stable_id in stable:
                raise ValueError(f"{case_id} 有两条完全相同的观测（stable_id 相同），"
                                 "基准集里每条观测必须唯一。")
            stable[stable_id] = position

        tasks = align(observations, now=now)
        predicted_clusters = _predicted_clusters(tasks, stable)
        pair = metrics.pairwise_prf(gold_clusters, predicted_clusters)
        cluster_tp += pair["tp"]
        cluster_fp += pair["fp"]
        cluster_fn += pair["fn"]

        case_errors: list[dict] = []
        if pair["fp"]:
            case_errors.append({
                "code": "E_N_OVER_MERGE",
                "detail": f"{pair['fp']} 对观测被错误合并成同一条任务"
                          f"（precision={pair['precision']}，预测 {len(tasks)} 条任务）。"})
        if pair["fn"]:
            case_errors.append({
                "code": "E_N_UNDER_MERGE",
                "detail": f"{pair['fn']} 对同一任务的观测被拆开"
                          f"（recall={pair['recall']}，预测 {len(tasks)} 条任务）。"})
        count_ok = len(tasks) == len(gold_tasks)
        count_correct += 1 if count_ok else 0
        if not count_ok:
            case_errors.append({
                "code": "E_N_TASK_COUNT",
                "detail": f"合并后 {len(tasks)} 条任务，gold 是 {len(gold_tasks)} 条。"})

        match = _match_clusters(gold_clusters, predicted_clusters)
        reverse = {predicted: gold for gold, predicted in match.items()}
        case_field = {field: 0 for field in _NORMALIZATION_FIELDS}
        for field in _NORMALIZATION_FIELDS:
            for gold_index, gold_task in enumerate(gold_tasks):
                predicted_index = match.get(gold_index)
                if predicted_index is not None and _same_field(field, tasks[predicted_index],
                                                                gold_task):
                    case_field[field] += 1
            field_correct[field] += case_field[field]
        field_total += len(gold_tasks)
        wrong_fields = [field for field in _NORMALIZATION_FIELDS
                        if case_field[field] < len(gold_tasks)]
        if wrong_fields:
            case_errors.append({
                "code": "E_N_FIELD_MISMATCH",
                "detail": "字段与 gold 不一致：" + "、".join(
                    f"{field}（{case_field[field]}/{len(gold_tasks)}）"
                    for field in wrong_fields) + "。"})

        predicted_review: set[str] = set()
        unmatched_review = 0
        for predicted_index, task in enumerate(tasks):
            if not task.requires_review:
                continue
            gold_index = reverse.get(predicted_index)
            if gold_index is None:
                unmatched_review += 1
            else:
                predicted_review.add(gold_ids[gold_index])
        gold_review_set = set(gold_review)
        review_tp += len(predicted_review & gold_review_set)
        review_fp += len(predicted_review - gold_review_set) + unmatched_review
        review_fn += len(gold_review_set - predicted_review)
        if predicted_review != gold_review_set or unmatched_review:
            case_errors.append({
                "code": "E_N_REVIEW_ROUTING",
                "detail": f"待确认队列与 gold 不符：多 "
                          f"{len(predicted_review - gold_review_set) + unmatched_review} 条、"
                          f"漏 {len(gold_review_set - predicted_review)} 条"
                          f"（gold 需要 {len(gold_review_set)} 条）。"})

        rows.append({
            "case_id": case_id,
            "passed": not case_errors,
            "metrics": {
                "clusters": pair,
                "task_count": {"predicted": len(tasks), "gold": len(gold_tasks),
                               "exact": count_ok},
                "field_accuracy": {field: metrics.rate(case_field[field], len(gold_tasks))
                                   for field in _NORMALIZATION_FIELDS},
                "review": metrics.prf(
                    len(predicted_review & gold_review_set),
                    len(predicted_review - gold_review_set) + unmatched_review,
                    len(gold_review_set - predicted_review)),
            },
            "errors": case_errors,
        })
        errors.extend({"case_id": case_id, **error} for error in case_errors)

    passed = sum(1 for row in rows if row["passed"])
    aggregates = {
        "clusters": metrics.prf(cluster_tp, cluster_fp, cluster_fn),
        "task_count_accuracy": metrics.rate(count_correct, len(rows)),
        "field_accuracy": {field: metrics.rate(field_correct[field], field_total)
                           for field in _NORMALIZATION_FIELDS},
        "review": metrics.prf(review_tp, review_fp, review_fn),
        "exact_case_rate": metrics.rate(passed, len(rows)),
    }
    return _suite_payload("normalization", rows, aggregates, errors)


# ------------------------------------------------------------------ 冲突

_CONFLICT_CASE_KEYS = ("case_id", "tasks", "commitments", "config", "plan",
                       "now", "week_start", "gold")
_CONFLICT_GOLD_KEYS = ("rules", "affected", "dates", "review_ids")


def _conflict_key(row: dict, use_date: bool) -> tuple:
    """比较用的语义键：有日期时用模块自己的 ``conflict_key``，没有时只比规则+受影响任务。"""
    key = conflict_key(row)
    return key if use_date else (key[0], key[2])


def run_conflicts(cases) -> dict:
    """跑冲突基准：按 ``conflict_key``（rule, date, affected）比较，另算规则命中与待确认。"""
    cases = check_cases(cases, "conflicts")
    ids = _collect_case_ids(cases)
    rows: list[dict] = []
    errors: list[dict] = []
    conflict_tp = conflict_fp = conflict_fn = 0
    rule_hit = rule_total = 0
    review_tp = review_fp = review_fn = 0

    for index, raw_case in enumerate(cases):
        case = _checked_case(raw_case, index, "conflicts", _CONFLICT_CASE_KEYS)
        case_id = ids[index]
        tasks = _canonical_tasks(case.get("tasks"), f"{case_id}.tasks")
        commitments = _commitments(case.get("commitments"), f"{case_id}.commitments")
        config = ConflictConfig.from_dict(case.get("config"))
        plan = None if case.get("plan") is None else _plan_from_dict(case.get("plan"),
                                                                     f"{case_id}.plan")
        now = _now_of(case, f"{case_id}.now")
        week_start = _week_start_of_case(case, now, f"{case_id}.week_start")

        report = detect(tasks, plan=plan, commitments=commitments, config=config,
                        week_start=week_start, now=now)
        predicted = report["conflicts"]

        gold = check_object(case.get("gold"), f"{case_id}.gold")
        check_keys(gold, _CONFLICT_GOLD_KEYS, f"{case_id}.gold")
        rules_raw = gold.get("rules", [])
        affected_raw = gold.get("affected", [])
        dates_raw = gold.get("dates", [])
        for name, value in (("rules", rules_raw), ("affected", affected_raw),
                            ("dates", dates_raw)):
            if not isinstance(value, list):
                raise ValueError(f"{case_id}.gold.{name} 必须是列表。")
        if len(rules_raw) != len(affected_raw):
            raise ValueError(f"{case_id}.gold.rules 与 affected 必须一一对应。")
        if dates_raw and len(dates_raw) != len(rules_raw):
            raise ValueError(f"{case_id}.gold.dates 要么不给，要么与 rules 一一对应。")
        use_date = bool(dates_raw)

        gold_keys: set[tuple] = set()
        gold_rows: dict[tuple, tuple] = {}
        gold_rules: set[str] = set()
        for entry, rule in enumerate(rules_raw):
            rule = _text(rule, f"{case_id}.gold.rules[{entry}]")
            ids_raw = affected_raw[entry]
            if not isinstance(ids_raw, list):
                raise ValueError(f"{case_id}.gold.affected[{entry}] 必须是任务 id 列表。")
            affected = tuple(sorted(_text(value, f"{case_id}.gold.affected[{entry}]")
                                    for value in ids_raw))
            date = None
            if use_date:
                date = parse_date(_text(dates_raw[entry], f"{case_id}.gold.dates[{entry}]")).isoformat()
            key = (rule, date, affected) if use_date else (rule, affected)
            if key in gold_keys:
                raise ValueError(f"{case_id}.gold 里有重复的期望冲突：{rule} {affected}。")
            gold_keys.add(key)
            gold_rows[key] = (rule, date, affected)
            gold_rules.add(rule)

        predicted_keys: set[tuple] = set()
        predicted_rows: dict[tuple, dict] = {}
        for row in predicted:
            key = _conflict_key(row, use_date)
            if key not in predicted_keys:
                predicted_keys.add(key)
                predicted_rows[key] = row

        matched = gold_keys & predicted_keys
        missed = gold_keys - predicted_keys
        spurious = predicted_keys - gold_keys
        conflict_tp += len(matched)
        conflict_fp += len(spurious)
        conflict_fn += len(missed)

        predicted_review = {row["task_id"] for row in report["needs_review"]}
        review_raw = gold.get("review_ids", [])
        if not isinstance(review_raw, list):
            raise ValueError(f"{case_id}.gold.review_ids 必须是字符串列表。")
        gold_review = {_text(value, f"{case_id}.gold.review_ids") for value in review_raw}
        review_tp += len(predicted_review & gold_review)
        review_fp += len(predicted_review - gold_review)
        review_fn += len(gold_review - predicted_review)

        rule_total += len(gold_rules)
        rule_hit += sum(1 for rule in gold_rules if any(row["rule"] == rule
                                                       for row in predicted))

        case_errors: list[dict] = []
        for key in sorted(missed, key=repr):
            rule, date, affected = gold_rows[key]
            case_errors.append({
                "code": "E_C_MISSED_CONFLICT",
                "detail": f"漏检 {rule}（日期 {date or '未核对'}，受影响 "
                          f"{'、'.join(affected) or '无'}）。"})
        for key in sorted(spurious, key=repr):
            row = predicted_rows[key]
            case_errors.append({
                "code": "E_C_SPURIOUS_CONFLICT",
                "detail": f"多报 {row['rule']}（日期 {row.get('date') or '未核对'}，受影响 "
                          f"{'、'.join(row.get('affected') or []) or '无'}）。"})
        if gold_review - predicted_review:
            case_errors.append({
                "code": "E_C_REVIEW_MISS",
                "detail": "该进待确认队列的任务没进：" + "、".join(sorted(gold_review - predicted_review)) + "。"})
        if predicted_review - gold_review:
            case_errors.append({
                "code": "E_C_REVIEW_EXTRA",
                "detail": "多送进待确认队列的任务：" + "、".join(sorted(predicted_review - gold_review)) + "。"})

        rows.append({
            "case_id": case_id,
            "passed": not case_errors,
            "metrics": {
                "conflicts": metrics.prf(len(matched), len(spurious), len(missed)),
                "gold_rules": sorted(gold_rules),
                "predicted_rules": sorted({row["rule"] for row in predicted}),
                "needs_review": metrics.prf(len(predicted_review & gold_review),
                                            len(predicted_review - gold_review),
                                            len(gold_review - predicted_review)),
                "blocking": report["summary"]["blocking"],
                "warning": report["summary"]["warning"],
            },
            "errors": case_errors,
        })
        errors.extend({"case_id": case_id, **error} for error in case_errors)

    passed = sum(1 for row in rows if row["passed"])
    aggregates = {
        "conflicts": metrics.prf(conflict_tp, conflict_fp, conflict_fn),
        "rule_hits": {"hit": rule_hit, "total": rule_total,
                      "rate": metrics.rate(rule_hit, rule_total)},
        "needs_review": metrics.prf(review_tp, review_fp, review_fn),
        "exact_case_rate": metrics.rate(passed, len(rows)),
    }
    return _suite_payload("conflicts", rows, aggregates, errors)


# ------------------------------------------------------------------ 知识追踪

_KNOWLEDGE_CASE_KEYS = ("case_id", "sequences", "responses", "weights",
                        "expected_mastery", "tolerance", "expected_theta_order", "config")


def run_knowledge(cases) -> dict:
    """跑知识追踪基准：BKT 掌握度 MAE / 容差命中，Rasch 能力排序。"""
    cases = check_cases(cases, "knowledge")
    ids = _collect_case_ids(cases)
    rows: list[dict] = []
    errors: list[dict] = []
    bkt_pairs: list[tuple[float, float]] = []
    within_ok = within_total = 0
    rasch_total = rasch_ok = 0

    for index, raw_case in enumerate(cases):
        case = _checked_case(raw_case, index, "knowledge", _KNOWLEDGE_CASE_KEYS)
        case_id = ids[index]
        config = KnowledgeConfig.from_dict(case.get("config"))
        has_sequences = "sequences" in case
        has_responses = "responses" in case
        if has_sequences == has_responses:
            raise ValueError(f"{case_id} 必须恰好给出 sequences（BKT）或 "
                             "responses（Rasch）之一。")
        case_errors: list[dict] = []

        if has_sequences:
            sequences = case.get("sequences")
            if not isinstance(sequences, list) or not sequences:
                raise ValueError(f"{case_id}.sequences 必须是非空的二维列表。")
            expected = _number_range(case.get("expected_mastery"),
                                     f"{case_id}.expected_mastery", 0.0, 1.0)
            tolerance = _number(case.get("tolerance"), f"{case_id}.tolerance")
            if tolerance < 0:
                raise ValueError(f"{case_id}.tolerance 必须是非负数。")
            weights = case.get("weights")
            model = BKTModel(config)
            try:
                fitted = model.fit(sequences, weights)
                masteries = [model.mastery(sequence, None if weights is None else weights[row])
                             for row, sequence in enumerate(sequences)]
            except ValueError as exc:
                raise ValueError(f"{case_id} 的 BKT 序列不合法：{exc}") from None
            deviations = [abs(mastery - expected) for mastery in masteries]
            inside = [deviation <= tolerance + _EPSILON for deviation in deviations]
            case_pairs = [(mastery, expected) for mastery in masteries]
            bkt_pairs.extend(case_pairs)
            within_total += len(inside)
            within_ok += sum(inside)
            if not all(inside):
                case_errors.append({
                    "code": "E_K_MASTERY_BIAS",
                    "detail": f"{sum(1 for flag in inside if not flag)}/{len(inside)} 条序列的"
                              f"掌握度偏离期望 {expected:.2f} 超过容差 {tolerance:.2f}"
                              f"（最大偏差 {max(deviations):.3f}）。"})
            metrics_payload = {
                "kind": "bkt",
                "masteries": [round(mastery, 6) for mastery in masteries],
                "expected_mastery": expected,
                "tolerance": tolerance,
                "mae": metrics.mae(case_pairs),
                "within_tolerance": metrics.rate(sum(inside), len(inside)),
                "params": {key: value for key, value in fitted.items()},
            }
        else:
            responses = case.get("responses")
            if not isinstance(responses, list) or not responses:
                raise ValueError(f"{case_id}.responses 必须是非空列表。")
            order_raw = case.get("expected_theta_order")
            if not isinstance(order_raw, list) or len(order_raw) < 2:
                raise ValueError(f"{case_id}.expected_theta_order 至少要有两个学习者。")
            expected_order = [_text(value, f"{case_id}.expected_theta_order")
                              for value in order_raw]
            if len(set(expected_order)) != len(expected_order):
                raise ValueError(f"{case_id}.expected_theta_order 里有重复的学习者。")
            model = RaschModel(config)
            try:
                fitted = model.fit(responses)
            except ValueError as exc:
                raise ValueError(f"{case_id} 的作答记录不合法：{exc}") from None
            theta = fitted["theta"]
            missing = [name for name in expected_order if name not in theta]
            if missing:
                raise ValueError(f"{case_id}.expected_theta_order 引用了没有作答记录的"
                                 f"学习者：{', '.join(missing)}。")
            ordered_ok = all(theta[left] <= theta[right] + _EPSILON
                             for left, right in zip(expected_order, expected_order[1:]))
            actual_order = sorted(expected_order, key=lambda name: (theta[name], name))
            rasch_total += 1
            rasch_ok += 1 if ordered_ok else 0
            if not ordered_ok:
                case_errors.append({
                    "code": "E_K_CALIBRATION",
                    "detail": "能力排序与 gold 不符：期望从小到大 " + " < ".join(expected_order)
                              + "，实际 " + " < ".join(actual_order)
                              + "（θ=" + "、".join(f"{name} {theta[name]:.3f}"
                                                  for name in expected_order) + "）。"})
            metrics_payload = {
                "kind": "rasch",
                "theta": {name: round(value, 6) for name, value in theta.items()},
                "expected_theta_order": expected_order,
                "actual_theta_order": actual_order,
                "order_ok": ordered_ok,
                "iterations": fitted["iterations"],
            }

        rows.append({"case_id": case_id, "passed": not case_errors,
                     "metrics": metrics_payload, "errors": case_errors})
        errors.extend({"case_id": case_id, **error} for error in case_errors)

    passed = sum(1 for row in rows if row["passed"])
    aggregates = {
        "bkt_mae": metrics.mae(bkt_pairs),
        "bkt_within_tolerance": metrics.rate(within_ok, within_total),
        "rasch_order_accuracy": metrics.rate(rasch_ok, rasch_total),
        "exact_case_rate": metrics.rate(passed, len(rows)),
    }
    return _suite_payload("knowledge", rows, aggregates, errors)


# ------------------------------------------------------------------ 排程

_SCHEDULING_CASE_KEYS = ("case_id", "tasks", "commitments", "config", "week_start", "gold")
_SCHEDULING_GOLD_KEYS = ("all_scheduled", "max_dropped", "min_dropped", "must_schedule",
                         "must_drop", "min_objective", "max_violations", "min_on_time_rate")


def _on_time(plan: PlanResult, tasks: list[CanonicalTask], week_start: str) -> tuple[int, int]:
    """返回 ``(按时, 迟到)``：按任务最晚一段结束时间与截止时间比较。"""
    base = datetime.combine(parse_date(week_start), time(0, 0))
    deadlines = {task.task_id: task.deadline_at() for task in tasks}
    chunks: dict[str, list] = {}
    for item in plan.items:
        chunks.setdefault(item.task_id, []).append(item)
    on_time = late = 0
    for task_id, task_chunks in chunks.items():
        deadline = deadlines.get(task_id)
        if deadline is None:
            continue
        ended = base + timedelta(minutes=max(chunk.end for chunk in task_chunks))
        if ended <= deadline:
            on_time += 1
        else:
            late += 1
    return on_time, late


def _task_id_list(raw, where: str) -> list[str]:
    if not isinstance(raw, list):
        raise ValueError(f"{where} 必须是任务 id 列表。")
    return [_text(value, where) for value in raw]


def run_scheduling(cases) -> dict:
    """跑排程基准：强制 ``engine="heuristic"``（不依赖 ortools），并复查硬约束。"""
    cases = check_cases(cases, "scheduling")
    ids = _collect_case_ids(cases)
    rows: list[dict] = []
    errors: list[dict] = []
    on_time_total = late_total = 0
    dropped_total = 0
    objective_total = 0
    violation_total = 0
    now = local_naive(_DEFAULT_NOW)

    for index, raw_case in enumerate(cases):
        case = _checked_case(raw_case, index, "scheduling", _SCHEDULING_CASE_KEYS)
        case_id = ids[index]
        config = SchedulingConfig.from_dict(case.get("config"))
        tasks = _canonical_tasks(case.get("tasks"), f"{case_id}.tasks")
        commitments = _commitments(case.get("commitments"), f"{case_id}.commitments")
        week_start = _week_start_of_case(case, now, f"{case_id}.week_start")

        plan = solve_week(tasks, commitments, config, week_start=week_start,
                          engine="heuristic")
        violations = metrics.constraint_violations(
            plan.to_dict(config.slot_minutes), config.to_dict())

        gold = check_object(case.get("gold"), f"{case_id}.gold")
        check_keys(gold, _SCHEDULING_GOLD_KEYS, f"{case_id}.gold")
        scheduled_ids = {item.task_id for item in plan.items}
        dropped_ids = {item.task_id for item in plan.dropped}
        on_time, late = _on_time(plan, tasks, week_start)
        on_time_rate = metrics.rate(on_time, on_time + late)
        case_errors: list[dict] = []

        max_violations = gold.get("max_violations", 0)
        if type(max_violations) is not int or max_violations < 0:
            raise ValueError(f"{case_id}.gold.max_violations 必须是非负整数。")
        if len(violations) > max_violations:
            for violation in violations:
                case_errors.append({"code": violation["code"], "detail": violation["detail"]})

        all_scheduled = gold.get("all_scheduled")
        if all_scheduled is not None and not isinstance(all_scheduled, bool):
            raise ValueError(f"{case_id}.gold.all_scheduled 必须是布尔值。")
        if all_scheduled is True and plan.dropped:
            case_errors.append({
                "code": "E_S_OVERLOAD_DROPPED",
                "detail": f"gold 要求全部排入，但放弃了 {len(plan.dropped)} 项："
                          + "、".join(item.task_id for item in plan.dropped) + "。"})
        if all_scheduled is False and not plan.dropped:
            case_errors.append({
                "code": "E_S_OVERLOAD_DROPPED",
                "detail": "gold 预期有任务排不下，但本周全部排入了。"})

        for name, lower in (("max_dropped", False), ("min_dropped", True)):
            bound = gold.get(name)
            if bound is None:
                continue
            if type(bound) is not int or bound < 0:
                raise ValueError(f"{case_id}.gold.{name} 必须是非负整数。")
            if lower and len(plan.dropped) < bound:
                case_errors.append({
                    "code": "E_S_OVERLOAD_DROPPED",
                    "detail": f"gold 要求至少放弃 {bound} 项，实际只放弃 "
                              f"{len(plan.dropped)} 项。"})
            if not lower and len(plan.dropped) > bound:
                case_errors.append({
                    "code": "E_S_OVERLOAD_DROPPED",
                    "detail": f"放弃了 {len(plan.dropped)} 项，超过 gold 允许的 {bound} 项："
                              + "、".join(item.task_id for item in plan.dropped) + "。"})

        for name, expected_state, label in (("must_schedule", scheduled_ids, "排入"),
                                            ("must_drop", dropped_ids, "放弃")):
            raw_ids = gold.get(name)
            if raw_ids is None:
                continue
            missing = [task_id for task_id in _task_id_list(raw_ids, f"{case_id}.gold.{name}")
                       if task_id not in expected_state]
            if missing:
                case_errors.append({
                    "code": "E_S_OVERLOAD_DROPPED",
                    "detail": f"gold 要求必须{label}的任务没有{label}："
                              + "、".join(missing) + "。"})

        min_objective = gold.get("min_objective")
        if min_objective is not None:
            bound = _number(min_objective, f"{case_id}.gold.min_objective")
            if plan.objective < bound:
                case_errors.append({
                    "code": "E_S_OBJECTIVE_GAP",
                    "detail": f"目标值 {plan.objective} 低于 gold 下界 {bound:g}。"})

        min_on_time = gold.get("min_on_time_rate")
        if min_on_time is not None:
            bound = _number_range(min_on_time, f"{case_id}.gold.min_on_time_rate", 0.0, 1.0)
            if on_time_rate is None:
                case_errors.append({
                    "code": "E_S_DEADLINE_MISSED",
                    "detail": "没有任何带截止时间的任务被排入，无法核对按时率。"})
            elif on_time_rate + _EPSILON < bound:
                case_errors.append({
                    "code": "E_S_DEADLINE_MISSED",
                    "detail": f"按时率 {on_time_rate:.3f} 低于 gold 要求 {bound:.3f}"
                              f"（按时 {on_time} 项、迟到 {late} 项）。"})

        on_time_total += on_time
        late_total += late
        dropped_total += len(plan.dropped)
        objective_total += plan.objective
        violation_total += len(violations)
        rows.append({
            "case_id": case_id,
            "passed": not case_errors,
            "metrics": {
                "solver": plan.solver,
                "status": plan.status,
                "objective": plan.objective,
                "scheduled_tasks": len(scheduled_ids),
                "dropped_tasks": len(plan.dropped),
                "scheduled_minutes": sum(item.minutes for item in plan.items),
                "on_time": on_time,
                "late": late,
                "on_time_rate": on_time_rate,
                "constraint_violations": len(violations),
                "scheduled": sorted(scheduled_ids),
                "dropped": sorted(dropped_ids),
            },
            "errors": case_errors,
        })
        errors.extend({"case_id": case_id, **error} for error in case_errors)

    passed = sum(1 for row in rows if row["passed"])
    aggregates = {
        "on_time": {"on_time": on_time_total, "late": late_total,
                    "rate": metrics.rate(on_time_total, on_time_total + late_total)},
        "dropped": {"total": dropped_total,
                    "max_per_case": max((row["metrics"]["dropped_tasks"] for row in rows),
                                        default=0)},
        "objective": {"total": objective_total},
        "constraint_violations": {"total": violation_total},
        "exact_case_rate": metrics.rate(passed, len(rows)),
    }
    return _suite_payload("scheduling", rows, aggregates, errors)
