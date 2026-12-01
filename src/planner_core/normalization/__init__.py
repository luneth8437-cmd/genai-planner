"""归一化 + 去重 / 实体对齐。

对外只需要两个函数：

    from planner_core.normalization import align, summarize
    tasks = align(observations)
    print(summarize(observations, tasks))

单条记录的解析（日期、课程、类型）优先复用仓库已有的
``task_normalization.TaskNormalizer``，本子包只负责「多条记录怎么变成一条」。
"""

from .engine import NORMALIZATION_CODES, align, summarize
from .source import effective_trust, is_official, platform
from .text import canonical_kind, extract_number, infer_task_type, similarity, title_key

__all__ = [
    "align", "summarize", "NORMALIZATION_CODES",
    "effective_trust", "is_official", "platform",
    "canonical_kind", "extract_number", "infer_task_type", "similarity", "title_key",
]
