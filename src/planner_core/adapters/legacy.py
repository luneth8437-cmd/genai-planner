"""复用仓库已有能力的适配层。

不复制 ``task_normalization`` / ``conflict_engine`` / ``commute`` 的逻辑，
只做「格式转换」：把它们的输出转成 planner_core 的模型，再把核心模型的报告转回去。
这样五个功能各归各的目录，旧模块和旧测试也不用动。
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from ..core.model import Commitment, Observation
from ..core.timeutil import parse_date


def _module(name: str):
    import importlib
    try:
        return importlib.import_module(name)
    except ImportError as exc:  # 只在 src/ 不在 sys.path 时发生
        raise RuntimeError(f"无法加载仓库模块 {name}，请从项目 src/ 运行。") from exc


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path.name} 无法读取。") from exc


def default_course_map(planner_dir) -> Path:
    return Path(planner_dir).parent / "课程对照表.md"


def legacy_observations(planner_dir, *, map_path=None, payload=None, rules=None) -> list[Observation]:
    """用 ``study_check.normalized_tasks`` 读出真实的检查记录，转成 Observation。"""
    study_check = _module("study_check")
    path = Path(map_path) if map_path else default_course_map(planner_dir)
    if not path.is_file():
        path = None
    data = study_check.normalized_tasks(Path(planner_dir), map_path=path, payload=payload, rules=rules)
    return [Observation.from_legacy(item) for item in data.get("items", [])]


def read_timetable(planner_dir, *, week_start: str) -> list[Commitment]:
    """把 ``安排基线.json`` 里按星期几重复的课表展开成本周的具体日期。"""
    conflict_engine = _module("conflict_engine")
    path = Path(planner_dir) / "安排基线.json"
    data = _read_json(path)
    if not isinstance(data, dict):
        return []
    semester_start = None
    semester = data.get("semester")
    if isinstance(semester, dict) and semester.get("start"):
        try:
            semester_start = parse_date(semester["start"])
        except ValueError:
            semester_start = None
    start = parse_date(week_start)
    result = []
    for raw in data.get("commitments") or []:
        try:
            item = conflict_engine.normalize_commitment(raw)
        except Exception:
            continue
        if item["type"] not in ("class", "exam", "study_block", "personal", "deadline"):
            continue
        for offset in range(7):
            day = start + timedelta(days=offset)
            if item["recurrence"] == "once":
                if item.get("date") != day.isoformat():
                    continue
            else:
                if item.get("weekday") != day.weekday():
                    continue
                weeks = item.get("weeks") or []
                if weeks and semester_start is not None:
                    index = (day - semester_start).days // 7 + 1
                    if index not in weeks:
                        continue
            result.append(Commitment(
                id=f"{item['id']}@{day.isoformat()}", title=item["title"], date=day.isoformat(),
                start=item["start"], end=item["end"], course_key=item.get("course_key"),
                location=item.get("location"), kind=item.get("type") or "class",
                source="安排基线.json",
            ))
    return sorted(result, key=lambda item: (item.date, item.start, item.id))


def read_commute(planner_dir) -> dict | None:
    """读通勤表；格式不对时返回 None，冲突引擎会自动退回固定缓冲。"""
    commute = _module("commute")
    path = Path(planner_dir) / "通勤时间.json"
    data = _read_json(path)
    if not isinstance(data, dict):
        return None
    try:
        return commute.normalize(data)
    except Exception:
        return None


def legacy_conflict_report(planner_dir) -> dict | None:
    """调课通知冲突（旧引擎）的报告；没有基线时返回 None。"""
    conflict_engine = _module("conflict_engine")
    if not (Path(planner_dir) / "安排基线.json").is_file():
        return None
    try:
        return conflict_engine.report(Path(planner_dir))
    except Exception:
        return None


def progress_events(planner_dir):
    """把 ``进度.json`` 里的完成度/自评转成知识追踪事件（延迟导入 knowledge）。"""
    from ..knowledge.profile import KnowledgeEvent

    planner = _module("planner")
    root = Path(planner_dir)
    try:
        progress = planner.load_progress(root)
    except Exception:
        return []
    events = []
    for day, entries in sorted((progress.get("days") or {}).items()):
        try:
            plan = planner.load_plan(root, day)
        except Exception:
            plan = None
        titles = {}
        if isinstance(plan, dict):
            for task in plan.get("tasks") or []:
                if isinstance(task, dict) and task.get("id"):
                    titles[task["id"]] = (task.get("title") or "", task.get("course_key") or task.get("course") or "")
        for task_id, entry in entries.items():
            if not isinstance(entry, dict):
                continue
            title, course = titles.get(task_id, (task_id, ""))
            state = entry.get("state")
            value = {"done": 1.0, "half": 0.5, "no": 0.0}.get(state)
            if value is not None:
                events.append(KnowledgeEvent(course_key=course or "未分类", topic=title or task_id,
                                             kind="task", value=value, weight=0.5,
                                             at=entry.get("at") or f"{day}T00:00:00",
                                             source="进度.json"))
            understanding = entry.get("understanding")
            if understanding:
                mapped = {"understood": 1.0, "hard": 0.5, "not_understood": 0.0}.get(understanding)
                if mapped is not None:
                    events.append(KnowledgeEvent(course_key=course or "未分类", topic=title or task_id,
                                                 kind="understanding", value=mapped,
                                                 weight=0.8, at=entry.get("at") or f"{day}T00:00:00",
                                                 source="进度.json"))
    return events
