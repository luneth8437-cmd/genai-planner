"""统一误差分类体系：把运行时错误码和评测失败码放进同一张表。

为什么需要统一：排程报告、冲突报告、归一化摘要各自有一套错误码，网页和评测要按同一个
口径统计「这周到底哪里出了问题」。所以这里把三类东西收进 ``ERROR_TAXONOMY``：

1. **已有运行时代码**——直接复用 ``planner_core.normalization.engine.NORMALIZATION_CODES``
   和 ``planner_core.conflicts.engine.CONFLICT_RULES`` 的键与说明，不另写一份，
   源代码加了新码这里也会自动出现（用通用条目兜底，避免 import 时炸掉）；
2. **知识追踪 / 排程 / 管线的新码**——``E_K_*``、``E_S_*``、``E_P_*``；
3. **评测专用码**——``E_N_*`` / ``E_C_*`` / ``E_S_*`` 里描述「基准跑出来不对」的那些，
   和运行时错误区分开：运行时错误是产品行为，评测错误是「和 gold 不一致」。

每个条目的字段：

* ``module``：``normalization`` / ``conflicts`` / ``knowledge`` / ``scheduling`` / ``pipeline``；
* ``label``：一句话中文名称，给网页和 CSV 用；
* ``severity``：``blocking``（必须改，计划不可用）/ ``warning``（要人看但不一定错）/ ``info``（提示）；
* ``hint``：排查方向，写给下一个人看；
* ``owner``：负责的模块小组，方便把报告直接分派出去。

``describe_error`` 对未知码返回通用条目而不是抛错——报告里出现新码时不能让整个评测挂掉。
"""

from __future__ import annotations

from ..conflicts.engine import CONFLICT_RULES
from ..normalization.engine import NORMALIZATION_CODES

__all__ = ["ERROR_TAXONOMY", "TAXONOMY_VERSION", "catalog", "describe_error"]

#: 分类体系版本；报告里的 ``taxonomy_version`` 用它，改了字段含义就要加一。
TAXONOMY_VERSION = 1

#: 允许的模块与严重度；测试会核对表里没有越界的值。
MODULES = ("normalization", "conflicts", "knowledge", "scheduling", "pipeline")
SEVERITIES = ("blocking", "warning", "info")

_OWNER = {
    "normalization": "归一化组",
    "conflicts": "冲突规则组",
    "knowledge": "知识追踪组",
    "scheduling": "排程组",
    "pipeline": "管线组",
}

#: 已有运行时代码的严重度与排查提示（label 直接用源代码里的中文说明）。
_NORMALIZATION_SPECS = {
    "E_N_DUE_CONFLICT": ("warning", "不同来源给出的截止时间不一致；以官方来源为准，并进人工确认。"),
    "E_N_COURSE_CONFLICT": ("warning", "同一任务被归到不同课程；缺少课程归属时不要自动合并。"),
    "E_N_TYPE_CONFLICT": ("warning", "不同来源把任务标成不同类型；先看 type_family 是否同族。"),
    "E_N_NUMBER_CONFLICT": ("warning", "题号写法不同（#7 / 07 / 第七次）；检查 extract_number。"),
    "E_N_MISSING_COURSE": ("blocking", "没有课程归属就无法排程；补课程对照表或让用户确认。"),
    "E_N_MISSING_DUE": ("warning", "所有来源都没有截止时间；按任务类型决定是否进待确认。"),
    "E_N_DATE_AMBIGUOUS": ("blocking", "日期写法有歧义或年份靠推断；不确认就不要排到日历上。"),
    "E_N_DATE_PRECISION": ("info", "只有日期没有时刻，按当天 23:59 处理；不要凭空发明时间。"),
    "E_N_LOW_CONFIDENCE": ("warning", "合并后的置信度低于门槛；进待确认队列。"),
    "E_N_SOURCE_MISMATCH": ("warning", "同一来源对同一任务有多个标题，可能页面改过。"),
    "E_N_TASK_TYPE_UNKNOWN": ("warning", "判断不出任务类型；会影响时长估算和复习安排。"),
}

