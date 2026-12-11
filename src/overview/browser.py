"""The Chromium that browser-driven readers use, and the profiles that keep a sign-in."""

from __future__ import annotations

from pathlib import Path

from overview.config import Config

SYSTEM_CHROMIUM = Path("/usr/bin/chromium")
# The distribution's Chromium when there is one; otherwise None, and Playwright starts the
# Chromium it downloaded itself (`uv run playwright install chromium`).
CHROMIUM = str(SYSTEM_CHROMIUM) if SYSTEM_CHROMIUM.exists() else None


def profile(cfg: Config, name: str) -> Path:
    """The Chromium profile folder that keeps one sign-in. It holds session cookies, so it
    is readable by its owner alone."""
    folder = cfg.data_dir / "browser" / name
    folder.mkdir(parents=True, exist_ok=True)
    for path in (folder.parent, folder):
        path.chmod(0o700)
    return folder
