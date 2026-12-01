"""知识追踪：BKT 掌握度 + 简化 Rasch 能力值 + 知识点画像 + 复习预算。

对外只暴露五个名字：

* ``BKTModel``      —— 标准贝叶斯知识追踪，用 EM/Baum-Welch 拟合四个参数；
* ``RaschModel``    —— 简化 Rasch（1PL），带 L2 正则的交替牛顿法；
* ``KnowledgeEvent``—— 一条学习事件（测验 / 理解程度 / 任务 / 考试）；
* ``build_profile`` —— 把事件汇总成逐课程、逐知识点的掌握画像；
* ``review_plan``   —— 按「薄弱 × 考试权重 × 遗忘」分配考前复习预算。

约定：

* 只依赖标准库和 ``planner_core.core``，不 import 其他功能子包，也不联网；
* 同样输入（包括显式传入的 ``now``）必然得到同样输出，全程不使用随机数；
* 概率一律夹紧、``log(0)`` 有防护、sigmoid 有溢出防护，非法输入抛 ``ValueError``。
"""

from __future__ import annotations

from .bkt import BKTModel
from .irt import RaschModel
from .profile import KnowledgeEvent, build_profile, review_plan

__all__ = [
    "BKTModel",
    "RaschModel",
    "KnowledgeEvent",
    "build_profile",
    "review_plan",
]
