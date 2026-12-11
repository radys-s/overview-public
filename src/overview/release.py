"""The code the background services run: a copy of the last commit, never the checkout.

The collection timer and the watcher start `python -m overview.cli` on their own. Pointed
at the checkout, they would run whatever is in it at that moment, half-edited collectors
and draft migrations included. `deploy` copies `src/` as committed at HEAD to
`<data dir>/releases/<commit>/` and switches `releases/current` to it in one step. The
services put `releases/current/src` first on the import path; third-party packages still
come from the checkout's virtual environment.
"""

from __future__ import annotations

import io
import os
import shlex
import shutil
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path

KEEP = 3


class ReleaseError(RuntimeError):
    """Nothing was deployed; the message says why."""


def checkout() -> Path:
    """The repository this module was loaded from."""
    return Path(__file__).resolve().parents[2]


def root(data_dir: Path) -> Path:
    return data_dir / "releases"


def current_src(data_dir: Path) -> Path:
    """What the services import. The path stays the same; a deploy changes where it leads."""
    return root(data_dir) / "current" / "src"


def deployed(data_dir: Path) -> str | None:
    """The commit the services run, or None before the first deploy."""
    link = root(data_dir) / "current"
    if not (link.is_symlink() or link.is_junction()):
        return None
    return Path(os.readlink(link)).name


def _unit_text(path: Path) -> str:
    """A path the way a systemd unit file needs it: `%` doubled."""
    return str(path).replace("%", "%%")


@dataclass(frozen=True)
class Launch:
    """How a service starts `overview`: this Python, importing the deployed copy."""

    python: Path
    data_dir: Path

    def service_lines(self, command: str) -> str:
        """The [Service] lines that run `overview <command>`.

        `-P` keeps the service's working directory off the import path, so only the
        deployed copy can provide `overview`.
        """
        src = _unit_text(current_src(self.data_dir))
        return (
            f'Environment="PYTHONPATH={src}"\n'
            f'ExecStart="{_unit_text(self.python)}" -P -m overview.cli {command}\n'
        )

    def command(self, args: str) -> str:
        """A shell command line that runs `overview <args>`, for a key binding."""
        src = shlex.quote(str(current_src(self.data_dir)))
        return f"env PYTHONPATH={src} {shlex.quote(str(self.python))} -P -m overview.cli {args}"


def _git(repo: Path, *args: str) -> bytes:
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=60)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise ReleaseError(f"git could not run: {type(exc).__name__}") from None
    if done.returncode != 0:
        lines = done.stderr.decode(errors="replace").strip().splitlines()
        raise ReleaseError(f"git {args[0]} in {repo}: {lines[0] if lines else 'failed'}")
    return done.stdout


def deploy(repo: Path, data_dir: Path) -> tuple[str, bool]:
    """Copy `src/` of HEAD and make it current.

    Returns the commit, and whether `src/` in the checkout has changes that were left out.
    """
    top = _git(repo, "rev-parse", "--show-toplevel").decode().strip()
    if Path(top).resolve() != repo.resolve():
        raise ReleaseError(f"{repo} is not the top folder of a git checkout")
    sha = _git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    base = root(data_dir)
    target = base / sha
    if not target.is_dir():
        partial = base / f".{sha}.partial"
        shutil.rmtree(partial, ignore_errors=True)
        partial.mkdir(parents=True)
        archive = _git(repo, "archive", "--format=tar", sha, "src")
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(partial, filter="data")
        partial.rename(target)
    os.utime(target)
    switch(base, sha)
    _prune(base, sha)
    dirty = _git(repo, "status", "--porcelain", "--", "src").strip()
    return sha, bool(dirty)


def switch(base: Path, sha: str, windows: bool = os.name == "nt") -> None:
    """Point `current` at a release. A symlink swaps in one step; Windows makes a symlink
    only for an administrator, so there `current` is a directory junction, replaced."""
    current = base / "current"
    if windows:
        import _winapi  # noqa: PLC0415 (Windows only)

        if current.is_junction():
            os.rmdir(current)
        _winapi.CreateJunction(str(base / sha), str(current))
        return
    link = base / ".current.new"
    link.unlink(missing_ok=True)
    link.symlink_to(sha)
    os.replace(link, current)


def _prune(base: Path, current: str) -> None:
    """Delete all but the newest KEEP releases. The current one always stays."""
    releases = sorted(
        (
            p
            for p in base.iterdir()
            if p.is_dir() and not p.is_symlink() and not p.is_junction() and p.name[0] != "."
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in releases[KEEP:]:
        if old.name != current:
            shutil.rmtree(old)
