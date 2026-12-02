"""网页「智能排程」页的本地后端：只计算，不写任何文件。

前端 GET ``/api/smart-plan?week=YYYY-MM-DD&mode=auto``，这里把 planner_core 的闭环报告原样返回。
读取的是本地 Planner 文件（检查记录、安排基线、进度），没有真实记录时由 pipeline 退回演示场景。
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from pathlib import Path

from planner_core.pipeline import PlannerPipeline, PipelineConfig

_WEEK = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class SmartPlanError(ValueError):
    """输入或状态有问题，网页会转成可读的 400。"""


def _week(value: str | None, today: date) -> str:
    if value is None:
        day = today
    elif isinstance(value, str) and _WEEK.fullmatch(value):
        try:
            day = date.fromisoformat(value)
        except ValueError:
            raise SmartPlanError("Enter a valid calendar date.") from None
    else:
        raise SmartPlanError("week must use YYYY-MM-DD.")
    return (day - timedelta(days=day.weekday())).isoformat()


def build(planner_dir, *, week: str | None = None, mode: str = "auto",
          today: date | None = None, map_path=None) -> dict:
    if mode not in ("auto", "live", "demo"):
        raise SmartPlanError("mode must be auto, live, or demo.")
    planner_dir = Path(planner_dir)
    week_start = _week(week, today or date.today())
    pipeline = PlannerPipeline(planner_dir.parent, planner_dir=planner_dir, map_path=map_path,
                               config=PipelineConfig())
    try:
        # 演示数据的日期相对目标周生成，所以把「现在」也放到那一周，避免出现未来事件。
        moment = (datetime.combine(date.fromisoformat(week_start), time(12, 0))
                  if mode == "demo" else None)
        report = pipeline.run(week_start=week_start, today=moment, mode=mode)
    except SmartPlanError:
        raise
    except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
        # 不把文件内容或个人信息带进网页错误；类型足够定位问题。
        raise SmartPlanError(f"Smart Plan could not compute a schedule ({type(exc).__name__}). Check the Planner files.") from None
    report["today"] = (today or date.today()).isoformat()
    report["week_end"] = (date.fromisoformat(report["week_start"]) + timedelta(days=6)).isoformat()
    return report
