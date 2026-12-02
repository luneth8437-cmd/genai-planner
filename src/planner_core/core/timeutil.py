"""时间与周视图工具：统一用「从周一 00:00 起的分钟数」做内部坐标。

整个包只依赖标准库。日期时间在边界处统一成柏林本地时间（naive），
内部排程用整数分钟，网页和报告再转回 ``YYYY-MM-DD HH:MM``。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, time, timedelta, timezone

MINUTES_PER_DAY = 24 * 60
DAYS_PER_WEEK = 7
WEEKDAY_LABELS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
WEEKDAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CLOCK_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

try:  # Windows 上的 Python 3.12 一般自带 tzdata；没有就退回中欧时间近似。
    from zoneinfo import ZoneInfo

    BERLIN = ZoneInfo("Europe/Berlin")
except Exception:  # pragma: no cover - 只有缺少 tzdata 的平台会走到
    BERLIN = None


def _last_sunday(year: int, month: int) -> date:
    day = date(year, month, 31) if month == 3 else date(year, month, 31)
    return day - timedelta(days=(day.weekday() + 1) % 7)


def _fallback_berlin_offset(moment: datetime) -> timezone:
    """没有 zoneinfo 时按欧盟夏令时规则近似（3 月最后一个周日 01:00 UTC 起）。"""
    year = moment.year
    start = datetime.combine(_last_sunday(year, 3), time(1, 0), tzinfo=timezone.utc)
    end = datetime.combine(_last_sunday(year, 10), time(1, 0), tzinfo=timezone.utc)
    aware = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return timezone(timedelta(hours=2 if start <= aware < end else 1))


def berlin_now(now: datetime | None = None) -> datetime:
    """当前（或给定时刻）的柏林本地时间。"""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    if BERLIN is not None:
        return moment.astimezone(BERLIN)
    return moment.astimezone(_fallback_berlin_offset(moment))


def parse_date(value) -> date:
    if isinstance(value, datetime):
        return berlin_now(value).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        raise ValueError(f"日期需要 YYYY-MM-DD，收到 {value!r}。")
    return date.fromisoformat(value)


def local_naive(value) -> datetime:
    """把 ISO 日期/时间或 date 统一成柏林本地 naive datetime。"""
    if isinstance(value, datetime):
        return berlin_now(value).replace(tzinfo=None)
    if isinstance(value, date):
        return datetime.combine(value, time(0, 0))
    if not isinstance(value, str) or not value.strip():
        raise ValueError("时间不能为空。")
    text = value.strip()
    if DATE_RE.fullmatch(text):
        return datetime.combine(date.fromisoformat(text), time(0, 0))
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"无法解析时间：{value!r}。") from exc
    return berlin_now(parsed).replace(tzinfo=None) if parsed.tzinfo else parsed


def clock_minutes(value: str) -> int:
    """``HH:MM`` → 当天分钟数。"""
    if not isinstance(value, str) or not CLOCK_RE.fullmatch(value):
        raise ValueError(f"时间需要 HH:MM，收到 {value!r}。")
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


def minutes_clock(minutes: int) -> str:
    """当天分钟数 → ``HH:MM``（允许超过 24h，便于周内绝对坐标）。"""
    if not isinstance(minutes, int) or isinstance(minutes, bool):
        raise ValueError("分钟数需要整数。")
    minutes = max(0, minutes)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def week_start_of(day: date | str | datetime) -> date:
    """返回所在周的周一。"""
    current = parse_date(day)
    return current - timedelta(days=current.weekday())


def weekday_index(day: date | str) -> int:
    return parse_date(day).weekday()


def week_minutes(day: date | str, clock: str) -> int:
    """某天某时刻在周视图里的绝对分钟数。"""
    return weekday_index(day) * MINUTES_PER_DAY + clock_minutes(clock)


def day_hhmm(absolute_minutes: int) -> tuple[int, str]:
    """周内绝对分钟数 → (星期几 0-6, HH:MM)。"""
    day = absolute_minutes // MINUTES_PER_DAY
    return day, minutes_clock(absolute_minutes % MINUTES_PER_DAY)


def span(start: str, end: str) -> int:
    """同一时刻格式的两个时间点相差的分钟数，结束早于开始时视为跨午夜。"""
    delta = clock_minutes(end) - clock_minutes(start)
    return delta + MINUTES_PER_DAY if delta <= 0 else delta


def overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    """半开区间重叠判定。"""
    return a_start < b_end and b_start < a_end


def digest(parts) -> str:
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def iso_now() -> str:
    return berlin_now().isoformat(timespec="seconds")
