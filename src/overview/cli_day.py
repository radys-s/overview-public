"""Day-to-day commands: tasks, habits and the challenge; today, the brief and the evening."""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from overview import daily, days, db, habits, notify, release, tasks
from overview.config import load_config

# Runs a command and returns (exit code, stdout). Replaced in tests.
Run = Callable[[Sequence[str]], tuple[int, str]]


def run_command(argv: Sequence[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(list(argv), capture_output=True, text=True, timeout=600)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return 127, ""
    return done.returncode, done.stdout


def _now() -> datetime:
    return datetime.now(UTC)


def _short(day: str | None) -> str:
    return date.fromisoformat(day).strftime("%a %-d %b") if day else ""


def describe(entry: tasks.Entry | dict) -> str:
    """One line for a task: title, then project, due day and repeat when set."""
    get = entry.get if isinstance(entry, dict) else lambda key: getattr(entry, key)
    parts = [get("title")]
    if get("project"):
        parts.append(f"#{get('project')}")
    due = get("due_day") if isinstance(entry, dict) else get("due")
    if due:
        parts.append(_short(due if isinstance(due, str) else due.isoformat()))
    if get("repeat"):
        parts.append(f"({get('repeat')})")
    return "  ".join(parts)


def add_from_text(conn, text: str, now: datetime) -> tuple[int, tasks.Entry]:
    today = days.lived_day(now)
    entry = tasks.parse_entry(text, today)
    task_id = tasks.add(
        conn, entry.title, now, due=entry.due, project=entry.project, repeat=entry.repeat
    )
    return task_id, entry


def cmd_task_add(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    task_id, entry = add_from_text(conn, " ".join(args.text), _now())
    print(f"task {task_id}: {describe(entry)}")
    return 0


def cmd_task_list(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    today = days.lived_day(_now())
    rows = tasks.open_tasks(conn, today)
    for when in ("overdue", "today", "later", "someday"):
        group = [r for r in rows if r["when"] == when]
        if group:
            print(when.capitalize())
            for row in group:
                print(f"  {row['id']:>4}  {describe(row)}")
    done = tasks.done_on(conn, today)
    if done:
        print("Done today")
        for row in done:
            print(f"  {row['id']:>4}  {row['title']}")
    if not rows and not done:
        print("no tasks: add one with `overview task add <text>`")
    return 0


def cmd_task_done(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    now = _now()
    following = tasks.done(conn, args.id, now, days.lived_day(now))
    print(f"task {args.id} done" + (f"; next one is task {following}" if following else ""))
    return 0


def cmd_task_move(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    today = days.lived_day(_now())
    due = None if args.day == "someday" else days.parse_day(args.day, today)
    tasks.move(conn, args.id, due)
    print(f"task {args.id} moved to {_short(due.isoformat()) if due else 'someday'}")
    return 0


def cmd_task_drop(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    tasks.drop(conn, args.id)
    print(f"task {args.id} dropped")
    return 0


QUICK_PROMPT = "New task   (#project  @tomorrow  @fri  @daily)"


def quick_add(conn, now: datetime, run: Run = run_command) -> str | None:
    """Ask for one task in a small window and store it. Returns what to tell the person."""
    code, text = run(["zenity", "--entry", "--title=Overview", f"--text={QUICK_PROMPT}"])
    if code != 0 or not text.strip():
        return None
    try:
        task_id, entry = add_from_text(conn, text, now)
    except tasks.TaskError as exc:
        return f"Not added: {exc}"
    return f"Task {task_id}: {describe(entry)}"


def cmd_task_quick(args: argparse.Namespace, run: Run = run_command) -> int:
    """The hotkey's command: there is no terminal, so the answer is a notification."""
    conn = db.open(load_config().db_path)
    message = quick_add(conn, _now(), run)
    if message:
        run(["notify-send", "--app-name=Overview", "Overview", message])
    return 0


SYMBOLS = {"kept": "✓", "broken": "✗", "missed": "–", "open": "○"}
LEGEND = "✓ kept  ✗ broken  – not answered  ○ today, open"


def describe_habit(item: habits.Progress, today: date, width: int = 21) -> list[str]:
    """A habit in a few lines: where it stands today, its streak and its last days."""
    habit = item.habit
    where = habit.kind
    if habit.challenge:
        if item.day_number:
            where += f", {habit.challenge}: day {item.day_number} of {item.total_days}"
        elif today < habit.first_day:
            where += f", {habit.challenge}: starts {_short(habit.first_day.isoformat())}"
        else:
            where += f", {habit.challenge}: finished"
    lines = [f"{habit.name}  ({where})"]
    if item.states:
        now = item.state(today)
        status = f"today {now.status}" if now else "over"
        lines.append(
            f"  {status}   streak {item.streak}   best {item.best}"
            f"   kept {item.kept}   failed {item.failed}"
        )
        lines.append("  " + " ".join(SYMBOLS[s.status] for s in item.states[-width:]))
    if habit.watches:
        lines.append(
            f"  laptop: more than {habit.limit_minutes} min a day on "
            f"{', '.join(habit.watches)} breaks the day"
        )
    return lines


def cmd_habit_list(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    today = days.lived_day(_now())
    items = habits.report(conn, today)
    for item in items:
        print("\n".join(describe_habit(item, today)))
    if items:
        print(f"\n{LEGEND}")
    else:
        print("no habits: add one with `overview habit add <name>`")
    return 0


def cmd_habit_add(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    today = days.lived_day(_now())
    start = None if args.challenge else days.parse_day(args.start or "today", today)
    habit_id = habits.add(
        conn,
        args.name,
        kind="avoid" if args.avoid or args.watch else "do",
        challenge=args.challenge,
        start=start,
        watches=tuple(args.watch or ()),
        limit_minutes=args.limit,
    )
    print(
        "\n".join(describe_habit(habits.progress(conn, habits.get(conn, habit_id), today), today))
    )
    return 0


def cmd_habit_remove(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    habit = habits.remove(conn, args.name)
    print(f"habit {habit.name!r} removed with its answers")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    now = _now()
    today = days.lived_day(now)
    habit = habits.find(conn, args.habit)
    day = days.parse_day(args.day, today, past=True)
    kept = None if args.clear else not args.no
    habits.answer(conn, habit, day, kept, now, today)
    item = habits.progress(conn, habit, today)
    state = item.state(day)
    print(
        f"{habit.name}, {_short(day.isoformat())}: {state.status} {SYMBOLS[state.status]}"
        f"   streak {item.streak}"
    )
    return 0


def cmd_challenge_start(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    today = days.lived_day(_now())
    start = days.parse_day(args.day, today)
    habits.start_challenge(conn, args.name, start, args.days)
    last = start + timedelta(days=args.days - 1)
    print(
        f"{args.name}: day 1 is {_short(start.isoformat())}, day {args.days} is"
        f" {_short(last.isoformat())}; add habits with"
        f" `overview habit add <name> --challenge {args.name!r}`"
    )
    return 0


def cmd_brief(args: argparse.Namespace, run: Run = run_command) -> int:
    conn = db.open(load_config().db_path)
    now = _now()
    brief = daily.brief(conn, now)
    if not args.notify:
        print(brief.text())
        return 0
    today = days.lived_day(now)
    if not daily.claim_brief(conn, today, now):
        return 0
    # Omarchy's notification shell shows a normal notification for at most 30 s and
    # takes "never expire" as its 8 s default; afterwards the brief is in its history.
    code, output = run(
        [
            "notify-send",
            "--app-name=Overview",
            "--expire-time=30000",
            brief.title,
            "\n".join(brief.lines),
        ]
    )
    if code != 0:
        daily.release_brief(conn, today)
        detail = output.strip().splitlines()[:1]
        print(f"brief: notify-send failed: {detail[0] if detail else code}", file=sys.stderr)
        return 1
    return 0


def cmd_notify(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    now = _now()
    if args.dry_run:
        for notice in notify.due(conn, now):
            print(f"{notice.title}: {notice.body} [{notice.button}]")
        return 0
    notify.run(conn, now)
    return 0


def cmd_today(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    now = _now()
    today = days.lived_day(now)
    items = habits.report(conn, today)
    title = today.strftime("%A %-d %B")
    challenge = daily.challenge_line(items)
    print(f"{title} · {challenge}" if challenge else title)
    current = [i for i in items if i.state(today)]
    if current:
        print("\nHabits")
        for item in current:
            state = item.state(today)
            laptop = f"   laptop {state.minutes:.0f} min" if item.habit.watches else ""
            print(
                f"  {SYMBOLS[state.status]} {item.habit.name:<24} {state.status:<7}"
                f"  streak {item.streak}{laptop}"
            )
    due = [r for r in tasks.open_tasks(conn, today) if r["when"] in ("overdue", "today")]
    print("\nTasks")
    for row in due:
        print(f"  {row['when']:<8} {row['id']:>4}  {describe(row)}")
    if not due:
        print("  nothing due")
    print("\n" + daily.numbers_line("So far", daily.numbers(conn, today)))
    return 0


def cmd_evening(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    daily.evening(conn, _now(), input, print)
    return 0


def cmd_hotkey(args: argparse.Namespace) -> int:
    """Print the shell command a key binding runs to open the task window."""
    print(release.Launch(Path(sys.executable), load_config().data_dir).command("task quick"))
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    task = sub.add_parser("task", help="tasks: add, list, done, move, drop")
    task_sub = task.add_subparsers(dest="task_command", required=True)
    add = task_sub.add_parser(
        "add", help="add a task: words, #project, @day (tomorrow, fri, +3) and @daily"
    )
    add.add_argument("text", nargs="+")
    add.set_defaults(func=cmd_task_add)
    task_sub.add_parser("list", help="open tasks, most urgent first").set_defaults(
        func=cmd_task_list
    )
    for name, func, text in (
        ("done", cmd_task_done, "mark a task done"),
        ("drop", cmd_task_drop, "delete a task"),
    ):
        command = task_sub.add_parser(name, help=text)
        command.add_argument("id", type=int)
        command.set_defaults(func=func)
    move = task_sub.add_parser("move", help="give a task another due day, or `someday`")
    move.add_argument("id", type=int)
    move.add_argument("day")
    move.set_defaults(func=cmd_task_move)
    task_sub.add_parser(
        "quick", help="ask for a task in a small window (bound to a key)"
    ).set_defaults(func=cmd_task_quick)

    habit = sub.add_parser("habit", help="habits: add, list, remove")
    habit_sub = habit.add_subparsers(dest="habit_command", required=True)
    habit_sub.add_parser("list", help="every habit with its streak and last days").set_defaults(
        func=cmd_habit_list
    )
    add = habit_sub.add_parser("add", help="add a habit to a challenge or from a start day")
    add.add_argument("name")
    add.add_argument("--challenge", help="the challenge it belongs to")
    add.add_argument("--start", help="first day when it is in no challenge (default today)")
    add.add_argument("--avoid", action="store_true", help="something to stay away from")
    add.add_argument(
        "--watch", action="append", help="a site or site/path the laptop watches (avoid habits)"
    )
    add.add_argument(
        "--limit", type=int, default=5, help="minutes a day on watched pages before it breaks"
    )
    add.set_defaults(func=cmd_habit_add)
    remove = habit_sub.add_parser("remove", help="delete a habit and its answers")
    remove.add_argument("name")
    remove.set_defaults(func=cmd_habit_remove)

    check = sub.add_parser("check", help="answer a habit for a day: kept, or --no")
    check.add_argument("habit", nargs="?", help="name, its start, or id (none: the only habit)")
    check.add_argument("--no", action="store_true", help="not kept: the day gets a cross")
    check.add_argument("--clear", action="store_true", help="take the answer back")
    check.add_argument("--day", default="today", help="today, yesterday, a weekday or a date")
    check.set_defaults(func=cmd_check)

    brief = sub.add_parser("brief", help="the morning brief: yesterday, habits, tasks, quota")
    brief.add_argument(
        "--notify", action="store_true", help="as a notification, once a day (the watcher's use)"
    )
    brief.set_defaults(func=cmd_brief)
    notices = sub.add_parser(
        "notify", help="say what is new on the desktop, each thing once (the watcher runs it)"
    )
    notices.add_argument("--dry-run", action="store_true", help="print it, say nothing")
    notices.set_defaults(func=cmd_notify)
    sub.add_parser("today", help="today's habits, tasks due and numbers so far").set_defaults(
        func=cmd_today
    )
    sub.add_parser(
        "evening", help="close the day: answer habits, settle tasks, plan tomorrow"
    ).set_defaults(func=cmd_evening)
    sub.add_parser(
        "hotkey", help="print the command a key binding runs for the task window"
    ).set_defaults(func=cmd_hotkey)

    challenge = sub.add_parser("challenge", help="a stretch of days for habits")
    challenge_sub = challenge.add_subparsers(dest="challenge_command", required=True)
    start = challenge_sub.add_parser("start", help="create a challenge or move its first day")
    start.add_argument("name")
    start.add_argument("--day", default="today", help="day 1 (default today)")
    start.add_argument("--days", type=int, default=90, help="length in days (default 90)")
    start.set_defaults(func=cmd_challenge_start)