_CONFLICT_SPECS = {
    "C1_REVIEW": ("warning", "数据不确定，进人工确认队列；这是提示，不是冲突。"),
    "C2_IMPLAUSIBLE_TIME": ("warning", "截止/考试时间落在凌晨，多半是抽取错误；先核对原始通知。"),
    "C3_PAST_DUE": ("warning", "任务已过期仍未完成；顺延成欠账或确认放弃。"),
    "C4_DUPLICATE_UNMERGED": ("warning", "同课程、同标题、同截止却有两条；实体对齐没合并成功。"),
    "C5_TIME_OVERLAP": ("blocking", "计划块与计划块/固定课表互相压时间；必须重排。"),
    "C6_DEADLINE_LATE": ("blocking", "排到的结束时间晚于截止；换到更早的空档。"),
    "C7_DAILY_OVERLOAD": ("blocking", "单日安排超过每日上限；摊到本周其他天。"),
    "C8_COMMUTE_GAP": ("warning", "相邻两节地点不同、间隔不足；确认能否赶到。"),
    "C9_CAPACITY_DEFICIT": ("warning", "本周任务总量超过可用时间，是诚实的容量诊断。"),
    "C10_HIGH_PRIORITY_DROPPED": ("warning", "P4/P5 任务没排进去；确认降低优先级还是腾时间。"),
    "C11_OUTSIDE_WAKING": ("blocking", "计划块落在 07:00–23:00 之外；属于睡眠时段违规。"),
    "C12_COMMITMENT_OVERLAP": ("blocking", "固定课表自身有两节重叠，是数据问题。"),
}

#: 知识追踪 / 排程 / 管线 / 评测新增的码。
_EXTRA = {
    # ---- 知识追踪
    "E_K_MASTERY_BIAS": {
        "module": "knowledge", "severity": "warning",
        "label": "BKT 掌握度偏离基准",
        "hint": "掌握度与基准期望的偏差超过容差；先看序列长度和软正确度是否太少。",
    },
    "E_K_CALIBRATION": {
        "module": "knowledge", "severity": "warning",
        "label": "Rasch 能力标定错误",
        "hint": "拟合出的学习者能力排序与基准期望不符；检查作答矩阵是否有区分度。",
    },
    # ---- 排程
    "E_S_DEADLINE_MISSED": {
        "module": "scheduling", "severity": "warning",
        "label": "按时率不达标",
        "hint": "任务被排到截止之后；看截止时间、可安排窗口和每日上限是否互相矛盾。",
    },
    "E_S_OVERLOAD_DROPPED": {
        "module": "scheduling", "severity": "warning",
        "label": "放弃数与基准不符",
        "hint": "本周容量不足或某任务本不该被放弃；先用诊断里的 demand/available 自查。",
    },
    "E_S_CONSTRAINT": {
        "module": "scheduling", "severity": "blocking",
        "label": "排程违反硬约束",
        "hint": "任务块重叠、每日超量、落在可安排时间外或段编号重复；detail 里写了具体一条。",
    },
    "E_S_OBJECTIVE_GAP": {
        "module": "scheduling", "severity": "warning",
        "label": "目标值低于基准下界",
        "hint": "兜底解的目标值比基准下界低；先确认没有把最优解写死成 gold。",
    },
    # ---- 管线
    "E_P_PIPELINE_SHAPE": {
        "module": "pipeline", "severity": "blocking",
        "label": "闭环输出结构不对",
        "hint": "tasks/plan/conflicts/summary 缺字段或类型不对；下游网页和评测都会读它。",
    },
    # ---- 归一化评测
    "E_N_OVER_MERGE": {
        "module": "normalization", "severity": "blocking",
        "label": "多合并（不同任务被并成一条）",
        "hint": "检查强身份（课程+类型+题号）是否过宽，或标题相似度阈值是否太低。",
    },
    "E_N_UNDER_MERGE": {
        "module": "normalization", "severity": "blocking",
        "label": "漏合并（同一任务被拆成多条）",
        "hint": "检查题号抽取、日期容差和标题相似度；跨平台写法差异常导致漏合并。",
    },
    "E_N_TASK_COUNT": {
        "module": "normalization", "severity": "warning",
        "label": "合并后任务数不对",
        "hint": "任务数与 gold 不一致，通常伴随多合并或漏合并，先看那两条。",
    },
    "E_N_FIELD_MISMATCH": {
        "module": "normalization", "severity": "warning",
        "label": "字段采信与基准不符",
        "hint": "课程/类型/截止日期选错了来源；按「可信度 → 时间精度 → 新旧」复查。",
    },
    "E_N_REVIEW_ROUTING": {
        "module": "normalization", "severity": "warning",
        "label": "待确认队列与基准不符",
        "hint": "该确认的没进待确认，或不该确认的进了；核对 confidence_floor 和 review 标记。",
    },
    # ---- 冲突评测
    "E_C_MISSED_CONFLICT": {
        "module": "conflicts", "severity": "blocking",
        "label": "漏检冲突",
        "hint": "gold 里有、检测结果没有；detail 里写了具体规则和受影响任务。",
    },
    "E_C_SPURIOUS_CONFLICT": {
        "module": "conflicts", "severity": "warning",
        "label": "多报冲突",
        "hint": "检测结果里有、gold 里没有；检查规则阈值，或确认 gold 是否需要更新。",
    },
    "E_C_REVIEW_MISS": {
        "module": "conflicts", "severity": "warning",
        "label": "漏掉待确认任务",
        "hint": "该进人工确认队列的任务没进；核对 requires_review 与 review 标记。",
    },
    "E_C_REVIEW_EXTRA": {
        "module": "conflicts", "severity": "info",
        "label": "多出待确认任务",
        "hint": "不确定数据被过度送进人工确认；会让用户多确认几次。",
    },
}

