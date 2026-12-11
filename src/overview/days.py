"""Days as a person lives them.

A day for tasks, habits and the brief runs from 04:00 to 04:00 local time: a habit checked
off at half past midnight belongs to the evening that is ending, not to tomorrow.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, tzinfo

ROLLOVER_HOUR = 4
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def fmt(when: date, pattern: str) -> str:
    """`strftime` with `%-d` for the day without a leading zero. glibc knows `%-d`;
    Windows rejects it, so it is filled in here before the rest is formatted."""
    return when.strftime(pattern.replace("%-d", str(when.day)))


class DayError(ValueError):
    """A day was written in a form that is not understood."""


def lived_day(now: datetime, tz: tzinfo | None = None) -> date:
    """The day `now` belongs to; `tz` None means the system's time zone."""
    return (now.astimezone(tz) - timedelta(hours=ROLLOVER_HOUR)).date()


def day_start(day: date, tz: tzinfo | None = None) -> datetime:
    """The moment a day begins (04:00 local time), in UTC."""
    naive = datetime.combine(day, time(ROLLOVER_HOUR))
    local = naive.replace(tzinfo=tz) if tz is not None else naive.astimezone()
    return local.astimezone(UTC)


def parse_day(text: str, today: date, past: bool = False) -> date:
    """A day from "today", "tomorrow", "yesterday", "+3", "fri" or "2026-12-24".

    A weekday name means its next occurrence after today, or with `past` its last one
    before today.
    """
    word = text.strip().lower()
    if word in ("today", "tomorrow", "yesterday"):
        return today + timedelta(days=("yesterday", "today", "tomorrow").index(word) - 1)
    if word.startswith("+") and word[1:].isdigit():
        return today + timedelta(days=int(word[1:]))
    if word[:3] in WEEKDAYS and word in (word[:3], *_LONG):
        if past:
            back = (today.weekday() - WEEKDAYS.index(word[:3]) - 1) % 7 + 1
            return today - timedelta(days=back)
        ahead = (WEEKDAYS.index(word[:3]) - today.weekday() - 1) % 7 + 1
        return today + timedelta(days=ahead)
    try:
        return date.fromisoformat(word)
    except ValueError:
        raise DayError(
            f"{text!r} is not a day: use today, tomorrow, +3, a weekday such as fri, or 2026-12-24"
        ) from None


_LONG = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
