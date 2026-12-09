"""Run `overview collect` on a schedule with a systemd user timer.

The service runs the deployed copy of the last commit (see release.py), never the
checkout. systemd never starts a oneshot service that is still running, so two
collections cannot overlap. The timer fires at fixed clock times.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from overview.release import Launch

NAME = "overview-collect"
Systemctl = Callable[[Sequence[str]], None]


class TimerError(Exception):
    """The timer could not be installed or removed; the message says why."""


def unit_dir() -> Path:
    return Path.home() / ".config" / "systemd" / "user"


def systemctl(args: Sequence[str]) -> None:
    try:
        done = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise TimerError("systemctl not found: this command needs systemd") from exc
    if done.returncode != 0:
        raise TimerError(f"systemctl --user {' '.join(args)}: {done.stderr.strip()}")


def unit_files(launch: Launch, every_minutes: int) -> dict[str, str]:
    """File name to content for the service and its timer."""
    if not 1 <= every_minutes <= 59:
        raise TimerError("--every must be between 1 and 59 minutes")
    service = (
        "[Unit]\n"
        "Description=Overview dashboard: read every source once\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n" + launch.service_lines("collect") + "TimeoutStartSec=5min\n"
        "Nice=10\n"
    )
    timer = (
        "[Unit]\n"
        f"Description=Overview dashboard: collect every {every_minutes} min\n"
        "\n"
        "[Timer]\n"
        # Clock times, not "N minutes after the last run": the schedule must not depend
        # on whether the last run succeeded.
        f"OnCalendar=*:0/{every_minutes}\n"
        "Persistent=true\n"
        "AccuracySec=1min\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return {f"{NAME}.service": service, f"{NAME}.timer": timer}


def install(
    launch: Launch, every_minutes: int, directory: Path, run: Systemctl = systemctl
) -> list[Path]:
    """Write both units, then enable and start the timer. Safe to repeat."""
    files = unit_files(launch, every_minutes)
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8")
        written.append(directory / name)
    run(["daemon-reload"])
    run(["enable", f"{NAME}.timer"])
    # restart, not start: a changed interval only applies to a timer that is started again.
    run(["restart", f"{NAME}.timer"])
    return written


def remove(directory: Path, run: Systemctl = systemctl) -> list[Path]:
    """Stop the timer and delete both units. Returns the files that existed."""
    paths = [directory / f"{NAME}.timer", directory / f"{NAME}.service"]
    existing = [p for p in paths if p.exists()]
    if existing:
        run(["disable", "--now", f"{NAME}.timer"])
        for path in existing:
            path.unlink()
        run(["daemon-reload"])
    return existing


def installed_interval(directory: Path) -> int | None:
    """Minutes between runs of the installed timer, or None when there is none."""
    try:
        text = (directory / f"{NAME}.timer").read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        minutes = line.removeprefix("OnCalendar=*:0/")
        if minutes != line and minutes.isdigit():
            return int(minutes)
    return None