_FALLBACK = {
    "normalization": ("warning", "还没有登记说明；先按「需要人看」处理，再补进分类体系。"),
    "conflicts": ("warning", "还没有登记说明；先按「需要人看」处理，再补进分类体系。"),
}


def _entry(module: str, label: str, severity: str, hint: str) -> dict:
    return {"module": module, "label": label, "severity": severity,
            "hint": hint, "owner": _OWNER[module]}


def _build_taxonomy() -> dict[str, dict]:
    """按「已有代码 → 新增代码」的顺序建表；源代码新增的码用通用条目兜底。"""
    table: dict[str, dict] = {}
    for code, label in NORMALIZATION_CODES.items():
        severity, hint = _NORMALIZATION_SPECS.get(code, _FALLBACK["normalization"])
        table[code] = _entry("normalization", label, severity, hint)
    for code, label in CONFLICT_RULES.items():
        severity, hint = _CONFLICT_SPECS.get(code, _FALLBACK["conflicts"])
        table[code] = _entry("conflicts", label, severity, hint)
    for code, spec in _EXTRA.items():
        table[code] = _entry(spec["module"], spec["label"], spec["severity"], spec["hint"])
    return table


#: ``code -> {"module","label","severity","hint","owner"}``。
ERROR_TAXONOMY: dict[str, dict] = _build_taxonomy()


def _generic(code) -> dict:
    return {
        "code": code,
        "module": "pipeline",
        "label": "未登记的错误码",
        "severity": "warning",
        "hint": "分类体系里没有这个码；先确认拼写，再把新码补进 taxonomy.py。",
        "owner": _OWNER["pipeline"],
    }


def describe_error(code: str) -> dict:
    """返回一个错误码的完整条目（含 ``code``）；未知码返回通用条目，不抛错。"""
    entry = ERROR_TAXONOMY.get(code) if isinstance(code, str) else None
    if entry is None:
        generic = _generic(code)
        return generic
    return {"code": code, **entry}


def catalog() -> list[dict]:
    """按错误码排序的完整清单，供网页/文档直接遍历。"""
    return [describe_error(code) for code in sorted(ERROR_TAXONOMY)]
