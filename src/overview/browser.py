"""The Chromium that browser-driven readers use, and the profiles that keep a sign-in."""

from __future__ import annotations

from pathlib import Path

from overview.config import Config

CHROMIUM = "/usr/bin/chromium"


def profile(cfg: Config, name: str) -> Path:
    """The Chromium profile folder that keeps one sign-in. It holds session cookies, so it
    is readable by its owner alone."""
    folder = cfg.data_dir / "browser" / name
    folder.mkdir(parents=True, exist_ok=True)
    for path in (folder.parent, folder):
        path.chmod(0o700)
    return folder
