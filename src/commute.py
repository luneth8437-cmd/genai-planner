"""跨地点通勤时间参考表：离线静态数据，纯查表，不联网、不调用地图服务、不含密钥。

数值由使用者在路线规划工具里分别查「步行」「骑车」后人工录入（参考值可取自
Google Maps 网页版等），本模块只读取本地 JSON 做确定性查询。

刻意的设计边界：
  * 不渲染地图、不加载地图瓦片、不调用任何地图 API —— 那属于另一个需要单独
    讨论地图数据源合规性的问题；这里只是一份「地点对 → 分钟数」的参考表。
  * 未收录的地点对不猜数字，退回 fallback_minutes 并标记 estimated=True，
    让调用方（R2）知道这是估算值，不能据此下阻断结论。
  * 同一地点、缺失地点、未知地点对都不会抛异常到用户面前。

    python -I -B tests/test_commute.py
"""
from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import planner

MODES = ("walk", "bike")
MODE_LABELS = {"walk": "Walk", "bike": "Bike"}
COMMUTE_FILE = "通勤时间.json"
MAX_MINUTES = 240
DEFAULT_FALLBACK = 20
DEFAULT_BUFFER = 3
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class CommuteError(planner.PlanError):
    """通勤参考表格式有问题；网页接口会转成可读的 400。"""


def pair_key(a, b):
    """地点对无序：A→B 与 B→A 共用一条记录。"""
    return "|".join(sorted((a, b)))


def _safe(data):
    try:
        planner.assert_safe_data(data)
    except planner.PlanError as exc:
        raise CommuteError(str(exc)) from None


def _minutes(value, what, lo=0, hi=MAX_MINUTES):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or int(value) != value or not lo <= value <= hi):
        raise CommuteError(f"{what} must be a whole number of minutes from {lo} to {hi}.")
    return int(value)


def _date(value, what):
    if value is None:
        return None
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise CommuteError(f"{what} must use YYYY-MM-DD.")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise CommuteError(f"{what} is not a valid date.") from exc
    return value


def legacy_table(buffer_minutes):
    """没有配置通勤表时的兼容形态：固定缓冲、无步行/骑车区分、一律标记估算。"""
    return {"version": 1, "legacy": True,
            "source": f"未配置 {COMMUTE_FILE}，使用固定 {buffer_minutes} 分钟缓冲",
            "measured_at": None, "default_mode": "walk",
            "fallback_minutes": int(buffer_minutes), "safety_buffer_minutes": 0,
            "locations": {}, "aliases": {}, "matrix": {}}


def normalize(data):
    """校验并把原始 JSON 归一成内部表；任何可疑内容直接拒绝。"""
    if not isinstance(data, dict):
        raise CommuteError("The travel-time table must be an object.")
    _safe(data)
    locations, matrix = data.get("locations"), data.get("matrix")
    if not isinstance(locations, dict) or not isinstance(matrix, dict):
        raise CommuteError(f"{COMMUTE_FILE} must include locations and matrix.")
    if not locations:
        raise CommuteError("locations must contain at least one place.")
    aliases = data.get("aliases") or {}
    if not isinstance(aliases, dict):
        raise CommuteError("aliases must be an object.")
    fallback = _minutes(data.get("fallback_minutes", DEFAULT_FALLBACK),
                        "fallback_minutes", 1)
    buffer = _minutes(data.get("safety_buffer_minutes", DEFAULT_BUFFER),
                      "safety_buffer_minutes", 0, 60)
    mode = data.get("default_mode", "walk")
    if mode not in MODES:
        raise CommuteError("default_mode must be walk or bike.")
    measured_at = _date(data.get("measured_at"), "measured_at")
    norm_locations = {}
    for key, value in locations.items():
        if not isinstance(key, str) or not key.strip() or "|" in key:
            raise CommuteError("Enter a place name without the | character.")
        norm_locations[key] = dict(value) if isinstance(value, dict) else {"name": str(value)}
    norm_aliases = {str(k): str(v) for k, v in aliases.items()}
    norm_matrix = {}
    for key, entry in matrix.items():
        if not isinstance(key, str) or key.count("|") != 1:
            raise CommuteError("Matrix keys must use the format 'place A|place B'.")
        a, b = key.split("|")
        if a not in norm_locations or b not in norm_locations:
            raise CommuteError(f"A place in route {key!r} is missing from locations.")
        if a == b:
            raise CommuteError("A route must connect two different locations.")
        if not isinstance(entry, dict):
            raise CommuteError("Each travel-time entry must be an object.")
        row = {m: _minutes(entry.get(m, fallback), f"{key}.{m}") for m in MODES}
        row["source"] = str(entry.get("source") or data.get("source") or "人工测量")
        row["measured_at"] = _date(entry.get("measured_at") or measured_at, "measured_at")
        norm_matrix[pair_key(a, b)] = row
    return {"version": 1, "legacy": False,
            "source": str(data.get("source") or "人工测量（步行 / 骑车）"),
            "measured_at": measured_at, "default_mode": mode,
            "fallback_minutes": fallback, "safety_buffer_minutes": buffer,
            "locations": norm_locations, "aliases": norm_aliases,
            "matrix": norm_matrix}


