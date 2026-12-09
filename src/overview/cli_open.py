"""Showing the Overview pages: on request, and once a day at the first use of the computer."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable

from overview import cli_day, daily, days, db, opener
from overview.cli_day import Run, run_command
from overview.config import load_config

DOWN = "The Overview pages do not answer on 127.0.0.1:8765; `overview watcher install` starts them."


def cmd_open(
    args: argparse.Namespace,
    run: Run = run_command,
    server: Callable[[], bool] = opener.server_up,
    window: Callable[[], bool] = opener.open_window,
) -> int:
    """Open the pages, or focus the window that shows them."""
    if not server():
        # Started from a key or the launcher, the terminal is not there to show an error.
        run(["notify-send", "--app-name=Overview", "Overview is not running", DOWN])
        print(f"open: {DOWN}", file=sys.stderr)
        return 1
    if window():
        return 0
    print("open: no window could be opened or focused", file=sys.stderr)
    return 1


def cmd_morning(
    args: argparse.Namespace,
    run: Run = run_command,
    server: Callable[[], bool] = opener.server_up,
    window: Callable[[], bool] = opener.open_window,
) -> int:
    """What the watcher starts at the first input of a lived day: the Today page in its
    window, or the brief as a notification when the pages cannot be shown. Once a day."""
    conn = db.open(load_config().db_path)
    now = cli_day._now()
    today = days.lived_day(now)
    if not daily.claim_brief(conn, today, now):
        return 0
    if server() and window():
        return 0
    daily.release_brief(conn, today)
    return cli_day.cmd_brief(argparse.Namespace(notify=True), run)


def register(sub: argparse._SubParsersAction) -> None:
    sub.add_parser(
        "open", help="show the Overview pages in their own window (or focus it)"
    ).set_defaults(func=cmd_open)
    sub.add_parser(
        "morning",
        help="once a day: the Today page, or the brief as a notification (the watcher runs it)",
    ).set_defaults(func=cmd_morning)
