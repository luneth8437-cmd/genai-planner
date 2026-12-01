"""JSON 读写与敏感字段防护。

只用于本项目自己生成的报告/状态；不碰 Planner 的计划文件。
写入一律「临时文件 + os.replace」，损坏时拒绝覆盖。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from .errors import StorageError, ValidationError

_PRIVATE_KEY = re.compile(
    r"(?:password|passwd|sesskey|MoodleSession\w*|jwt|access_token|refresh_token|authorization|"
    r"cookie|totp_secret|api_key|runtime_key|token|secret|SAMLResponse)", re.I)
_PRIVATE_VALUE = re.compile(
    r'(["\']?\b(?:password|passwd|sesskey|jwt|access_token|refresh_token|authorization|cookie|'
    r'totp_secret|api_key|runtime_key|token|secret|SAMLResponse)\b["\']?\s*[:=]\s*)'
    r'("[^"]*"|\'[^\']*\'|Bearer\s+[^\s,;}\]]+|[^\s,;}\]]+)', re.I)


def assert_safe_data(value) -> None:
    """拒绝明显的凭据字段/值，避免把会话信息写进报告。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and _PRIVATE_KEY.fullmatch(key.replace("-", "_")):
                raise StorageError("内容含凭据字段，已拒绝写入。")
            assert_safe_data(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            assert_safe_data(item)
    elif isinstance(value, str):
        for match in _PRIVATE_VALUE.finditer(value):
            if match.group(2).strip("\"'") != "***":
                raise StorageError("内容含疑似会话凭据，已拒绝写入。")


def read_json(path, default=None):
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        raise StorageError(f"文件无法读取：{path.name}（{type(exc).__name__}）。") from None
    return data


def write_json(path, data, *, safe: bool = True) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if safe:
        assert_safe_data(data)
    text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    handle = None
    temp = None
    try:
        handle, temp = tempfile.mkstemp(prefix=path.name + ".", suffix=".part", dir=str(path.parent))
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            handle = None
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        return path
    except OSError as exc:
        raise StorageError(f"文件无法写入：{path.name}（{type(exc).__name__}）。") from None
    finally:
        if handle is not None:
            try:
                os.close(handle)
            except OSError:
                pass
        if temp is not None and os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass


def report_dir(root, name: str = "智能排程") -> Path:
    """报告输出目录：``<学习根目录>/运行/智能排程``（由调用方决定是否写入）。"""
    if not isinstance(root, (str, Path)):
        raise ValidationError("root 需要路径。")
    return Path(root) / "运行" / name