def canonical(value, table):
    """去空白 + 顺着 aliases 归一到标准地点名；地点没写就返回 None。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise CommuteError("Place names must be strings.")
    name = value.strip()
    if not name:
        return None
    aliases, seen = table["aliases"], set()
    while name in aliases and name not in seen:
        seen.add(name)
        name = str(aliases[name]).strip()
    return name


def lookup(table, a, b):
    """两地之间的通勤信息；绝不抛「查不到」异常，只把不确定标出来。"""
    ca, cb = canonical(a, table), canonical(b, table)
    if ca is not None and cb is not None and ca == cb:
        return {"from": ca, "to": cb, "same": True, "walk": 0, "bike": 0,
                "buffer": 0, "estimated": False, "known": False,
                "source": "同一地点", "measured_at": None}
    fallback, buffer = table["fallback_minutes"], table["safety_buffer_minutes"]
    if ca is None or cb is None:
        return {"from": ca, "to": cb, "same": False, "walk": fallback, "bike": fallback,
                "buffer": buffer, "estimated": True, "known": False,
                "source": "有地点未记录，使用保守估算", "measured_at": None}
    row = table["matrix"].get(pair_key(ca, cb))
    if row is None:
        return {"from": ca, "to": cb, "same": False, "walk": fallback, "bike": fallback,
                "buffer": buffer, "estimated": True, "known": False,
                "source": f"未收录该地点对，暂用保守估算 {fallback} 分钟", "measured_at": None}
    return {"from": ca, "to": cb, "same": False, "walk": row["walk"], "bike": row["bike"],
            "buffer": buffer, "estimated": False, "known": True,
            "source": row["source"], "measured_at": row["measured_at"]}


def commute_minutes(table, a, b, mode="walk"):
    """对外主函数：含安全余量的通勤分钟数；同一地点为 0。"""
    if mode not in MODES:
        raise CommuteError(f"mode must be one of {MODES}.")
    info = lookup(table, a, b)
    return 0 if info["same"] else info[mode] + info["buffer"]


def rows(table):
    """给网页用的扁平表；估算值不进表（表里只放实测的地点对）。"""
    out = []
    for key, row in sorted(table["matrix"].items()):
        a, b = key.split("|", 1)
        out.append({"from": a, "to": b, "walk": row["walk"], "bike": row["bike"],
                    "source": row["source"], "measured_at": row["measured_at"]})
    return out


def missing_pairs(table, locations):
    """列出还没测量的地点对，方便按清单去查路线规划。"""
    names = sorted({canonical(x, table) or str(x).strip() for x in locations if x})
    known = set(table["matrix"])
    return [{"from": a, "to": b} for i, a in enumerate(names) for b in names[i + 1:]
            if pair_key(a, b) not in known]
