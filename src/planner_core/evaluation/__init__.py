"""评测集 + 误差分类体系。

智能层（归一化、冲突、知识追踪、排程）有了实现，就需要一套**能重复、能解释**的度量：
每次改动后跑同一批基准，看聚类有没有多合并、冲突有没有漏检、掌握度有没有偏、排程有没有
违反硬约束。这个子包只做三件事：

* :mod:`planner_core.evaluation.metrics` —— 纯函数指标（P/R/F1、聚类配对、MAE、Brier、
  排程硬约束检查），自己算，不依赖 sklearn；
* :mod:`planner_core.evaluation.taxonomy` —— 统一误差分类体系（``ERROR_TAXONOMY``），
  把运行时错误码和评测失败码放进同一张表，报告、网页、CSV 用同一个口径；
* :mod:`planner_core.evaluation.suites`、:mod:`planner_core.evaluation.harness` —— 四套基准
  （normalization / conflicts / knowledge / scheduling）的执行器和汇总报告。

用法::

    from planner_core.evaluation import run_all, describe_error

    report = run_all()                       # 读 tests/fixtures/planner_core/
    print(report["totals"])                  # {"cases": N, "passed": N, ...}
    print(describe_error("E_S_CONSTRAINT"))  # 分类体系里的条目

约定：只依赖标准库，确定性（基准集显式给出 now / week_start），不联网，不写任何文件——
报告由调用方决定写到哪；数据坏了抛 ``ValueError``，产品行为与 gold 不一致只记错误条目。
"""

from __future__ import annotations

from .harness import default_fixtures_dir, run_all
from .taxonomy import ERROR_TAXONOMY, TAXONOMY_VERSION, catalog, describe_error

__all__ = [
    "ERROR_TAXONOMY",
    "TAXONOMY_VERSION",
    "catalog",
    "default_fixtures_dir",
    "describe_error",
    "run_all",
]
