from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

UTC = ZoneInfo("UTC")


def local_datetime(day: date, at: time, tz_name: str) -> datetime:
    """The UTC instant of a wall-clock time at a site.

    Returned in UTC on purpose: Python subtracts two aware datetimes that share
    the same tzinfo object using wall-clock time, which is wrong across DST
    changes (a 22:00→06:00 night is 7h or 9h, not 8h, in Europe/Rome).
    """
    return datetime.combine(day, at, tzinfo=ZoneInfo(tz_name)).astimezone(UTC)


def duration_minutes(start: datetime, end: datetime) -> int:
    """Elapsed minutes computed on UTC, so DST changes are handled correctly."""
    delta: timedelta = end.astimezone(UTC) - start.astimezone(UTC)
    return int(delta.total_seconds() // 60)


def parse_day(value: str) -> date:
    """A YYYY-MM-DD query parameter."""
    from .errors import DomainError, ErrorCode

    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise DomainError(ErrorCode.VALIDATION_ERROR, "Use YYYY-MM-DD dates.") from exc
