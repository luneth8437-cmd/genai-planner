"""planner_core 的异常类型。网页接口只需要把 CoreError 转成可读的 400。"""

from __future__ import annotations


class CoreError(ValueError):
    """输入或状态有问题，消息可直接展示给用户。"""


class ValidationError(CoreError):
    """数据格式不符合约定。"""


class StorageError(CoreError):
    """读写规划文件失败。"""
