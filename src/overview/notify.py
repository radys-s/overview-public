"""What Overview says on the desktop: each thing once, while someone is at the keyboard.

The watcher starts `overview notify` every few minutes when there is input and the screen
is not locked. A notice has one button: it opens the conversation in Gmail, or the Overview
window. Nothing is said between 22:00 and 07:00; what came up then is said in the morning
if it still holds.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo
from html import escape

from overview import days, habits, pages, tasks
from overview.collectors import iso, mail

QUIET_FROM, QUIET_TO = time(22, 0), time(7, 0)
CLOSE_AT, HABITS_AT = time(18, 0), time(21, 0)
# A mail older than this is in Needs you and no longer news.
MAIL_FRESH = timedelta(hours=18)
# More than this many of one kind at once are said in one notice.
TOGETHER = 3
PLAN_USED_UP = 99.5
PLAN_UNUSED = 30.0
KEEP = timedelta(days=60)
SHOWN_MS = 20_000
GMAIL = "https://mail.google.com/"
PRESSED = "default"


@dataclass(frozen=True)
class Notice:
    keys: tuple[str, ...]  # what it is about; a key is said once
    title: str
    body: str
    link: str | None = None  # what the button opens; None is the Overview window

    @property
    def button(self) -> str:
        return "Open in Gmail" if self.link else "Open Overview"


def quiet(now: datetime, tz: tzinfo | None = None) -> bool:
    at = now.astimezone(tz).time()
    return at >= QUIET_FROM or at < QUIET_TO


def _names(names: list[str]) -> str:
    """Up to three names, then how many more."""
    shown, rest = names[:TOGETHER], len(names) - TOGETHER
    return ", ".join(shown) + (f" and {rest} more" if rest > 0 else "")


def mail_notices(conn: sqlite3.Connection, now: datetime, said: set[str]) -> list[Notice]:
    fresh = iso(now - MAIL_FRESH)
    rows = [
        r
        for r in mail.waiting(conn, now)
        if r["received_at"] >= fresh and f"mail|{r['message_key']}" not in said
    ]
    if len(rows) > TOGETHER:
        senders = list(dict.fromkeys(r["sender"] for r in rows))
        keys = tuple(f"mail|{r['message_key']}" for r in rows)
        return [Notice(keys, f"{len(rows)} mails to answer", _names(senders), GMAIL)]
    return [
        Notice(
            (f"mail|{r['message_key']}",),
            f"Mail from {r['sender']}",
            f"{r['subject']} ({r['account']})",
            r["link"] or GMAIL,
        )
        for r in rows
    ]


def day_notices(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None) -> list[Notice]:
    local = now.astimezone(tz)
    today = days.lived_day(now, tz)
    # After midnight the lived day is still yesterday's, and its evening is over.
    if local.date() != today:
        return []
    notices = []
    if local.time() >= CLOSE_AT:
        due = sum(t["when"] in ("overdue", "today") for t in tasks.open_tasks(conn, today))
        left = f"{due} task{'s' if due != 1 else ''} due {'is' if due == 1 else 'are'} still open. "
        notices.append(
            Notice(
                (f"close|{today}",),
                "Time to close the day",
                (left if due else "") + "Settle what is left and plan tomorrow.",
            )
        )
    if local.time() >= HABITS_AT:
        waiting = [
            p.habit.name
            for p in habits.report(conn, today, tz)
            if (state := p.state(today)) and state.status == "open"
        ]
        if waiting:
            what = waiting[0] if len(waiting) == 1 else f"{len(waiting)} habits"
            verb = "is" if len(waiting) == 1 else "are"
            notices.append(
                Notice(
                    (f"habits|{today}",),
                    f"{what} {verb} not answered",
                    "Answer on Today before the day ends at 04:00.",
                )
            )
    return notices


def plan_notices(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None) -> list[Notice]:
    notices = []
    for a in pages.quota_alerts(conn, now, tz):
        key = (f"plan|{a['key']}",)
        if a["state"] == "full" and a["used"] >= PLAN_USED_UP:
            notices.append(Notice(key, f"{a['name']} is used up", f"It {a['when']}."))
        elif a["state"] == "unused" and 100 - a["used"] >= PLAN_UNUSED:
            left = pages.percent(100 - a["used"])
            notices.append(
                Notice(key, f"{a['name']}: {left} unused", f"It {a['when']}. Use it or lose it.")
            )
    return notices


def due(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> list[Notice]:
    """What there is to say now and was not said yet."""
    said = {row[0] for row in conn.execute("SELECT notice_key FROM notices")}
    plans = [n for n in plan_notices(conn, now, tz) if n.keys[0] not in said]
    if len(plans) > TOGETHER:
        keys = tuple(key for n in plans for key in n.keys)
        plans = [Notice(keys, f"{len(plans)} plans want a look", _names([n.title for n in plans]))]
    rest = [n for n in day_notices(conn, now, tz) if n.keys[0] not in said]
    return [*mail_notices(conn, now, said), *rest, *plans]


def show(notice: Notice) -> bool | None:
    """Show one notice and wait until it closes. True when its button was pressed, None
    when it could not be shown."""
    argv = [
        "notify-send",
        "--app-name=Overview",
        f"--expire-time={SHOWN_MS}",
        f"--action={PRESSED}={notice.button}",
        notice.title,
        # The notification shell reads the body as markup.
        escape(notice.body, quote=False),
    ]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=SHOWN_MS / 1000 + 30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip() == PRESSED


def open_link(link: str | None) -> None:
    """The conversation in the default browser, or the Overview window."""
    argv = ["xdg-open", link] if link else [sys.executable, "-P", "-m", "overview.cli", "open"]
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    except OSError as exc:
        print(f"notify: cannot open {'the link' if link else 'Overview'}: {exc}", file=sys.stderr)


def run(
    conn: sqlite3.Connection,
    now: datetime,
    tz: tzinfo | None = None,
    show: Callable[[Notice], bool | None] = show,
    open_link: Callable[[str | None], None] = open_link,
) -> int:
    """Say what is due. Returns how many notices were shown."""
    conn.execute("DELETE FROM notices WHERE sent_at < ?", (iso(now - KEEP),))
    if quiet(now, tz):
        return 0
    notices = due(conn, now, tz)
    if not notices:
        return 0
    # Claimed before showing: a second run that starts meanwhile says nothing twice.
    conn.executemany(
        "INSERT OR IGNORE INTO notices (notice_key, sent_at) VALUES (?, ?)",
        [(key, iso(now)) for n in notices for key in n.keys],
    )
    with ThreadPoolExecutor(max_workers=len(notices)) as pool:
        results = list(pool.map(show, notices))
    shown = 0
    for notice, pressed in zip(notices, results, strict=True):
        if pressed is None:
            conn.executemany(
                "DELETE FROM notices WHERE notice_key = ?", [(key,) for key in notice.keys]
            )
            continue
        shown += 1
        if pressed:
            open_link(notice.link)
    return shown
