"""评测用的纯函数指标：分类 P/R/F1、聚类配对 P/R/F1、回归误差、概率校准与排程约束检查。

设计约定：

* 只依赖标准库和 ``planner_core.core``，不 import sklearn、不联网、不写盘；
* 所有函数都是纯函数：不修改调用方传入的列表/字典，同样输入必然同样输出；
* 分母为 0 时一律返回 ``None``（表示「这个指标在本次数据上无定义」），
  而不是悄悄返回 0 或 1——报告里 ``None`` 和「差」是两件事；
* 浮点结果四舍五入到 6 位小数，让 JSON 报告在不同机器上稳定可比。

指标口径（报告里也用这些名字）：

* ``prf``：集合级精确率/召回率，冲突检测、待确认队列、聚类配对都用它；
* ``pairwise_prf``：把「同一簇内的任意两点」展开成观测对再算 P/R/F1，
  这样簇大小不影响权重，也比「按簇编号比较」更能反映实体对齐的真实错误；
* ``mae``：掌握度等连续量的平均绝对误差；
* ``brier``：概率预测的校准（均方误差），例如「考前掌握度 > 0.6 就算会」这类预测；
* ``constraint_violations``：排程结果的硬约束自检，返回空列表才算通过。
"""

from __future__ import annotations

import math

from ..core.config import SchedulingConfig
from ..core.timeutil import clock_minutes, minutes_clock, parse_date

__all__ = [
    "brier",
    "constraint_violations",
    "mae",
    "pairwise_prf",
    "prf",
    "rate",
]

#: 报告里浮点数保留的小数位；固定下来方便比较不同机器、不同次运行的报告。
ROUND_DIGITS = 6


# ------------------------------------------------------------------ 小工具

def _count(value, name: str) -> int:
    """非负整数计数；布尔值（``True``/``False``）不算整数，避免误用。"""
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} 必须是非负整数，收到 {value!r}。")
    return value


