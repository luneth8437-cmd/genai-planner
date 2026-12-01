"""个人工作台的智能层：归一化去重 → 冲突检测 → 能力画像 → 约束排程 → 评测。

五个功能各自一个子包，互不 import；唯一把它们串起来的是 ``pipeline``：

    src/planner_core/
      core/          领域模型、时间坐标、配置、存储
      normalization/ 单条归一化 + 去重 / 实体对齐 / 字段采信
      conflicts/     冲突检测规则引擎
      knowledge/     BKT + 简化 IRT + 复习预算
      scheduling/    CP-SAT 模型 + 纯 Python 兜底 + 解释
      evaluation/    基准集、误差分类、报告
      pipeline/      闭环编排与 Planner 文件适配
      adapters/      复用仓库已有模块的薄适配层（task_normalization、conflict_engine、commute）
      cli.py         命令行入口

设计文档见 ``docs/PLANNER_CORE.md``；运行 ``python -I src/planner_core/cli.py demo``
可以离线看一遍完整闭环。
"""

from __future__ import annotations

__version__ = "0.1.0"
__all__ = ["__version__"]
