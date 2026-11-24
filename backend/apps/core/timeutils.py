from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def local_datetime(day: date, at: time, tz_name: str) -> datetime:
    """Aware datetime for a wall-clock time at a site (DST-safe via zoneinfo)."""
    return datetime.combine(day, at, tzinfo=ZoneInfo(tz_name))


def duration_minutes(start: datetime, end: datetime) -> int:
    """Elapsed minutes computed on UTC, so DST changes are handled correctly."""
    delta: timedelta = end.astimezone(ZoneInfo("UTC")) - start.astimezone(ZoneInfo("UTC"))
    return int(delta.total_seconds() // 60)
