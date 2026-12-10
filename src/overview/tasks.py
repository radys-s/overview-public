"""Tasks: things to do, with an optional due day, project and repeat."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from overview import days
from overview.collectors import iso

REPEATS = ("daily", "weekdays", "weekly")


class TaskError(ValueError):
    """The task cannot be stored or found; the message says why."""


@dataclass(frozen=True)
class Entry:
    """A task as typed on one line."""

    title: str
    due: date | None = None
    project: str | None = None
    repeat: str | None = None


def parse_entry(text: str, today: date) -> Entry:
    """Read "Fix the login #alpha @fri" or "Water the plants @daily".

    `#slug` names the project, `@day` the due day (today, tomorrow, +3, fri, 2026-12-24),
    and @daily, @weekdays or @weekly a repeat. The other words are the title.
    """
    words: list[str] = []
    due = project = repeat = None
    for word in text.split():
        if word.startswith("#") and len(word) > 1:
            project = word[1:]
        elif word.startswith("@") and len(word) > 1:
            tag = word[1:].lower()
            if tag in REPEATS:
                repeat = tag
            else:
                try:
                    due = days.parse_day(tag, today)
                except days.DayError as exc:
                    raise TaskError(str(exc)) from None
        else:
            words.append(word)
    return Entry(" ".join(words), due, project, repeat)


def _project_id(conn: sqlite3.Connection, slug: str | None) -> int | None:
    if slug is None:
        return None
    row = conn.execute("SELECT id FROM projects WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise TaskError(f"no project with the slug {slug!r}; see `overview projects list`")
    return row["id"]


def add(
    conn: sqlite3.Connection,
    title: str,
    now: datetime,
    *,
    due: date | None = None,
    project: str | None = None,
    repeat: str | None = None,
) -> int:
    """Store a task and return its id. A repeating task without a due day starts today."""
    text = " ".join(title.split())
    if not text:
        raise TaskError("the task has no text")
    if repeat is not None and repeat not in REPEATS:
        raise TaskError(f"repeat must be one of {', '.join(REPEATS)}, got {repeat!r}")
    if repeat is not None and due is None:
        due = days.lived_day(now)
    return conn.execute(
        "INSERT INTO tasks (title, project_id, due_day, repeat, created_at) VALUES (?, ?, ?, ?, ?)",
        (text, _project_id(conn, project), due.isoformat() if due else None, repeat, iso(now)),
    ).lastrowid


def _get(conn: sqlite3.Connection, task_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise TaskError(f"no task {task_id}")
    return row


def next_day(repeat: str, after: date) -> date:
    """The next day a repeating task is due after `after`."""
    if repeat == "weekly":
        return after + timedelta(days=7)
    day = after + timedelta(days=1)
    while repeat == "weekdays" and day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def done(conn: sqlite3.Connection, task_id: int, now: datetime, today: date) -> int | None:
    """Mark a task done. For a repeating task, returns the id of its next occurrence.

    The next occurrence is counted from today, not from a due day long past, so a daily
    task that was skipped for a week comes back once, not seven times.
    """
    task = _get(conn, task_id)
    if task["done_day"] is not None:
        return None
    conn.execute("BEGIN")
    try:
        conn.execute(
            "UPDATE tasks SET done_at = ?, done_day = ? WHERE id = ?",
            (iso(now), today.isoformat(), task_id),
        )
        following = None
        if task["repeat"]:
            due = date.fromisoformat(task["due_day"]) if task["due_day"] else today
            upcoming = next_day(task["repeat"], due)
            while upcoming <= today:
                upcoming = next_day(task["repeat"], upcoming)
            following = conn.execute(
                "INSERT INTO tasks (title, project_id, due_day, repeat, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (task["title"], task["project_id"], upcoming.isoformat(), task["repeat"], iso(now)),
            ).lastrowid
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return following


STATUSES = ("todo", "working", "done")


def set_status(
    conn: sqlite3.Connection, task_id: int, status: str, now: datetime, today: date
) -> int | None:
    """Put a task in to do, working on it or done; done returns its next occurrence's id.

    A done task goes back to to do or working on it, unless it repeats: its next
    occurrence is already planned, so reopening it would leave the same task twice.
    """
    if status not in STATUSES:
        raise TaskError(f"status must be one of {', '.join(STATUSES)}, got {status!r}")
    if status == "done":
        return done(conn, task_id, now, today)
    task = _get(conn, task_id)
    if task["done_day"] is not None and task["repeat"]:
        raise TaskError("a repeating task cannot be reopened: its next one is already planned")
    conn.execute(
        "UPDATE tasks SET started_at = ?, done_at = NULL, done_day = NULL WHERE id = ?",
        (iso(now) if status == "working" else None, task_id),
    )
    return None


def move(conn: sqlite3.Connection, task_id: int, due: date | None) -> None:
    _get(conn, task_id)
    conn.execute(
        "UPDATE tasks SET due_day = ? WHERE id = ?", (due.isoformat() if due else None, task_id)
    )


def drop(conn: sqlite3.Connection, task_id: int) -> None:
    _get(conn, task_id)
    conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))


_COLUMNS = (
    "SELECT t.id, t.title, t.due_day, t.repeat, t.done_day, t.started_at, p.slug AS project,"
    " p.name AS project_name FROM tasks t LEFT JOIN projects p ON p.id = t.project_id"
)


def open_tasks(conn: sqlite3.Connection, today: date) -> list[dict]:
    """Tasks not done, most urgent first, each with `when`: overdue, today, later or someday."""
    rows = conn.execute(
        _COLUMNS + " WHERE t.done_day IS NULL ORDER BY (t.due_day IS NULL), t.due_day, t.id"
    ).fetchall()
    day = today.isoformat()
    out = []
    for row in rows:
        due = row["due_day"]
        when = (
            "someday"
            if due is None
            else "overdue"
            if due < day
            else "today"
            if due == day
            else "later"
        )
        out.append(
            {**dict(row), "when": when, "status": "working" if row["started_at"] else "todo"}
        )
    return out


def done_on(conn: sqlite3.Connection, day: date) -> list[dict]:
    rows = conn.execute(_COLUMNS + " WHERE t.done_day = ? ORDER BY t.id", (day.isoformat(),))
    return [{**dict(row), "status": "done"} for row in rows]
