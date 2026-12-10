"""Plan: what is planned, in one list. Open tasks, goals and the running challenges, each
with the same fields, so one table and one board can show them all."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import date, datetime, timedelta, tzinfo

from overview import days, habits, me, tasks
from overview.config import Goal

# A task due within this many days after today is "this week" on the board.
WEEK_AHEAD = 6


def _group(due: date | None, today: date) -> str:
    if due is not None and due <= today:
        return "today"
    if due is not None and due <= today + timedelta(days=WEEK_AHEAD):
        return "week"
    return "later"


def items(
    conn: sqlite3.Connection, goals: Sequence[Goal], now: datetime, tz: tzinfo | None = None
) -> list[dict]:
    """Tasks (most urgent first), then goals in config order, then running challenges. Each:
    kind, name, project, area, due, when, progress, share (0 to 1 or None), group (the
    board column: today, week, running or later) and the task's id."""
    today = days.lived_day(now, tz)
    areas = dict(conn.execute("SELECT slug, area FROM projects").fetchall())
    out = []
    for t in tasks.open_tasks(conn, today):
        due = date.fromisoformat(t["due_day"]) if t["due_day"] else None
        out.append(
            {
                "kind": "task",
                "name": t["title"],
                "project": t["project"],
                "area": areas.get(t["project"]),
                "due": due,
                "when": t["when"],
                "progress": None,
                "share": None,
                "group": _group(due, today),
                "id": t["id"],
            }
        )
    week_end = me.week_start(today) + timedelta(days=6)
    for goal, row in zip(
        [g for g in goals if g.day is None or g.day >= today],
        me.goals(conn, goals, now, tz),
        strict=True,
    ):
        out.append(
            {
                "kind": "goal",
                "name": goal.name,
                "project": goal.project,
                "area": goal.area or areas.get(goal.project),
                "due": goal.day or week_end,
                "when": "running",
                "progress": row["short"],
                "share": None if row["share"] is None else row["share"] / 100,
                "group": "running",
                "id": None,
            }
        )
    for p in habits.report(conn, today, tz):
        if p.total_days is None or p.day_number is None:
            continue
        out.append(
            {
                "kind": "challenge",
                "name": p.habit.name,
                "project": None,
                "area": None,
                "due": p.habit.last_day,
                "when": "running",
                "progress": f"{p.day_number} / {p.total_days}",
                "share": p.day_number / p.total_days,
                "group": "running",
                "id": None,
            }
        )
    return out
