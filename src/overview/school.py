"""The brief's school lines, read from school_items: i4 fills in announced tests and grades,
Teams the assignments."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

from overview import days
from overview.collectors import i4, iso

AHEAD = timedelta(days=14)
# An assignment that was not turned in stays in the brief for a week after it was due.
BEHIND = timedelta(days=7)
TOPIC_MAX = 40


def _topic(text: str) -> str:
    if not text:
        return ""
    short = text if len(text) <= TOPIC_MAX else text[: TOPIC_MAX - 1].rstrip() + "…"
    return f" ({short})"


def when(day: date, today: date) -> str:
    """ "today", "tomorrow", "Fri 11 Dec", or "overdue since Mon 30 Nov"."""
    if day < today:
        return f"overdue since {days.fmt(day, '%a %-d %b')}"
    return {0: "today", 1: "tomorrow"}.get((day - today).days, days.fmt(day, "%a %-d %b"))


def _dated(conn: sqlite3.Connection, kind: str, today: date, back: timedelta) -> str:
    """ "today Math (derivations); Fri 11 Dec Physics" for the items of `kind` from `back`
    before today to two weeks ahead."""
    rows = conn.execute(
        "SELECT subject, topic, day FROM school_items WHERE kind = ?"
        " AND day >= ? AND day <= ? ORDER BY day, subject",
        (kind, (today - back).isoformat(), (today + AHEAD).isoformat()),
    ).fetchall()
    return "; ".join(
        f"{when(date.fromisoformat(r['day']), today)} {r['subject']}{_topic(r['topic'])}"
        for r in rows
    )


def tests_line(conn: sqlite3.Connection, today: date) -> str | None:
    """ "Tests: today Math (derivations); Fri 11 Dec Physics." for the next two weeks."""
    tests = _dated(conn, "test", today, timedelta(0))
    return f"Tests: {tests}." if tests else None


def assignments_line(conn: sqlite3.Connection, today: date) -> str | None:
    """Assignments not turned in, due in the next two weeks or overdue by up to a week."""
    work = _dated(conn, "assignment", today, BEHIND)
    return f"Assignments: {work}." if work else None


def new_grades(conn: sqlite3.Connection, now: datetime) -> list[sqlite3.Row]:
    """Grades that arrived in the last day, leaving out the first import of all of them."""
    first = conn.execute(
        "SELECT min(started_at) FROM collector_runs WHERE source = ? AND ok = 1", (i4.SOURCE,)
    ).fetchone()[0]
    if first is None:
        return []
    return conn.execute(
        "SELECT subject, topic, value FROM school_items WHERE source = ? AND kind = 'grade'"
        " AND first_seen_at > ? AND first_seen_at >= ? ORDER BY first_seen_at, subject",
        (i4.SOURCE, first, iso(now - timedelta(days=1))),
    ).fetchall()


def grades_line(conn: sqlite3.Connection, now: datetime) -> str | None:
    rows = new_grades(conn, now)
    if not rows:
        return None
    named = [f"{r['subject']} {r['value']}{_topic(r['topic'])}" for r in rows]
    return f"New grades: {', '.join(named)}."
