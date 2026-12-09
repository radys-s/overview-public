"""Habits and challenges: daily commitments, answered day by day.

A habit is something to do each day ("talk to someone") or to stay away from ("no
scrolling"). The person answers each day: kept or not. An "avoid" habit can also watch pages:
more tracked laptop time on them in a day than its limit marks that day broken, unless
they answered otherwise. A day without an answer counts as missed once it is over. A
missed day ends the streak, and the challenge keeps counting its days (a choice made
2026-12-05).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from urllib.parse import urlsplit

from overview import days
from overview.collectors import SPAN_STAMP, iso

KINDS = ("do", "avoid")


class HabitError(ValueError):
    """The habit or answer cannot be stored or found; the message says why."""


@dataclass(frozen=True)
class Habit:
    id: int
    name: str
    kind: str
    challenge: str | None
    first_day: date
    last_day: date | None
    limit_minutes: int
    watches: tuple[str, ...]


@dataclass(frozen=True)
class DayState:
    day: date
    status: str  # "kept", "broken", "missed" or "open" (today, not answered yet)
    by: str | None  # "you" or "laptop"; None for missed and open days
    minutes: float  # tracked laptop time on the watched pages


@dataclass(frozen=True)
class Progress:
    habit: Habit
    states: tuple[DayState, ...]  # from the first day to today or the last day
    day_number: int | None  # today's place in the habit's days; None outside them
    total_days: int | None  # the challenge's length; None for a habit without an end
    kept: int
    failed: int
    streak: int  # kept days in a row up to today; an open today does not end it
    best: int

    def state(self, day: date) -> DayState | None:
        return next((s for s in self.states if s.day == day), None)


# --- Storing -------------------------------------------------------------------------------


def clean_watch(pattern: str) -> str:
    """A watched page as stored: "instagram.com" or "youtube.com/shorts", lower case."""
    text = pattern.strip().lower()
    for prefix in ("https://", "http://", "www."):
        text = text.removeprefix(prefix)
    text = text.strip("/")
    site = text.partition("/")[0]
    if not site or "." not in site or any(c.isspace() for c in text):
        raise HabitError(f"{pattern!r} is not a site: use instagram.com or youtube.com/shorts")
    return text


def clean_name(text: str) -> str:
    """A habit or challenge name as it is stored and looked up: its words, single spaces."""
    return " ".join(text.split())


def start_challenge(conn: sqlite3.Connection, name: str, start: date, length: int = 90) -> int:
    """Create a challenge, or move an existing one with this name. Returns its id."""
    text = clean_name(name)
    if not text:
        raise HabitError("the challenge has no name")
    if length < 1:
        raise HabitError("a challenge needs at least one day")
    conn.execute(
        "INSERT INTO challenges (name, start_day, days) VALUES (?, ?, ?)"
        " ON CONFLICT (name) DO UPDATE SET start_day = excluded.start_day, days = excluded.days",
        (text, start.isoformat(), length),
    )
    return conn.execute("SELECT id FROM challenges WHERE name = ?", (text,)).fetchone()["id"]


def add(
    conn: sqlite3.Connection,
    name: str,
    *,
    kind: str = "do",
    challenge: str | None = None,
    start: date | None = None,
    watches: tuple[str, ...] = (),
    limit_minutes: int = 5,
) -> int:
    """Store a habit, in a challenge (by name) or from its own start day. Returns its id."""
    text = clean_name(name)
    if not text:
        raise HabitError("the habit has no name")
    if kind not in KINDS:
        raise HabitError(f"kind must be one of {', '.join(KINDS)}, got {kind!r}")
    if watches and kind != "avoid":
        raise HabitError("only an 'avoid' habit can watch pages")
    if limit_minutes < 0:
        raise HabitError("the limit cannot be negative")
    if (challenge is None) == (start is None):
        raise HabitError("give the habit a challenge or a start day, not both")
    challenge_id = None
    if challenge is not None:
        row = conn.execute(
            "SELECT id FROM challenges WHERE lower(name) = lower(?)", (clean_name(challenge),)
        ).fetchone()
        if row is None:
            raise HabitError(f"no challenge named {challenge!r}")
        challenge_id = row["id"]
    patterns = sorted({clean_watch(p) for p in watches})
    conn.execute("BEGIN")
    try:
        habit_id = conn.execute(
            "INSERT INTO habits (name, kind, challenge_id, start_day, limit_minutes)"
            " VALUES (?, ?, ?, ?, ?)",
            (text, kind, challenge_id, start.isoformat() if start else None, limit_minutes),
        ).lastrowid
        conn.executemany(
            "INSERT INTO habit_watches (habit_id, pattern) VALUES (?, ?)",
            [(habit_id, p) for p in patterns],
        )
        conn.execute("COMMIT")
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK")
        raise HabitError(f"a habit named {text!r} exists already") from None
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return habit_id


def habits(conn: sqlite3.Connection) -> list[Habit]:
    watches: dict[int, list[str]] = {}
    for row in conn.execute("SELECT habit_id, pattern FROM habit_watches ORDER BY pattern"):
        watches.setdefault(row["habit_id"], []).append(row["pattern"])
    out = []
    for row in conn.execute(
        "SELECT h.*, c.name AS challenge, c.start_day AS c_start, c.days AS c_days"
        " FROM habits h LEFT JOIN challenges c ON c.id = h.challenge_id ORDER BY h.id"
    ):
        if row["challenge"] is not None:
            first = date.fromisoformat(row["c_start"])
            last: date | None = first + timedelta(days=row["c_days"] - 1)
        else:
            first, last = date.fromisoformat(row["start_day"]), None
        out.append(
            Habit(
                id=row["id"],
                name=row["name"],
                kind=row["kind"],
                challenge=row["challenge"],
                first_day=first,
                last_day=last,
                limit_minutes=row["limit_minutes"],
                watches=tuple(watches.get(row["id"], [])),
            )
        )
    return out


def get(conn: sqlite3.Connection, habit_id: int) -> Habit:
    """A habit by its id only, for callers that name habits by id."""
    for habit in habits(conn):
        if habit.id == habit_id:
            return habit
    raise HabitError(f"no habit {habit_id}")


def find(conn: sqlite3.Connection, ref: str | None) -> Habit:
    """A habit by id, by name, or by the start of its name (case does not matter).

    Without a reference, the only habit there is.
    """
    every = habits(conn)
    if ref is None:
        if len(every) == 1:
            return every[0]
        names = ", ".join(h.name for h in every) or "none yet"
        raise HabitError(f"name the habit; habits: {names}")
    text = clean_name(ref).lower()
    for match in (
        [h for h in every if str(h.id) == text],
        [h for h in every if h.name.lower() == text],
        [h for h in every if h.name.lower().startswith(text)],
    ):
        if len(match) == 1:
            return match[0]
        if len(match) > 1:
            raise HabitError(f"{ref!r} fits {', '.join(h.name for h in match)}; be more exact")
    raise HabitError(f"no habit {ref!r}")


def remove(conn: sqlite3.Connection, ref: str) -> Habit:
    habit = find(conn, ref)
    conn.execute("DELETE FROM habits WHERE id = ?", (habit.id,))
    return habit


def answer(
    conn: sqlite3.Connection,
    habit: Habit,
    day: date,
    kept: bool | None,
    now: datetime,
    today: date,
) -> None:
    """Store the person's answer for a day: kept, not kept, or None to take it back."""
    if day > today:
        raise HabitError("a day that has not come yet cannot be answered")
    if day < habit.first_day or (habit.last_day is not None and day > habit.last_day):
        raise HabitError(f"{day.isoformat()} is outside the days of {habit.name!r}")
    if kept is None:
        conn.execute(
            "DELETE FROM habit_days WHERE habit_id = ? AND day = ?", (habit.id, day.isoformat())
        )
        return
    conn.execute(
        "INSERT INTO habit_days (habit_id, day, kept, answered_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (habit_id, day) DO UPDATE SET kept = excluded.kept,"
        " answered_at = excluded.answered_at",
        (habit.id, day.isoformat(), int(kept), iso(now)),
    )


