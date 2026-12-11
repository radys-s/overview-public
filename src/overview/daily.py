"""A day at a glance: the morning brief, the today view, and closing the day."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo

from overview import days, habits, reports, school, tasks
from overview.collectors import SPAN_STAMP, ical, iso, mail, news, vault

QUOTA_SOON = timedelta(hours=24)


def duration(seconds: float) -> str:
    """Seconds as hours and minutes, the way a person says it."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "<1 min"
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"


@dataclass(frozen=True)
class DayNumbers:
    active_seconds: float
    project_seconds: float
    top_project: str | None
    top_project_seconds: float
    ai_cost_usd: float
    commits: int


def numbers(conn: sqlite3.Connection, day: date, tz: tzinfo | None = None) -> DayNumbers:
    """What a lived day (04:00 to 04:00) added up to: computer time, AI spend, commits.

    The hours after midnight belong to the day before, as they do for habits. AI spend is
    stored per calendar day only, so it is the calendar day's.
    """
    start, end = days.day_start(day, tz), days.day_start(day + timedelta(days=1), tz)
    spans = (start.strftime(SPAN_STAMP), end.strftime(SPAN_STAMP))
    active, on_projects = conn.execute(
        "SELECT coalesce(sum(seconds), 0),"
        " coalesce(sum(CASE WHEN project_id IS NOT NULL THEN seconds END), 0)"
        " FROM activity_spans WHERE start_at >= ? AND start_at < ?",
        spans,
    ).fetchone()
    top = conn.execute(
        "SELECT p.name, sum(s.seconds) FROM activity_spans s JOIN projects p"
        " ON p.id = s.project_id WHERE s.start_at >= ? AND s.start_at < ?"
        " GROUP BY p.id ORDER BY 2 DESC LIMIT 1",
        spans,
    ).fetchone()
    cost = conn.execute(
        "SELECT coalesce(sum(cost_usd), 0) FROM ai_usage_daily WHERE day = ?", (day.isoformat(),)
    ).fetchone()[0]
    commits = conn.execute(
        "SELECT count(*) FROM git_commits WHERE authored_at >= ? AND authored_at < ?",
        (iso(start), iso(end)),
    ).fetchone()[0]
    return DayNumbers(
        active, on_projects, top[0] if top else None, top[1] if top else 0.0, cost, commits
    )


def numbers_line(label: str, n: DayNumbers) -> str:
    if not (n.active_seconds or n.ai_cost_usd or n.commits):
        return f"{label}: nothing tracked."
    parts = [f"{duration(n.active_seconds)} at the computer"] if n.active_seconds else []
    if n.project_seconds:
        top = (
            f" (most: {n.top_project}, {duration(n.top_project_seconds)})" if n.top_project else ""
        )
        parts.append(f"{duration(n.project_seconds)} on projects{top}")
    parts.append(f"AI {n.ai_cost_usd:.2f} USD at API prices")
    parts.append(f"{n.commits} commit{'s' if n.commits != 1 else ''}")
    return f"{label}: " + ", ".join(parts) + "."


def challenge_line(items: list[habits.Progress]) -> str | None:
    """Where the running challenges stand today, e.g. "90-day challenge: day 12 of 90"."""
    seen: dict[str, str] = {}
    for item in items:
        name = item.habit.challenge
        if name and item.day_number and name not in seen:
            seen[name] = f"{name}: day {item.day_number} of {item.total_days}"
    return " · ".join(seen.values()) or None


def tasks_line(rows: list[dict]) -> str:
    overdue = [r for r in rows if r["when"] == "overdue"]
    due = [r for r in rows if r["when"] == "today"]
    if not overdue and not due:
        return "Tasks: nothing due today."
    counts = []
    if overdue:
        counts.append(f"{len(overdue)} overdue")
    if due:
        counts.append(f"{len(due)} for today")
    named = (overdue + due)[:3]
    titles = ", ".join(r["title"] for r in named)
    rest = len(overdue) + len(due) - len(named)
    more = f" and {rest} more" if rest else ""
    return f"Tasks: {' and '.join(counts)}: {titles}{more}."


