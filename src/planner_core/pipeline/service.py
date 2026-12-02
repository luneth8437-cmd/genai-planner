"""闭环编排：归一化 → 冲突 → 画像 → 复习预算 → 约束排程 → 再查冲突。

这是五个功能子包唯一互相「见面」的地方：
* 子包之间不 import 彼此，只有 ``pipeline`` 知道调用顺序；
* 输入优先读真实 Planner 数据（检查记录、安排基线、进度），没有真实数据时退回演示场景；
* 网页 GET 只计算、不写盘；需要落盘由 CLI 的 ``--out`` 显式指定。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from ..adapters import legacy
from ..conflicts import detect as detect_conflicts
from ..core.config import ConflictConfig, KnowledgeConfig, NormalizationConfig, SchedulingConfig
from ..core.model import CanonicalTask, Evidence
from ..core.timeutil import digest, iso_now, local_naive, parse_date, week_start_of
from ..knowledge import build_profile, review_plan
from ..normalization import align, summarize
from ..scheduling import solve as solve_plan
from .demo import COURSES, demo_data

PRIORITY_BY_TYPE = {
    "exam": 5, "practice_exam": 5, "registration": 5, "withdrawal": 5, "project": 4,
    "assignment": 4, "quiz": 4, "exercise": 3, "tutorial": 3, "lecture": 2, "reading": 2,
    "review": 3, "notice": 2, "schedule": 2, "grade": 2,
}


@dataclass
class PipelineConfig:
    normalization: NormalizationConfig | None = None
    conflicts: ConflictConfig | None = None
    knowledge: KnowledgeConfig | None = None
    scheduling: SchedulingConfig | None = None
    demo_when_empty: bool = True
    lookahead_days: int = 14
    engine: str = "auto"

    def __post_init__(self) -> None:
        self.normalization = self.normalization or NormalizationConfig()
        self.conflicts = self.conflicts or ConflictConfig()
        self.knowledge = self.knowledge or KnowledgeConfig()
        self.scheduling = self.scheduling or SchedulingConfig()


def _priority(task: CanonicalTask, today, week_start: str) -> int:
    base = PRIORITY_BY_TYPE.get(task.task_type, 3)
    deadline = task.deadline_at()
    if deadline is None:
        return max(1, base - 2 if task.task_type in ("reading", "notice") else base - 1)
    days = (deadline.date() - today).days
    if days <= 0:
        base += 1
    elif days <= 2:
        base += 1
    elif days > 7:
        base -= 1
    return max(1, min(5, base))


def _select_tasks(tasks: list[CanonicalTask], *, week_start: str, today, lookahead_days: int):
    end = parse_date(week_start) + timedelta(days=7 + lookahead_days)
    selected = []
    for task in tasks:
        if task.completed is True or task.cancelled is True:
            continue
        if task.due_at is None and task.due_date is None:
            selected.append(task)
            continue
        deadline = task.deadline_at()
        if deadline is None or deadline.date() <= end:
            selected.append(task)
    for task in selected:
        task.priority = _priority(task, today, week_start)
    return selected


def _exam_weights(tasks: list[CanonicalTask], today) -> dict[str, float]:
    weights = {}
    for task in tasks:
        if task.task_type != "exam":
            continue
        deadline = task.deadline_at()
        if deadline is None:
            continue
        days = (deadline.date() - today).days
        if days < 0 or days > 21:
            continue
        weight = 1.0 if days <= 7 else 0.8 if days <= 14 else 0.6
        weights[task.course_key or "未分类"] = max(weights.get(task.course_key or "未分类", 0), weight)
    return weights


def _review_tasks(allocations, tasks: list[CanonicalTask], today) -> list[CanonicalTask]:
    existing = {task.task_id for task in tasks}
    result = []
    for row in allocations:
        task_id = "rv-" + digest([row.course_key, row.title])
        if task_id in existing:
            continue
        exam = next((task for task in tasks if task.task_type == "exam"
                     and (task.course_key or "未分类") == row.course_key
                     and task.deadline_at() and (task.deadline_at().date() - today).days >= 0), None)
        review_due = None
        if exam is not None:
            deadline = exam.deadline_at()
            # 复习要在考试之前完成；凌晨考试时不能把复习也排到凌晨。
            review_due = (deadline - timedelta(days=1)).replace(hour=23, minute=59)
        # ReviewAllocation 里 1 = 最该复习；核心排程器里 5 = 最高优先级，这里换算。
        result.append(CanonicalTask(
            task_id=task_id, title=f"Review {row.title}", course_key=row.course_key,
            course=exam.course if exam else None, task_type="review",
            due_at=review_due.isoformat(timespec="minutes") if review_due else None,
            due_date=review_due.date().isoformat() if review_due else None,
            due_precision="datetime" if review_due else None,
            priority=max(1, 6 - row.priority), duration_min=row.minutes, confidence=0.8,
            evidence=[Evidence(source="planner_core.knowledge", confidence=0.8,
                               confirmed_by="official")],
        ))
    return result


def _task_summary(plan) -> dict:
    by_task = {}
    for item in plan.items:
        by_task.setdefault(item.task_id, []).append(item)
    on_time = late = 0
    for task_id, chunks in by_task.items():
        deadline = next((chunk.deadline for chunk in chunks if chunk.deadline), None)
        end = max(chunk.end for chunk in chunks)
        if not deadline:
            on_time += 1
            continue
        if end <= _deadline_minutes(plan.week_start, deadline):
            on_time += 1
        else:
            late += 1
    return {"scheduled_tasks": len(by_task), "on_time": on_time, "late": late,
            "dropped": len(plan.dropped), "scheduled_minutes": sum(item.minutes for item in plan.items)}


def _deadline_minutes(week_start: str, deadline: str) -> int:
    base = datetime.combine(parse_date(week_start), datetime.min.time())
    moment = local_naive(deadline)
    return int(round((moment - base).total_seconds() / 60))


class PlannerPipeline:
    """把五个模块串成一条可重复运行的流水线。"""

    def __init__(self, root=None, *, planner_dir=None, map_path=None, config: PipelineConfig | None = None):
        self.config = config or PipelineConfig()
        self.map_path = map_path
        self.root = Path(root) if root is not None else Path(__file__).resolve().parents[4]
        self.planner_dir = Path(planner_dir) if planner_dir is not None else self.root / "Planner"

    # ------------------------------------------------------------ 输入
    def _live_inputs(self, today: datetime, week: str) -> dict:
        warnings = []
        observations, commitments, events = [], [], []
        if self.planner_dir.is_dir():
            try:
                observations = legacy.legacy_observations(self.planner_dir, map_path=self.map_path)
            except Exception as exc:
                warnings.append(f"Could not read the check records ({type(exc).__name__}). Showing demo data.")
            try:
                commitments = legacy.read_timetable(self.planner_dir, week_start=week)
            except Exception as exc:
                warnings.append(f"Could not read the baseline timetable ({type(exc).__name__}).")
            try:
                events = legacy.progress_events(self.planner_dir)
            except Exception as exc:
                warnings.append(f"Could not read the progress records ({type(exc).__name__}).")
        else:
            warnings.append("The Planner folder is missing. Showing demo data.")
        return {"observations": observations, "commitments": commitments,
                "events": events, "warnings": warnings}

    # ------------------------------------------------------------ 主流程
    def run(self, *, week_start: str | None = None, today: datetime | None = None,
            mode: str = "auto") -> dict:
        if mode not in ("auto", "live", "demo"):
            raise ValueError("mode 只能是 auto / live / demo。")
        now = today or datetime.now()
        week = week_start_of(week_start or now.date()).isoformat()
        warnings: list[str] = []
        demo = False
        sources = {"observations": 0, "commitments": 0, "events": 0}

        if mode == "demo":
            demo = True
            data = demo_data(week_start=week, now=now)
        else:
            data = self._live_inputs(now, week)
            warnings.extend(data["warnings"])
            demo = False
            if not data["observations"] and mode == "auto" and self.config.demo_when_empty:
                demo = True
                data = demo_data(week_start=week, now=now)
                warnings.append("No check records found. Showing a sample weekly schedule.")

        observations = data.get("observations") or []
        commitments = list(data.get("commitments") or [])
        events = list(data.get("events") or [])
        courses = dict(data.get("courses") or (COURSES if demo else {}))
        sources.update(observations=len(observations), commitments=len(commitments), events=len(events))

        all_tasks = align(observations, self.config.normalization, now=now)
        normalization = summarize(observations, all_tasks)
        selected = _select_tasks(all_tasks, week_start=week, today=now.date(),
                                 lookahead_days=self.config.lookahead_days)
        held = [task for task in selected if task.requires_review]
        # 考试本身是「事件」不是「学习任务」：只作为截止/复习依据，不占学习时长。
        schedulable = [task for task in selected
                       if not task.requires_review and task.task_type != "exam"]

        profile = build_profile(events, courses=courses, config=self.config.knowledge, now=now)
        exam_weights = _exam_weights(selected, now.date())
        # 没有考试的课程权重设为 0，复习预算只分给最近要考的课；否则 180 分钟会被摊薄。
        weight_table = {row.get("course_key"): 0.0 for row in profile.get("courses", [])}
        weight_table.update(exam_weights)
        allocations = review_plan(profile, exam_weights=weight_table,
                                  config=self.config.knowledge, now=now) if exam_weights else []
        allocations = [row for row in allocations if row.course_key in exam_weights]
        reviews = _review_tasks(allocations, selected, now.date()) if allocations else []

        plan = solve_plan(schedulable + reviews, commitments, self.config.scheduling,
                          week_start=week, engine=self.config.engine)
        report = detect_conflicts(
            selected + reviews, plan=plan, commitments=commitments,
            config=self.config.conflicts, week_start=week, now=now,
            commute_minutes=legacy.read_commute(self.planner_dir) if self.planner_dir.is_dir() else None,
        )

        legacy_conflicts = None
        if not demo and self.planner_dir.is_dir():
            legacy_conflicts = legacy.legacy_conflict_report(self.planner_dir)
        task_summary = _task_summary(plan)
        summary = {
            **task_summary,
            "held_tasks": len(held),
            "blocking": report["summary"]["blocking"],
            "warnings": report["summary"]["warning"],
            "review": report["summary"]["review"],
            "headline": (f"Scheduled {task_summary['scheduled_tasks']} tasks"
                         f" ({task_summary['scheduled_minutes'] / 60:.1f} h), "
                         f"{task_summary['dropped']} unscheduled"
                         + (f", {len(held)} awaiting confirmation" if held else "")
                         + f". {report['summary']['blocking']} blocking, "
                         f"{report['summary']['warning']} warnings, "
                         f"{report['summary']['review']} to review."),
        }
        return {
            "version": 1, "mode": "demo" if demo else "live",
            "generated_at": iso_now(), "week_start": week,
            "today": now.date().isoformat(),
            "sources": sources, "warnings": warnings,
            "commitments": [item.to_dict() for item in commitments],
            "normalization": normalization,
            "tasks": [task.to_dict() for task in selected + reviews],
            "held_tasks": [task.to_dict() for task in held],
            "profile": profile,
            "review_plan": [row.to_dict() for row in allocations],
            "plan": plan.to_dict(self.config.scheduling.slot_minutes),
            "conflicts": report,
            "legacy_conflicts": legacy_conflicts,
            "summary": summary,
        }

    def demo(self, *, week_start: str | None = None) -> dict:
        return self.run(week_start=week_start, mode="demo")
