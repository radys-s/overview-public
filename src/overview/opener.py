"""The Overview pages in their own window: open one, or bring the open one forward.

The pages come from the web service (`overview serve`) on 127.0.0.1. The window is a
browser app window started by Omarchy's `omarchy-launch-webapp`. Hyprland lists it under a
class made from the address, so a second open focuses that window instead of stacking a
new one.
"""

from __future__ import annotations

import json
import re
import subprocess
import urllib.request
from collections.abc import Callable, Sequence

from overview import system

URL = "http://127.0.0.1:8765/"
HEALTH = URL + "api/health"
# A browser names an app window's class after its address: "chrome-127.0.0.1__-Default".
WINDOW_MARK = "127.0.0.1__"
LAUNCHERS = (("omarchy-launch-webapp", URL), ("xdg-open", URL))
# A launcher that is still running after this long has shown its window.
LAUNCH_WAIT = 3.0
# A window address as Hyprland prints it; it goes into Lua code, so nothing else may.
ADDRESS = re.compile(r"0x[0-9a-fA-F]+")


def server_up(timeout: float = 2.0) -> bool:
    """Whether the pages answer. A refused connection, a timeout or an error status is no."""
    try:
        with urllib.request.urlopen(HEALTH, timeout=timeout) as response:
            return response.status == 200
    except (OSError, ValueError):
        return False


def find_window(clients: Sequence[dict]) -> str | None:
    """The address of an open Overview window in `hyprctl clients -j` output."""
    for client in clients:
        names = (str(client.get("class", "")), str(client.get("initialClass", "")))
        if any(WINDOW_MARK in name for name in names) and client.get("address"):
            return str(client["address"])
    return None


def hypr_clients() -> list[dict]:
    """Hyprland's windows; none when hyprctl is missing or fails."""
    try:
        done = subprocess.run(
            ["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=5
        )
        found = json.loads(done.stdout) if done.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    return found if isinstance(found, list) else []


def _active() -> str | None:
    """The address of the focused window, or None when hyprctl cannot say."""
    try:
        done = subprocess.run(
            ["hyprctl", "activewindow", "-j"], capture_output=True, text=True, timeout=5
        )
        found = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return found.get("address") if isinstance(found, dict) else None


def focus(address: str) -> bool:
    """Bring a window forward, and check that it came: a Hyprland with a Lua config answers
    "ok" to `hyprctl dispatch` and leaves the focus where it was. Its Lua goes through
    `hyprctl eval`; an older Hyprland takes the classic dispatcher."""
    if not ADDRESS.fullmatch(address):
        return False
    for argv in (
        ["hyprctl", "eval", f"hl.dispatch(hl.dsp.focus({{ window = 'address:{address}' }}))"],
        ["hyprctl", "dispatch", "focuswindow", f"address:{address}"],
    ):
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if done.returncode == 0 and done.stdout.strip() == "ok" and _active() == address:
            return True
    return False


def launch(wait: float = LAUNCH_WAIT) -> bool:
    """Start a window with the first launcher that exists.

    Success is a launcher still running after `wait`, or one that finished without an
    error: it may hand the window to a browser that already runs and exit. Away from
    Linux the default browser opens a tab.
    """
    if system.current() != "linux":
        return system.open_url(URL)
    for argv in LAUNCHERS:
        try:
            child = subprocess.Popen(
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            continue
        try:
            return child.wait(timeout=wait) == 0
        except subprocess.TimeoutExpired:
            return True
    return False


def open_window(
    clients: Callable[[], Sequence[dict]] = hypr_clients,
    focus_window: Callable[[str], bool] = focus,
    start: Callable[[], bool] = launch,
) -> bool:
    """Bring the open window forward, or start one. False when neither worked."""
    address = find_window(clients())
    if address is not None and focus_window(address):
        return True
    return start()
