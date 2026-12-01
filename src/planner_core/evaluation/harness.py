"""四套基准的汇总执行器：读基准文件、跑各套基准、给出总计。

``run_all(fixtures_dir=None)`` 是评测的唯一入口：

* ``fixtures_dir`` 缺省是仓库里的 ``tests/fixtures/planner_core/``（按本文件位置推算）；
* 必须存在 ``normalization.json``、``conflicts.json``、``knowledge.json``；
  ``scheduling.json`` 可选，缺了就在该套结果里写 ``skipped`` 原因并跳过（不让整个评测失败）；
* 基准文件必须是 UTF-8 JSON，顶层字段只认 ``version`` / ``dataset_id`` / ``synthetic`` /
  ``description`` / ``cases``，``version`` 必须是 1；坏 JSON、未知字段、缺必需文件都抛
  ``ValueError``——评测数据坏了就应该停下来修，而不是产出一份看起来正常的报告；
* 返回的 ``totals`` 里 ``errors`` 是错误条目总数，``error_counts`` 是按错误码的计数。

``run_all`` 不写任何文件；需要落盘由调用方把返回值 ``json.dump`` 出去。
"""

from __future__ import annotations

import json
from pathlib import Path

from ..core.timeutil import iso_now
from .suites import (
    check_keys, check_object, run_conflicts, run_knowledge, run_normalization, run_scheduling,
)
from .taxonomy import TAXONOMY_VERSION

__all__ = ["default_fixtures_dir", "run_all", "validate_dataset"]

#: 报告版本；结构变了就加一。
REPORT_VERSION = 1

#: 基准文件与执行器的对应关系（顺序固定，报告里也按这个顺序）。
_SUITES = (
    ("normalization", "normalization.json", run_normalization),
    ("conflicts", "conflicts.json", run_conflicts),
    ("knowledge", "knowledge.json", run_knowledge),
    ("scheduling", "scheduling.json", run_scheduling),
)

#: 前三套必须存在；scheduling 可选。
_REQUIRED_FILES = ("normalization.json", "conflicts.json", "knowledge.json")

#: 基准文件顶层允许的字段。
_DATASET_KEYS = ("version", "dataset_id", "synthetic", "description", "cases")


def default_fixtures_dir() -> Path:
    """仓库里的默认基准目录（``src/planner_core/evaluation`` 往上第四层）。"""
    return Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "planner_core"


def _read_json(path: Path) -> dict:
    """读 UTF-8 JSON；读不到或解析失败都转成带文件名的 ``ValueError``。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"读不到基准文件 {path.name}：{exc}") from None
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path.name} 不是 UTF-8 编码：{exc}") from None
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{path.name} 不是合法的 JSON：{exc}") from None


def validate_dataset(data, name: str) -> dict:
    """校验基准文件的顶层结构（纯内存，方便直接测坏数据）。"""
    data = check_object(data, name)
    check_keys(data, _DATASET_KEYS, name)
    version = data.get("version")
    if version != 1:
        raise ValueError(f"{name} 的 version 必须是 1，收到 {version!r}。")
    dataset_id = data.get("dataset_id")
    if dataset_id is not None and (not isinstance(dataset_id, str) or not dataset_id.strip()):
        raise ValueError(f"{name} 的 dataset_id 必须是非空字符串。")
    synthetic = data.get("synthetic")
    if synthetic is not None and not isinstance(synthetic, bool):
        raise ValueError(f"{name} 的 synthetic 必须是布尔值。")
    cases = data.get("cases")
    if not isinstance(cases, list):
        raise ValueError(f"{name} 的 cases 必须是列表。")
    return data


def _dataset(path: Path) -> dict:
    """读并校验基准文件的顶层结构。"""
    return validate_dataset(_read_json(path), path.name)


def _skipped_suite(name: str, filename: str) -> dict:
    """缺可选基准文件时的占位结果；其余字段与普通结果同形，便于统一处理。"""
    reason = f"没有找到 {filename}，本次跳过 {name} 基准（其余三套照常评测）。"
    return {
        "suite": name,
        "case_count": 0,
        "passed": 0,
        "failed": 0,
        "metrics": {},
        "error_counts": {},
        "errors": [],
        "cases": [],
        "skipped": reason,
    }


def run_all(fixtures_dir=None) -> dict:
    """读取基准文件、跑完四套基准，返回汇总报告（不写盘）。

    缺 ``scheduling.json`` 时该套结果带 ``skipped`` 原因；缺前三套之一、坏 JSON、
    未知字段、字段类型不对都抛 ``ValueError``。
    """
    if fixtures_dir is None:
        root = default_fixtures_dir()
    else:
        try:
            root = Path(fixtures_dir)
        except TypeError:
            raise ValueError("fixtures_dir 必须是路径或 None。") from None
    if not root.is_dir():
        raise ValueError(f"基准目录不存在：{root}")

    suites: list[dict] = []
    for name, filename, runner in _SUITES:
        path = root / filename
        if not path.is_file():
            if filename in _REQUIRED_FILES:
                raise ValueError(f"缺少必需的基准文件：{path.name}（目录 {root}）。")
            suites.append(_skipped_suite(name, filename))
            continue
        data = _dataset(path)
        suites.append(runner(data["cases"]))

    counts: dict[str, int] = {}
    for suite in suites:
        for code, value in suite["error_counts"].items():
            counts[code] = counts.get(code, 0) + value
    totals = {
        "cases": sum(suite["case_count"] for suite in suites),
        "passed": sum(suite["passed"] for suite in suites),
        "failed": sum(suite["failed"] for suite in suites),
        "errors": sum(len(suite["errors"]) for suite in suites),
        "error_counts": dict(sorted(counts.items())),
    }
    return {
        "version": REPORT_VERSION,
        "generated_at": iso_now(),
        "suites": suites,
        "totals": totals,
        "taxonomy_version": TAXONOMY_VERSION,
    }
