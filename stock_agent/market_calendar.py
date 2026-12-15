"""Small dependency-free US market calendar for daily EOD workflows."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_MARKET_TIMEZONE = "America/New_York"
DEFAULT_DATA_READY_TIME = time(18, 0)


def is_trading_day(value: date) -> bool:
    return value.weekday() < 5 and value not in us_market_holidays(value.year)


def previous_trading_day(value: date) -> date:
    candidate = value - timedelta(days=1)
    while not is_trading_day(candidate):
        candidate -= timedelta(days=1)
    return candidate


def latest_completed_session(
    now: datetime,
    *,
    market_timezone: str = DEFAULT_MARKET_TIMEZONE,
    data_ready_time: time = DEFAULT_DATA_READY_TIME,
) -> date:
    """Return the most recent session expected to have a complete EOD bar."""

    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    try:
        local_now = now.astimezone(ZoneInfo(market_timezone))
    except (ZoneInfoNotFoundError, TypeError) as exc:
        raise ValueError(f"unknown market timezone: {market_timezone}") from exc
    candidate = local_now.date()
    if local_now.time() < data_ready_time:
        candidate = previous_trading_day(candidate)
    elif not is_trading_day(candidate):
        candidate = previous_trading_day(candidate)
    return candidate


def trading_days_between(start: date, end: date) -> int:
    """Count trading sessions strictly after start and through end."""

    if start > end:
        raise ValueError("start must not be after end")
    count = 0
    candidate = start + timedelta(days=1)
    while candidate <= end:
        if is_trading_day(candidate):
            count += 1
        candidate += timedelta(days=1)
    return count


def us_market_holidays(year: int) -> frozenset[date]:
    """Return full-day NYSE-style US holidays for a calendar year."""

    holidays: set[date] = set()
    for base_year in (year - 1, year, year + 1):
        for month, day in ((1, 1), (6, 19), (7, 4), (12, 25)):
            observed = _observed_fixed_date(date(base_year, month, day))
            if observed.year == year:
                holidays.add(observed)
    holidays.update(
        {
            _nth_weekday(year, 1, 0, 3),   # Martin Luther King Jr. Day
            _nth_weekday(year, 2, 0, 3),   # Washington's Birthday
            _last_weekday(year, 5, 0),     # Memorial Day
            _nth_weekday(year, 9, 0, 1),   # Labor Day
            _nth_weekday(year, 11, 3, 4),  # Thanksgiving Day
            _good_friday(year),
        }
    )
    return frozenset(holidays)


def _observed_fixed_date(value: date) -> date:
    if value.weekday() == 5:
        return value - timedelta(days=1)
    if value.weekday() == 6:
        return value + timedelta(days=1)
    return value


def _nth_weekday(year: int, month: int, weekday: int, occurrence: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (occurrence - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    candidate = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    while candidate.weekday() != weekday:
        candidate -= timedelta(days=1)
    return candidate


def _good_friday(year: int) -> date:
    """Calculate Good Friday using the Gregorian computus algorithm."""

    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day) - timedelta(days=2)
