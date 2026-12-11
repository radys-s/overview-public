"""Install and remove systemd user services: ActivityWatch, the window watcher, and the
web service that serves the Overview pages and API on 127.0.0.1.

Also manages an XDG autostart override (`aw-qt.desktop` with `Hidden=true`) so
ActivityWatch's own login launcher does not start a second server or tray icon.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from overview.release import Launch

ACTIVITYWATCH = "overview-activitywatch.service"
WATCHER = "overview-watcher.service"
WEB = "overview-web.service"
UNITS = (ACTIVITYWATCH, WATCHER, WEB)
# The services that run our own code: a deploy restarts them onto the new release.
OWN_CODE = (WATCHER, WEB)
AUTOSTART_FILE = "aw-qt.desktop"
AUTOSTART_MARKER = "# Written by `overview watcher install`; delete to start aw-qt at login again."
AUTOSTART_CONTENT = f"[Desktop Entry]\nHidden=true\n{AUTOSTART_MARKER}\n"
Systemctl = Callable[[Sequence[str]], None]


class ServiceError(Exception):
    """The services could not be installed or removed; the message says why."""


def unit_dir() -> Path:
    return Path.home() / ".config" / "systemd" / "user"


def autostart_dir() -> Path:
    return Path.home() / ".config" / "autostart"


def systemctl(args: Sequence[str]) -> None:
    try:
        done = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise ServiceError("systemctl not found: this command needs systemd") from exc
    if done.returncode != 0:
        raise ServiceError(f"systemctl --user {' '.join(args)}: {done.stderr.strip()}")


def systemctl_quiet(args: Sequence[str]) -> None:
    try:
        subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise ServiceError("systemctl not found: this command needs systemd") from exc


def state(unit: str) -> str:
    """What systemd says about a unit: "active", "inactive", "failed", ..."""
    try:
        done = subprocess.run(
            ["systemctl", "--user", "is-active", unit], capture_output=True, text=True
        )
    except FileNotFoundError as exc:
        raise ServiceError("systemctl not found: this command needs systemd") from exc
    return done.stdout.strip() or "unknown"


def unit_files(launch: Launch, aw_server: Path) -> dict[str, str]:
    """File name to content for the ActivityWatch server, watcher and web services."""
    aw_executable = str(aw_server).replace("%", "%%")
    activitywatch = (
        "[Unit]\n"
        "Description=Overview dashboard: ActivityWatch server\n"
        "\n"
        "[Service]\n"
        f'ExecStart="{aw_executable}" --host 127.0.0.1 --port 5600 --no-legacy-import\n'
        "Restart=on-failure\n"
        "RestartSec=5\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    watcher = (
        "[Unit]\n"
        "Description=Overview dashboard: window and idle watcher\n"
        "PartOf=graphical-session.target\n"
        f"After=graphical-session.target {ACTIVITYWATCH}\n"
        f"Wants={ACTIVITYWATCH}\n"
        "\n"
        "[Service]\n" + launch.service_lines("watcher run") + "Restart=on-failure\n"
        "RestartSec=10\n"
        "\n"
        "[Install]\n"
        "WantedBy=graphical-session.target\n"
    )
    web = (
        "[Unit]\n"
        "Description=Overview dashboard: pages and API on 127.0.0.1:8765\n"
        "\n"
        "[Service]\n" + launch.service_lines("serve") + "Restart=on-failure\n"
        "RestartSec=5\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    return {ACTIVITYWATCH: activitywatch, WATCHER: watcher, WEB: web}


def _is_our_override(path: Path) -> bool:
    """True for the file this module wrote. A link is never ours: it leads somewhere else."""
    if path.is_symlink():
        return False
    try:
        return AUTOSTART_MARKER in path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return False


def _is_free(path: Path) -> bool:
    return not path.exists() and not path.is_symlink()


def install(
    launch: Launch,
    aw_server: Path,
    units: Path,
    autostart: Path,
    run: Systemctl = systemctl,
    run_quiet: Systemctl = systemctl_quiet,
    watcher: bool = True,
) -> list[Path]:
    """Write the units and the autostart override, then enable and restart. Safe to repeat.

    Without `watcher` (no Hyprland), ActivityWatch's own aw-qt keeps running its server
    and stock window and AFK watchers, so its autostart stays and only the pages are ours.
    """
    files = unit_files(launch, aw_server)
    if not watcher:
        files = {WEB: files[WEB]}
    units.mkdir(parents=True, exist_ok=True)
    autostart.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in files.items():
        path = units / name
        path.write_text(text, encoding="utf-8")
        written.append(path)

    override = autostart / AUTOSTART_FILE
    if watcher and (_is_free(override) or _is_our_override(override)):
        override.write_text(AUTOSTART_CONTENT, encoding="utf-8")
        written.append(override)

    run(["daemon-reload"])
    if watcher:
        run_quiet(["stop", r"app-aw\x2dqt@autostart.service"])
    run(["enable", *files])
    run(["restart", *files])
    return written


def remove(units: Path, autostart: Path, run: Systemctl = systemctl) -> list[Path]:
    """Stop and delete the units and our autostart override. Returns removed paths."""
    paths = [units / name for name in UNITS]
    existing = [p for p in paths if p.exists()]
    if existing:
        # Only the units that are there: systemd refuses to disable one it has no file for.
        run(["disable", "--now", *(p.name for p in existing)])
        for path in existing:
            path.unlink()
        run(["daemon-reload"])

    removed = list(existing)
    override = autostart / AUTOSTART_FILE
    if _is_our_override(override):
        override.unlink()
        removed.append(override)
    return removed