def quota_line(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> str | None:
    """Weekly quota that resets within a day: what is not used by then is lost."""
    soon = []
    for row in reports.quota_status(conn, iso(now)):
        if row["window_name"] == "session" or not row["resets_at"]:
            continue
        resets = datetime.strptime(row["resets_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        if resets - now <= QUOTA_SOON and row["used_percent"] < 95:
            when = resets.astimezone(tz).strftime("%a %H:%M")
            name = f"{row['provider'].capitalize()} {row['account']} {row['window_name']}"
            soon.append(f"{name} at {row['used_percent']:.0f}% (resets {when})")
    return f"Quota resetting within a day: {'; '.join(soon)}." if soon else None


@dataclass(frozen=True)
class Brief:
    title: str
    lines: tuple[str, ...]

    def text(self) -> str:
        return "\n".join((self.title, *self.lines))


def brief(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> Brief:
    """The morning brief: today's calendar, coming tests and assignments, yesterday in
    numbers, today's habits and tasks, mail to answer, new grades, handoffs, quota at risk,
    the last day's news."""
    today = days.lived_day(now, tz)
    yesterday = today - timedelta(days=1)
    items = habits.report(conn, today, tz)
    title = days.fmt(today, "%A %-d %B")
    challenge = challenge_line(items)
    if challenge:
        title += f" · {challenge}"
    ahead = (
        ical.day_line(conn, today, tz),
        school.tests_line(conn, today),
        school.assignments_line(conn, today),
    )
    lines = [line for line in ahead if line]
    lines.append(numbers_line("Yesterday", numbers(conn, yesterday, tz)))
    missed = [i.habit.name for i in items if (s := i.state(yesterday)) and s.status == "missed"]
    if missed:
        lines.append(f"Not answered for yesterday: {', '.join(missed)}.")
    open_today = [i for i in items if (s := i.state(today)) and s.status == "open"]
    if open_today:
        lines.append(
            "Habits today: "
            + ", ".join(f"{i.habit.name} (streak {i.streak})" for i in open_today)
            + "."
        )
    lines.append(tasks_line(tasks.open_tasks(conn, today)))
    lines += [
        line
        for line in (
            mail.answer_line(conn, now),
            school.grades_line(conn, now),
            vault.handoffs_line(conn),
        )
        if line
    ]
    quota = quota_line(conn, now, tz)
    if quota:
        lines.append(quota)
    lines.extend(news.headlines(conn, now))
    return Brief(title, tuple(lines))


def claim_brief(conn: sqlite3.Connection, day: date, now: datetime) -> bool:
    """Mark the day's brief as shown. False when it was shown already."""
    claimed = conn.execute(
        "INSERT OR IGNORE INTO brief_days (day, shown_at) VALUES (?, ?)",
        (day.isoformat(), iso(now)),
    )
    return claimed.rowcount == 1


def release_brief(conn: sqlite3.Connection, day: date) -> None:
    """Undo a claim, so the brief is tried again at the next chance."""
    conn.execute("DELETE FROM brief_days WHERE day = ?", (day.isoformat(),))


# --- Closing the day -----------------------------------------------------------------------

Ask = Callable[[str], str]
Say = Callable[[str], None]


@dataclass
class Closed:
    answered: int = 0
    done: int = 0
    moved: int = 0
    dropped: int = 0
    planned: int = 0


def evening(
    conn: sqlite3.Connection, now: datetime, ask: Ask, say: Say, tz: tzinfo | None = None
) -> Closed:
    """Answer the day's habits, settle the tasks due, plan tomorrow. Empty input skips."""
    today = days.lived_day(now, tz)
    tomorrow = today + timedelta(days=1)
    closed = Closed()
    say(f"Closing {days.fmt(today, '%A %-d %B')}.")
    try:
        for item in habits.report(conn, today, tz):
            for day, label in ((today - timedelta(days=1), "yesterday"), (today, "today")):
                state = item.state(day)
                if state is None:
                    continue
                if state.by == "laptop":
                    say(
                        f"{item.habit.name}, {label}: broken by the laptop ({state.minutes:.0f} min"
                        " on watched pages); `overview check` changes it."
                    )
                    continue
                if state.status not in ("open", "missed"):
                    continue
                if state.status == "missed" and label == "today":
                    continue
                reply = (
                    ask(f"{item.habit.name}, {label}: kept? [y/n, empty skips] ").strip().lower()
                )
                if reply in ("y", "yes", "n", "no"):
                    habits.answer(conn, item.habit, day, reply.startswith("y"), now, today)
                    closed.answered += 1
        for task in tasks.open_tasks(conn, today):
            if task["when"] not in ("overdue", "today"):
                continue
            reply = ask(
                f"{task['title']} ({task['when']}): [d]one, [t]omorrow, [x] drop, empty keeps "
            )
            choice = reply.strip().lower()[:1]
            if choice == "d":
                tasks.done(conn, task["id"], now, today)
                closed.done += 1
            elif choice == "t":
                tasks.move(conn, task["id"], tomorrow)
                closed.moved += 1
            elif choice == "x":
                tasks.drop(conn, task["id"])
                closed.dropped += 1
        say("Tomorrow: one task per line (#project, @day and @daily work), empty line ends.")
        while line := ask("> ").strip():
            try:
                entry = tasks.parse_entry(line, today)
                tasks.add(
                    conn,
                    entry.title,
                    now,
                    due=entry.due or tomorrow,
                    project=entry.project,
                    repeat=entry.repeat,
                )
                closed.planned += 1
            except tasks.TaskError as exc:
                say(f"not added: {exc}")
    except EOFError:
        pass
    say(
        f"Day closed: {closed.answered} habit answer(s), {closed.done} done, {closed.moved} moved,"
        f" {closed.dropped} dropped, {closed.planned} planned for tomorrow."
    )
    return closed