# --- Reading -------------------------------------------------------------------------------


def watches_page(pattern: str, url: str | None) -> bool:
    """Whether a web address is on a watched site, and under its path when there is one."""
    if not url:
        return False
    site, _, path = pattern.partition("/")
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not (host == site or host.endswith("." + site)):
        return False
    page = parts.path.strip("/").lower()
    return not path or page == path or page.startswith(path + "/")


def watched_minutes(
    conn: sqlite3.Connection,
    patterns: tuple[str, ...],
    first: date,
    last: date,
    tz: tzinfo | None = None,
) -> dict[date, float]:
    """Tracked minutes per day on pages that any of the patterns watches."""
    if not patterns:
        return {}
    since = days.day_start(first, tz).strftime(SPAN_STAMP)
    until = days.day_start(last + timedelta(days=1), tz).strftime(SPAN_STAMP)
    minutes: dict[date, float] = {}
    for row in conn.execute(
        "SELECT start_at, seconds, url FROM activity_spans"
        " WHERE url IS NOT NULL AND start_at >= ? AND start_at < ?",
        (since, until),
    ):
        if any(watches_page(p, row["url"]) for p in patterns):
            start = datetime.strptime(row["start_at"], SPAN_STAMP).replace(tzinfo=UTC)
            day = days.lived_day(start, tz)
            minutes[day] = minutes.get(day, 0.0) + row["seconds"] / 60
    return minutes


def progress(
    conn: sqlite3.Connection, habit: Habit, today: date, tz: tzinfo | None = None
) -> Progress:
    last = today if habit.last_day is None else min(today, habit.last_day)
    answers = {
        date.fromisoformat(row["day"]): bool(row["kept"])
        for row in conn.execute("SELECT day, kept FROM habit_days WHERE habit_id = ?", (habit.id,))
    }
    watched = watched_minutes(conn, habit.watches, habit.first_day, last, tz)
    states = []
    day = habit.first_day
    while day <= last:
        minutes = watched.get(day, 0.0)
        if day in answers:
            status, by = ("kept" if answers[day] else "broken"), "you"
        elif habit.watches and minutes > habit.limit_minutes:
            status, by = "broken", "laptop"
        elif day < today:
            status, by = "missed", None
        else:
            status, by = "open", None
        states.append(DayState(day, status, by, round(minutes, 1)))
        day += timedelta(days=1)
    run = best = 0
    for state in states:
        if state.status == "kept":
            run += 1
            best = max(best, run)
        elif state.status != "open":
            run = 0
    within = habit.first_day <= today and (habit.last_day is None or today <= habit.last_day)
    total = None if habit.last_day is None else (habit.last_day - habit.first_day).days + 1
    return Progress(
        habit=habit,
        states=tuple(states),
        day_number=(today - habit.first_day).days + 1 if within else None,
        total_days=total,
        kept=sum(s.status == "kept" for s in states),
        failed=sum(s.status in ("broken", "missed") for s in states),
        streak=run,
        best=best,
    )


def report(conn: sqlite3.Connection, today: date, tz: tzinfo | None = None) -> list[Progress]:
    return [progress(conn, habit, today, tz) for habit in habits(conn)]
