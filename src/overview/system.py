"""What differs between Linux, macOS and Windows: where files live, how a notification is
shown and how a link is opened. Every other module asks here instead of naming a tool.
"""

from __future__ import annotations

import os
import sys
import webbrowser
from pathlib import Path
from typing import Literal

Os = Literal["linux", "macos", "windows"]


def current(platform: str = sys.platform) -> Os:
    if platform == "darwin":
        return "macos"
    if platform in ("win32", "cygwin"):
        return "windows"
    return "linux"


def config_base(env: dict[str, str] | None = None, os_name: Os | None = None) -> Path:
    """The folder that holds `overview/config.toml`."""
    env = os.environ if env is None else env
    os_name = os_name or current()
    if os_name == "windows":
        return Path(env.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    if os_name == "macos":
        return Path.home() / "Library" / "Application Support"
    return Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config").expanduser()


def data_base(env: dict[str, str] | None = None, os_name: Os | None = None) -> Path:
    """The folder that holds `overview/` with the database."""
    env = os.environ if env is None else env
    os_name = os_name or current()
    if os_name == "windows":
        return Path(env.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    if os_name == "macos":
        return Path.home() / "Library" / "Application Support"
    return Path(env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share").expanduser()


def _applescript(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _powershell(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


# A toast through the WinRT API that Windows PowerShell 5.1 ships with; no module needed.
TOAST = (
    "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,"
    "ContentType=WindowsRuntime]>$null;"
    "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(1);"
    "$t=$x.GetElementsByTagName('text');"
    "$t.Item(0).AppendChild($x.CreateTextNode({title}))>$null;"
    "$t.Item(1).AppendChild($x.CreateTextNode({body}))>$null;"
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
    "'{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\\WindowsPowerShell\\v1.0\\powershell.exe')"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($x))"
)


def notify_argv(
    title: str, body: str, expire_ms: int | None = None, os_name: Os | None = None
) -> list[str]:
    """The command that shows one notification on this system."""
    os_name = os_name or current()
    if os_name == "macos":
        script = f"display notification {_applescript(body)} with title {_applescript(title)}"
        return ["osascript", "-e", script]
    if os_name == "windows":
        script = TOAST.format(title=_powershell(title), body=_powershell(body))
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
    expire = [f"--expire-time={expire_ms}"] if expire_ms is not None else []
    return ["notify-send", "--app-name=Overview", *expire, title, body]


def open_url(url: str) -> bool:
    """The address in the default browser. False when no browser could be started."""
    return webbrowser.open(url)
