"""The person behind the numbers: goals with their progress, this week against the last
one, and the records so far. Goals come from the config; everything else is counted."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import date, datetime, timedelta, tzinfo

from overview import days, habits
from overview.collectors import SPAN_STAMP, iso
from overview.config import Goal
from overview.daily import duration

WEEK = timedelta(days=7)


def week_start(day: date) -> date:
    """The Monday of a lived day's week."""
    return day - timedelta(days=day.weekday())


def _hours(seconds: float) -> str:
    """Hours with one decimal, without a trailing zero: 6.2, 15, 0.5."""
    return f"{seconds / 3600:.1f}".removesuffix(".0")


def _seconds(conn: sqlite3.Connection, goal: Goal, start: datetime, end: datetime) -> float:
    """Active time between two moments, on the goal's project or area when it names one."""
    where, values = "", []
    if goal.project:
        where, values = " AND p.slug = ?", [goal.project]
    elif goal.area:
        where, values = " AND p.area = ?", [goal.area]
    join = " JOIN projects p ON p.id = s.project_id" if where else ""
    return conn.execute(
        f"SELECT coalesce(sum(s.seconds), 0) FROM activity_spans s{join}"
        f" WHERE s.start_at >= ? AND s.start_at < ?{where}",
        (start.strftime(SPAN_STAMP), end.strftime(SPAN_STAMP), *values),
    ).fetchone()[0]


def goals(
    conn: sqlite3.Connection, wanted: Sequence[Goal], now: datetime, tz: tzinfo | None = None
) -> list[dict]:
    """Each goal as a line: a countdown to its day, or this week's hours against the target.

    `short` is the figure for the page header, `value` and `note` the long reading, `share`
    the part of a weekly target that is done (None for a countdown).
    """
    today = days.lived_day(now, tz)
    monday = days.day_start(week_start(today), tz)
    rows = []
    for goal in wanted:
        if goal.day is not None:
            left = (goal.day - today).days
            if left < 0:
                continue
            word = "today" if left == 0 else "1 day" if left == 1 else f"{left} days"
            rows.append(
                {
                    "name": goal.name,
                    "kind": "countdown",
                    "short": word,
                    "value": word,
                    "note": days.fmt(goal.day, "%-d %B %Y"),
                    "share": None,
                    "done": False,
                }
            )
            continue
        target = goal.hours * 3600
        seconds = _seconds(conn, goal, monday, now)
        left = target - seconds
        rows.append(
            {
                "name": goal.name,
                "kind": "weekly",
                "short": f"{_hours(seconds)} / {_hours(target)} h",
                "value": f"{duration(seconds)} of {_hours(target)} h this week",
                "note": "reached" if left <= 0 else f"{duration(left)} to go",
                "share": round(min(1.0, seconds / target) * 100, 1),
                "done": left <= 0,
            }
        )
    return rows


def _delta(this: float, last: float, text) -> tuple[str, str]:
    """How this week differs from the last, in words, and which way."""
    if this == last:
        return "same", "same"
    sign = "+" if this > last else "−"
    return f"{sign}{text(abs(this - last))}", "up" if this > last else "down"


