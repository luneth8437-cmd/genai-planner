"""演示数据：一份完整的「重复来源 + 冲突 + 薄弱知识点」场景。

用于网页在没有真实检查记录时展示闭环，也用于评测和 pre 演示。
所有日期相对本周生成，不读取任何个人数据。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from ..core.model import Commitment, Observation
from ..core.timeutil import parse_date

COURSES = {
    "INHN0002": "Fundamentals of Programming",
    "INHN0003": "Fundamentals of Discrete Structures",
    "INHN0004": "Fundamentals of Databases",
    "INHN0005": "Foundations of Generative AI",
    "MA0901": "Mathematics for Informatics",
}


def _day(week_start: str, offset: int) -> str:
    return (parse_date(week_start) + timedelta(days=offset)).isoformat()


def _at(week_start: str, offset: int, clock: str) -> str:
    return f"{_day(week_start, offset)}T{clock}:00+01:00"


def demo_data(*, week_start: str, now: datetime | None = None) -> dict:
    """返回 observations / commitments / events / courses。"""
    week_start = parse_date(week_start).isoformat()
    published = (parse_date(week_start) - timedelta(days=9)).isoformat() + "T09:00:00+01:00"
    observations = [
        # 同一份 FOP 作业：Moodle 是官方时间，邮件里多了一天 → 应合并并标冲突
        Observation(source="moodle:assign-3312", source_id="3312",
                    title="Assignment 3: Graph search and BFS",
                    course_key="INHN0002", course=COURSES["INHN0002"], semester="2026WS",
                    task_type="assignment", task_number=3, due_at=_at(week_start, 4, "23:59"),
                    due_precision="datetime", published_at=published, confirmed_by="official",
                    url="https://www.moodle.tum.de/mod/assign/view.php?id=3312"),
        Observation(source="artemis:exercise-771", source_id="771",
                    title="Exercise 3 – Graph search",
                    course_key="INHN0002", course=COURSES["INHN0002"], semester="2026WS",
                    task_type="exercise", task_number=3, due_date=_day(week_start, 4),
                    due_precision="date", published_at=published, confirmed_by="official",
                    url="https://artemis.tum.de/courses/585/exercises/771"),
        Observation(source="gmail:watch-20261123", source_id="20261123",
                    title="BFS assignment deadline moved?",
                    course_key="INHN0002", course=COURSES["INHN0002"], semester="2026WS",
                    task_type="assignment", task_number=3, due_at=_at(week_start, 5, "23:59"),
                    due_precision="datetime", published_at=_at(week_start, -3, "18:20"),
                    confirmed_by="tutor", quote="small correction: due Saturday"),

        # 离散结构习题：两个官方来源，日期一致，只保留一条
        Observation(source="moodle:assign-4102", source_id="4102",
                    title="Übungsblatt 4: Graphs and trees",
                    course_key="INHN0003", course=COURSES["INHN0003"], semester="2026WS",
                    task_type="exercise", task_number=4, due_at=_at(week_start, 2, "23:59"),
                    due_precision="datetime", published_at=published, confirmed_by="official",
                    url="https://www.moodle.tum.de/mod/assign/view.php?id=4102"),
        Observation(source="moodle:forum-9901", source_id="9901",
                    title="Exercise sheet 4 – graphs and trees",
                    course_key="INHN0003", course=COURSES["INHN0003"], semester="2026WS",
                    task_type="exercise", task_number=4, due_at=_at(week_start, 2, "23:59"),
                    due_precision="datetime", published_at=_at(week_start, -5, "11:00"),
                    confirmed_by="tutor"),

        # 数据库项目：Moodle 只有日期，邮件给了具体时间；日期一致
        Observation(source="moodle:assign-5220", source_id="5220",
                    title="Project proposal: database design",
                    course_key="INHN0004", course=COURSES["INHN0004"], semester="2026WS",
                    task_type="project", due_date=_day(week_start, 6), due_precision="date",
                    published_at=published, confirmed_by="official",
                    url="https://www.moodle.tum.de/mod/assign/view.php?id=5220"),
        Observation(source="outlook:watch-88", source_id="88",
                    title="DB project proposal submission",
                    course_key="INHN0004", course=COURSES["INHN0004"], semester="2026WS",
                    task_type="project", due_at=_at(week_start, 6, "23:59"),
                    due_precision="datetime", published_at=_at(week_start, -2, "08:10"),
                    confirmed_by="professor"),

        # 生成式 AI 小测：同一天，不同表述
        Observation(source="moodle:quiz-6104", source_id="6104",
                    title="Quiz 2: attention and transformers",
                    course_key="INHN0005", course=COURSES["INHN0005"], semester="2026WS",
                    task_type="quiz", task_number=2, due_at=_at(week_start, 3, "18:00"),
                    due_precision="datetime", published_at=published, confirmed_by="official"),
        Observation(source="tumonline:calendar-4411", source_id="4411",
                    title="GenAI Quiz 2",
                    course_key="INHN0005", course=COURSES["INHN0005"], semester="2026WS",
                    task_type="quiz", task_number=2, due_at=_at(week_start, 3, "18:00"),
                    due_precision="datetime", published_at=_at(week_start, -6, "12:00"),
                    confirmed_by="official"),

        # 数学作业：已过期，用来演示欠账和顺延建议
        Observation(source="moodle:assign-7301", source_id="7301",
                    title="Problem set 6: limits and continuity",
                    course_key="MA0901", course=COURSES["MA0901"], semester="2026WS",
                    task_type="exercise", task_number=6, due_at=_at(week_start, -1, "08:00"),
                    due_precision="datetime", published_at=published, confirmed_by="official"),

        # 凌晨三点的考试：冲突引擎应判定「时间可疑」
        Observation(source="moodle:exam-8801", source_id="8801",
                    title="Discrete Structures midterm exam",
                    course_key="INHN0003", course=COURSES["INHN0003"], semester="2026WS",
                    task_type="exam", due_at=_at(week_start, 9, "03:00"),
                    due_precision="datetime", published_at=published, confirmed_by="official",
                    location="MI HS 1"),

        # 只有邮件、没有课程：归一化要求人工确认，不硬猜
        Observation(source="gmail:watch-20261128", source_id="20261128",
                    title="Guest lecture report: AI in manufacturing",
                    task_type="assignment", due_at=_at(week_start, 3, "23:59"),
                    due_precision="datetime", published_at=_at(week_start, -1, "16:40"),
                    confirmed_by="student", quote="please hand in a one-page report"),

        # 没有截止时间的阅读任务
        Observation(source="moodle:page-5501", source_id="5501",
                    title="Reading: evaluation of generative models",
                    course_key="INHN0005", course=COURSES["INHN0005"], semester="2026WS",
                    task_type="reading", published_at=published, confirmed_by="official"),
    ]

    commitments = [
        Commitment(id="fop-lecture", title="FOP lecture", course_key="INHN0002",
                   date=_day(week_start, 0), start="08:00", end="10:00", location="MI HS 1"),
        Commitment(id="ds-lecture", title="Discrete Structures lecture", course_key="INHN0003",
                   date=_day(week_start, 1), start="10:00", end="12:00", location="MI HS 2"),
        Commitment(id="db-lecture", title="Databases lecture", course_key="INHN0004",
                   date=_day(week_start, 2), start="14:00", end="16:00", location="MI HS 3"),
        Commitment(id="genai-lecture", title="Generative AI lecture", course_key="INHN0005",
                   date=_day(week_start, 3), start="09:00", end="11:00", location="MI HS 1"),
        Commitment(id="ds-tutorial", title="Discrete Structures tutorial", course_key="INHN0003",
                   date=_day(week_start, 4), start="12:00", end="14:00", location="MI HS 4"),
        Commitment(id="fop-tutorial", title="FOP tutorial", course_key="INHN0002",
                   date=_day(week_start, 2), start="08:00", end="10:00", location="MI HS 2"),
    ]

    events = _knowledge_events(week_start)
    return {"observations": observations, "commitments": commitments,
            "events": events, "courses": dict(COURSES)}


def _event(course, topic, kind, value, at, weight=1.0, source="demo:quiz"):
    from ..knowledge.profile import KnowledgeEvent
    return KnowledgeEvent(course_key=course, topic=topic, kind=kind, value=value,
                          weight=weight, at=at, source=source)


def _knowledge_events(week_start: str) -> list:
    """三周的练习记录：FOP 递归弱、DB 范式弱、GenAI 注意力中等、数学极限较强。"""
    base = parse_date(week_start)
    rows = []

    def day(offset: int, clock: str = "20:00") -> str:
        return f"{(base + timedelta(days=offset)).isoformat()}T{clock}:00+01:00"

    fop = [0.6, 0.4, 0.3, 0.2, 0.3, 0.1]
    for index, value in enumerate(fop):
        rows.append(_event("INHN0002", "recursion", "quiz", value, day(-21 + index * 3)))
    for index, value in enumerate([0.8, 0.9, 0.9]):
        rows.append(_event("INHN0002", "arrays", "quiz", value, day(-18 + index * 5)))
    rows.append(_event("INHN0002", "recursion", "understanding", 0.5, day(-2)))
    rows.append(_event("INHN0002", "arrays", "understanding", 1.0, day(-3)))

    for index, value in enumerate([0.7, 0.8, 0.7]):
        rows.append(_event("INHN0003", "graphs", "quiz", value, day(-17 + index * 6)))
    for index, value in enumerate([0.9, 0.8, 0.9]):
        rows.append(_event("INHN0003", "proofs", "quiz", value, day(-16 + index * 6)))

    for index, value in enumerate([0.8, 0.6, 0.5, 0.6]):
        rows.append(_event("INHN0004", "normalization", "quiz", value, day(-20 + index * 4)))
    for index, value in enumerate([0.9, 1.0, 0.9]):
        rows.append(_event("INHN0004", "SQL joins", "quiz", value, day(-19 + index * 5)))

    for index, value in enumerate([0.6, 0.7, 0.6, 0.7]):
        rows.append(_event("INHN0005", "attention", "quiz", value, day(-15 + index * 4)))
    for index, value in enumerate([0.8, 0.7, 0.8]):
        rows.append(_event("INHN0005", "evaluation", "quiz", value, day(-14 + index * 5)))

    for index, value in enumerate([0.9, 0.9, 1.0, 0.9]):
        rows.append(_event("MA0901", "limits", "quiz", value, day(-18 + index * 4)))
    rows.append(_event("MA0901", "limits", "understanding", 1.0, day(-4)))
    return rows