def _number(value, name: str) -> float:
    """有限浮点数；拒绝布尔值和 NaN/∞。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数字，收到 {type(value).__name__}。")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数字。")
    return number


def _ratio(numerator: float, denominator: float) -> float | None:
    """分母为 0 时返回 ``None``；否则返回四舍五入后的比值。"""
    if denominator <= 0:
        return None
    return round(numerator / denominator, ROUND_DIGITS)


# ------------------------------------------------------------------ 集合指标

def prf(tp: int, fp: int, fn: int) -> dict:
    """集合级精确率 / 召回率 / F1。

    ``tp`` / ``fp`` / ``fn`` 都是非负整数。``precision`` 的分母是 ``tp+fp``，
    ``recall`` 的分母是 ``tp+fn``，``f1`` 用 ``2·tp / (2·tp+fp+fn)``
    （与 ``2PR/(P+R)`` 等价，分母为 0 恰好只在三个计数全为 0 时出现）。
    哪个分母是 0，哪个比率就是 ``None``。

    >>> prf(3, 1, 2)["f1"]
    0.666667
    >>> prf(0, 0, 0)["precision"] is None
    True
    """
    tp = _count(tp, "tp")
    fp = _count(fp, "fp")
    fn = _count(fn, "fn")
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
        "f1": _ratio(2 * tp, 2 * tp + fp + fn),
    }


def rate(correct: int, total: int) -> float | None:
    """``correct / total``；``total`` 为 0（空用例）时返回 ``None``。"""
    correct = _count(correct, "correct")
    total = _count(total, "total")
    if correct > total:
        raise ValueError(f"correct（{correct}）不能大于 total（{total}）。")
    return _ratio(correct, total)


def _cluster_points(clusters, name: str) -> list[list[int]]:
    """校验「点编号列表的列表」，并返回新的整数列表（不修改调用方数据）。"""
    if isinstance(clusters, (str, bytes)) or not isinstance(clusters, (list, tuple)):
        raise ValueError(f"{name} 必须是「点编号列表」的列表。")
    result: list[list[int]] = []
    for index, cluster in enumerate(clusters):
        if isinstance(cluster, (str, bytes)) or not isinstance(cluster, (list, tuple)):
            raise ValueError(f"{name} 第 {index} 个簇必须是点编号的列表。")
        points: list[int] = []
        for point in cluster:
            if type(point) is not int or point < 0:
                raise ValueError(f"{name} 第 {index} 个簇里的点必须是非负整数，收到 {point!r}。")
            points.append(point)
        if len(set(points)) != len(points):
            raise ValueError(f"{name} 第 {index} 个簇里有重复的点。")
        result.append(points)
    return result


def _pairs_of(clusters: list[list[int]]) -> set[tuple[int, int]]:
    """把每个簇展开成「无序点对」集合；单点簇不产生点对。"""
    pairs: set[tuple[int, int]] = set()
    for cluster in clusters:
        ordered = sorted(cluster)
        for position, left in enumerate(ordered):
            for right in ordered[position + 1:]:
                pairs.add((left, right))
    return pairs


def _assert_disjoint(clusters: list[list[int]], name: str) -> None:
    """同一个点不能同时出现在两个簇里；否则点对会被重复计算。"""
    seen: set[int] = set()
    for cluster in clusters:
        for point in cluster:
            if point in seen:
                raise ValueError(f"{name} 里同一个点（{point}）出现在多个簇中。")
            seen.add(point)


def pairwise_prf(gold_clusters: list[list[int]], predicted_clusters: list[list[int]]) -> dict:
    """按「同一簇内任意两点」展开成观测对，再算聚类 P/R/F1。

    gold 与预测都只给簇的点编号列表；每个点最多出现在一个簇里（否则点对会重复计算）。
    只评估**两组里都出现过**的点：
    某个点只在一侧出现时（例如聚类器丢弃了这条记录），无法判断它和别的点该不该同簇，
    直接忽略，而不是当成错误；两个点都只在同一侧出现时，另一侧缺了这对就是误判。

    返回 :func:`prf` 的六个字段，外加 ``scored_points`` / ``gold_pairs`` /
    ``predicted_pairs`` / ``gold_clusters`` / ``predicted_clusters`` 便于核对。
    空输入返回全 ``None`` 的比率，不抛错。
    """
    gold = _cluster_points(gold_clusters, "gold_clusters")
    predicted = _cluster_points(predicted_clusters, "predicted_clusters")
    _assert_disjoint(gold, "gold_clusters")
    _assert_disjoint(predicted, "predicted_clusters")
    scored = {point for cluster in gold for point in cluster}
    scored &= {point for cluster in predicted for point in cluster}
    gold_pairs = {pair for pair in _pairs_of(gold) if pair[0] in scored and pair[1] in scored}
    predicted_pairs = {pair for pair in _pairs_of(predicted)
                       if pair[0] in scored and pair[1] in scored}
    result = prf(len(gold_pairs & predicted_pairs),
                 len(predicted_pairs - gold_pairs),
                 len(gold_pairs - predicted_pairs))
    result.update({
        "scored_points": len(scored),
        "gold_pairs": len(gold_pairs),
        "predicted_pairs": len(predicted_pairs),
        "gold_clusters": len(gold),
        "predicted_clusters": len(predicted),
    })
    return result


# ------------------------------------------------------------------ 连续量

def mae(pairs: list[tuple[float, float]]) -> float | None:
    """平均绝对误差；``pairs`` 是 ``(预测值, 真值)`` 的列表，空列表返回 ``None``。"""
    if isinstance(pairs, (str, bytes)) or not isinstance(pairs, (list, tuple)):
        raise ValueError("mae 需要 (预测值, 真值) 对的列表。")
    errors: list[float] = []
    for index, pair in enumerate(pairs):
        if isinstance(pair, (str, bytes)) or not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"mae 第 {index} 项必须是 (预测值, 真值) 二元组。")
        predicted = _number(pair[0], f"mae 第 {index} 项的预测值")
        actual = _number(pair[1], f"mae 第 {index} 项的真值")
        errors.append(abs(predicted - actual))
    if not errors:
        return None
    return round(sum(errors) / len(errors), ROUND_DIGITS)


def brier(predictions: list[tuple[float, bool]]) -> float | None:
    """Brier 分数（均方误差）：``mean((概率 − 结果)²)``，空列表返回 ``None``。

    概率必须落在 0–1；结果接受 ``True`` / ``False``（JSON 的 true/false），
    也接受 ``0`` / ``1``，方便手写用例。数值越小校准越好。
    """
    if isinstance(predictions, (str, bytes)) or not isinstance(predictions, (list, tuple)):
        raise ValueError("brier 需要 (概率, 结果) 对的列表。")
    errors: list[float] = []
    for index, pair in enumerate(predictions):
        if isinstance(pair, (str, bytes)) or not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"brier 第 {index} 项必须是 (概率, 结果) 二元组。")
        probability = _number(pair[0], f"brier 第 {index} 项的概率")
        if not 0.0 <= probability <= 1.0:
            raise ValueError(f"brier 第 {index} 项的概率必须在 0–1 之间，收到 {probability!r}。")
        outcome = pair[1]
        if isinstance(outcome, bool):
            observed = 1.0 if outcome else 0.0
        elif type(outcome) is int and outcome in (0, 1):
            observed = float(outcome)
        else:
            raise ValueError(f"brier 第 {index} 项的结果必须是 true/false 或 0/1。")
        errors.append((probability - observed) ** 2)
    if not errors:
        return None
    return round(sum(errors) / len(errors), ROUND_DIGITS)


# ------------------------------------------------------------------ 排程硬约束

def _violation(kind: str, detail: str, date: str | None = None, task_ids=()) -> dict:
    """一条约束违规；``code`` 统一是 ``E_S_CONSTRAINT``，用 ``kind`` 区分具体规则。"""
    return {"code": "E_S_CONSTRAINT", "kind": kind, "date": date,
            "task_ids": list(task_ids), "detail": detail}


def _coerce_scheduling_config(config) -> SchedulingConfig:
    """接受 ``SchedulingConfig`` 或它的 ``to_dict()``；其它类型一律拒绝。"""
    if isinstance(config, SchedulingConfig):
        return config
    if isinstance(config, dict):
        return SchedulingConfig.from_dict(config)
    raise ValueError("config 必须是 SchedulingConfig.to_dict() 的返回对象。")


def _plan_rows(plan) -> list[dict]:
    """把 ``PlanResult.to_dict()`` 的条目换算成当天分钟区间。

    ``to_dict()`` 里的 ``start`` / ``end`` 是 ``HH:MM`` 文本、``minutes`` 是整数分钟；
    这里以 ``date`` + ``start`` + ``minutes`` 为准，并核对 ``end`` 没有自相矛盾。
    """
    if not isinstance(plan, dict):
        raise ValueError("plan 必须是 PlanResult.to_dict() 的返回对象。")
    items = plan.get("items", [])
    if not isinstance(items, list):
        raise ValueError("plan.items 必须是列表。")
    rows: list[dict] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"plan.items[{index}] 必须是对象。")
        task_id = item.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError(f"plan.items[{index}] 缺少 task_id。")
        try:
            day = parse_date(item.get("date"))
        except ValueError:
            raise ValueError(f"plan.items[{index}] 的 date 必须是 YYYY-MM-DD，"
                             f"收到 {item.get('date')!r}。") from None
        try:
            begin = clock_minutes(item.get("start"))
        except ValueError:
            raise ValueError(f"plan.items[{index}] 的 start 必须是 HH:MM，"
                             f"收到 {item.get('start')!r}。") from None
        minutes = item.get("minutes")
        if type(minutes) is not int or minutes <= 0:
            raise ValueError(f"plan.items[{index}] 的 minutes 必须是正整数，收到 {minutes!r}。")
        chunk_index = item.get("chunk_index", 0)
        if type(chunk_index) is not int or chunk_index < 0:
            raise ValueError(f"plan.items[{index}] 的 chunk_index 必须是非负整数。")
        finish = begin + minutes
        end_text = item.get("end")
        if end_text is not None and end_text != minutes_clock(finish % 1440):
            raise ValueError(f"plan.items[{index}] 的 end（{end_text!r}）与 "
                             f"start+minutes（{minutes_clock(finish % 1440)!r}）不一致。")
        rows.append({"task_id": task_id, "date": day.isoformat(), "begin": begin,
                     "end": finish, "minutes": minutes, "chunk_index": chunk_index,
                     "start": item.get("start")})
    return rows


def constraint_violations(plan: dict, config: dict) -> list[dict]:
    """检查排程结果的硬约束；返回 ``[{"code","kind","date","task_ids","detail"}]``。

    ``plan`` 是 ``PlanResult.to_dict()`` 的结构，``config`` 是
    ``SchedulingConfig.to_dict()`` 的结构。检查四件事：

    1. 任务块不重叠——同一天两个块的区间有交集（``kind="overlap"``）；
    2. 每日分钟不超过 ``daily_cap_minutes``（``kind="daily_cap"``）；
    3. 块完整落在 ``day_start``–``day_end`` 内，跨午夜也算越界（``kind="outside_window"``）；
    4. 同一 ``task_id`` 的 ``chunk_index`` 唯一，避免把同一段重复排两次（``kind="chunk_index"``）。

    返回空列表表示通过。结果按 ``(kind, date, detail)`` 排序，保证确定性。
    结构不合法的 ``plan`` / ``config`` 抛 ``ValueError``（而不是记成一条违规），
    因为「数据坏了」和「计划违反了约束」要分开报告。
    """
    settings = _coerce_scheduling_config(config)
    rows = _plan_rows(plan)
    window_start = clock_minutes(settings.day_start)
    window_end = clock_minutes(settings.day_end)
    violations: list[dict] = []

    by_date: dict[str, list[dict]] = {}
    for row in rows:
        by_date.setdefault(row["date"], []).append(row)

    for date in sorted(by_date):
        day_rows = sorted(by_date[date], key=lambda row: (row["begin"], row["task_id"],
                                                         row["chunk_index"]))
        # 1) 区间重叠：按开始时间扫描，后面的块一旦不早于当前块的结束就可以停。
        for position, left in enumerate(day_rows):
            for right in day_rows[position + 1:]:
                if right["begin"] >= left["end"]:
                    break
                overlap_minutes = min(left["end"], right["end"]) - right["begin"]
                violations.append(_violation(
                    "overlap",
                    f"{date} 的「{left['task_id']}」（{minutes_clock(left['begin'])}–"
                    f"{minutes_clock(left['end'] % 1440)}）与「{right['task_id']}」（"
                    f"{right['start']}–{minutes_clock(right['end'] % 1440)}）"
                    f"重叠 {overlap_minutes} 分钟。",
                    date=date, task_ids=[left["task_id"], right["task_id"]]))
        # 2) 每日上限
        total = sum(row["minutes"] for row in day_rows)
        if total > settings.daily_cap_minutes:
            violations.append(_violation(
                "daily_cap",
                f"{date} 安排了 {total} 分钟，超过每日上限 {settings.daily_cap_minutes} 分钟。",
                date=date, task_ids=sorted({row["task_id"] for row in day_rows})))
        # 3) 可安排时间窗
        for row in day_rows:
            if row["begin"] < window_start or row["end"] > window_end:
                violations.append(_violation(
                    "outside_window",
                    f"{date} 的「{row['task_id']}」排在 {row['start']}–"
                    f"{minutes_clock(row['end'] % 1440)}，不在 "
                    f"{settings.day_start}–{settings.day_end} 的可安排时间内。",
                    date=date, task_ids=[row["task_id"]]))

    # 4) 同一任务的段编号唯一
    seen: dict[tuple[str, int], str] = {}
    for row in rows:
        key = (row["task_id"], row["chunk_index"])
        if key in seen:
            violations.append(_violation(
                "chunk_index",
                f"「{row['task_id']}」的 chunk_index {row['chunk_index']} 重复出现"
                f"（{seen[key]} 与 {row['date']}）。",
                date=row["date"], task_ids=[row["task_id"]]))
        else:
            seen[key] = row["date"]

    violations.sort(key=lambda item: (item["kind"], item.get("date") or "", item["detail"]))
    return violations