def week(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> dict:
    """This week so far against last week by the same moment.

    AI spend is stored per calendar day, so its last week runs through the same weekday.
    """
    today = days.lived_day(now, tz)
    start = days.day_start(week_start(today), tz)
    spans = (
        (start.strftime(SPAN_STAMP), now.strftime(SPAN_STAMP)),
        ((start - WEEK).strftime(SPAN_STAMP), (now - WEEK).strftime(SPAN_STAMP)),
    )
    moments = ((iso(start), iso(now)), (iso(start - WEEK), iso(now - WEEK)))
    monday = week_start(today)
    calendar = (
        (monday.isoformat(), today.isoformat()),
        ((monday - WEEK).isoformat(), (today - WEEK).isoformat()),
    )

    def both(sql: str, ranges) -> tuple[float, float]:
        this, last = (conn.execute(sql, r).fetchone()[0] for r in ranges)
        return this, last

    time_sql = "SELECT coalesce(sum(seconds), 0) FROM activity_spans WHERE start_at >= ?"
    active = both(time_sql + " AND start_at < ?", spans)
    assigned = both(time_sql + " AND start_at < ? AND project_id IS NOT NULL", spans)
    commits = both(
        "SELECT count(*) FROM git_commits WHERE authored_at >= ? AND authored_at < ?", moments
    )
    cost = both(
        "SELECT coalesce(sum(cost_usd), 0) FROM ai_usage_daily WHERE day >= ? AND day <= ?",
        calendar,
    )

    def top(r) -> str:
        row = conn.execute(
            "SELECT p.name, sum(s.seconds) AS seconds FROM activity_spans s JOIN projects p"
            " ON p.id = s.project_id WHERE s.start_at >= ? AND s.start_at < ?"
            " GROUP BY p.id ORDER BY seconds DESC LIMIT 1",
            r,
        ).fetchone()
        return f"{row['name']}, {duration(row['seconds'])}" if row else "–"

    def money(value: float) -> str:
        return f"${value:,.2f}"

    def count(value: float) -> str:
        return f"{value:,.0f}"

    rows = []
    for label, pair, text in (
        ("At the computer", active, duration),
        ("On projects", assigned, duration),
        ("Commits", commits, count),
        ("AI at API prices", cost, money),
    ):
        change, way = _delta(*pair, text)
        rows.append(
            {
                "label": label,
                "this": text(pair[0]) if pair[0] else "–",
                "last": text(pair[1]) if pair[1] else "–",
                "change": change if any(pair) else "–",
                "way": way,
            }
        )
    rows.append(
        {
            "label": "Most time on",
            "this": top(spans[0]),
            "last": top(spans[1]),
            "change": "",
            "way": "same",
        }
    )
    return {
        "rows": rows,
        "since": days.fmt(week_start(today), "%a %-d %b"),
        "active": active[0],
        "commits": int(commits[0]),
    }


def _streaks(found: Sequence[str], today: date) -> tuple[int, int]:
    """(days in a row up to today or yesterday, the longest run) for ISO days that count."""
    have = {date.fromisoformat(d) for d in found}
    best = run = 0
    for day in sorted(have):
        run = run + 1 if day - timedelta(days=1) in have else 1
        best = max(best, run)
    current, day = 0, today if today in have else today - timedelta(days=1)
    while day in have:
        current, day = current + 1, day - timedelta(days=1)
    return current, best


def records(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> list[dict]:
    """The most of each thing in one day, and the runs of days: label, value, when."""
    today = days.lived_day(now, tz)

    def when(day: str | None) -> str:
        return days.fmt(date.fromisoformat(day), "%a %-d %b %Y") if day else ""

    found = []
    row = conn.execute(
        "SELECT day, sum(seconds) AS n FROM activity_spans GROUP BY day ORDER BY n DESC LIMIT 1"
    ).fetchone()
    if row:
        found.append(("Longest day at the computer", duration(row["n"]), when(row["day"])))
    row = conn.execute(
        "SELECT day, count(*) AS n FROM git_commits GROUP BY day ORDER BY n DESC LIMIT 1"
    ).fetchone()
    if row:
        found.append(("Most commits in a day", f"{row['n']:,}", when(row["day"])))
    row = conn.execute(
        "SELECT day, sum(cost_usd) AS n FROM ai_usage_daily GROUP BY day ORDER BY n DESC LIMIT 1"
    ).fetchone()
    if row and row["n"]:
        found.append(("Biggest AI day at API prices", f"${row['n']:,.2f}", when(row["day"])))
    commit_days = [r[0] for r in conn.execute("SELECT DISTINCT day FROM git_commits")]
    if commit_days:
        current, best = _streaks(commit_days, today)
        found.append(("Days in a row with a commit", f"{current}", f"best {best}"))
    for item in habits.report(conn, today, tz):
        found.append(
            (f"{item.habit.name}: days kept in a row", f"{item.streak}", f"best {item.best}")
        )
    return [{"label": label, "value": value, "when": note} for label, value, note in found]


def sentence(goal_rows: list[dict], this_week: dict) -> str:
    """The Me page's headline: the nearest countdown and the first weekly goal, or the week."""
    parts = []
    countdown = next((g for g in goal_rows if g["kind"] == "countdown"), None)
    weekly = next((g for g in goal_rows if g["kind"] == "weekly"), None)
    if countdown:
        parts.append(
            f"{countdown['name']} is today"
            if countdown["value"] == "today"
            else f"{countdown['value']} to {countdown['name']}"
        )
    if weekly:
        parts.append(f"{weekly['value'].removesuffix(' this week')} for {weekly['name']} this week")
    if not parts:
        commits = this_week["commits"]
        parts.append(
            f"{duration(this_week['active'])} at the computer and {commits:,}"
            f" commit{'' if commits == 1 else 's'} this week so far"
        )
    text = ", ".join(parts) + "."
    return text[:1].upper() + text[1:]
