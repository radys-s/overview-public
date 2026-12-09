"""Fill the project registry from the folders named in the config."""

from __future__ import annotations

import re
import sqlite3
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from overview.config import Config
from overview.projects import add_path_rule, add_project

SKIPPED_NAMES = {"node_modules"}
ARCHIVE_PREFIX = "_Archiv"


@dataclass(frozen=True)
class SeedResult:
    projects: int
    rules: int


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "project"


def clean_remote(url: str | None) -> str | None:
    """Drop credentials embedded in an http(s) remote, so no token reaches the database."""
    if not url:
        return None
    return re.sub(r"^(https?://)[^/@]+@", r"\1", url.strip())


def git_remote(path: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "config", "--get", "remote.origin.url"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() or None


def _is_scannable(path: Path) -> bool:
    name = path.name
    return (
        path.is_dir()
        and not path.is_symlink()
        and not name.startswith(".")
        and name not in SKIPPED_NAMES
        and not name.endswith(".worktrees")
    )


def find_repos(root: Path, depth: int) -> list[Path]:
    """Git repositories up to `depth` levels below root. A `.git` file is a worktree, not one."""
    found: list[Path] = []

    def walk(folder: Path, level: int) -> None:
        for child in sorted(folder.iterdir()):
            if not _is_scannable(child):
                continue
            if (child / ".git").is_dir():
                found.append(child)
            elif level < depth:
                walk(child, level + 1)

    if root.is_dir() and depth >= 1:
        walk(root, 1)
    return found


def _free_slug(conn: sqlite3.Connection, name: str, repo_path: str) -> str:
    """Keep the slug a path already has; otherwise the first free one for this name."""
    row = conn.execute("SELECT slug FROM projects WHERE repo_path = ?", (repo_path,)).fetchone()
    if row:
        return row["slug"]
    base = slugify(name)
    taken = {r["slug"] for r in conn.execute("SELECT slug FROM projects")}
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


def _worktree_main_repo(folder: Path) -> str | None:
    """The main repository of the first git worktree found directly inside `folder`."""
    for child in sorted(folder.iterdir()):
        marker = child / ".git"
        if not marker.is_file():
            continue
        text = marker.read_text(encoding="utf-8", errors="replace").strip()
        if text.startswith("gitdir: ") and "/.git/worktrees/" in text:
            return text.removeprefix("gitdir: ").split("/.git/worktrees/")[0]
    return None


def seed_projects(
    conn: sqlite3.Connection, cfg: Config, remote: Callable[[Path], str | None] = git_remote
) -> SeedResult:
    """Create or update projects and their path rules. Safe to run again at any time."""
    for root in cfg.project_roots:
        if not root.path.is_dir():
            continue
        paths = [root.path] if root.mode == "self" else find_repos(root.path, root.depth)
        for path in paths:
            below_root = (root.path.name, *path.relative_to(root.path).parts)
            archived = any(part.startswith(ARCHIVE_PREFIX) for part in below_root)
            project_id = add_project(
                conn,
                slug=_free_slug(conn, path.name, str(path)),
                name=path.name,
                area=root.area,
                status="archived" if archived else "active",
                repo_path=path,
                remote_url=clean_remote(remote(path)),
            )
            add_path_rule(conn, project_id, path)
            sibling = path.with_name(path.name + ".worktrees")
            if sibling.is_dir():
                add_path_rule(conn, project_id, sibling)

    for worktree_root in cfg.worktree_roots:
        if not worktree_root.is_dir():
            continue
        for folder in sorted(p for p in worktree_root.iterdir() if p.is_dir()):
            main_repo = _worktree_main_repo(folder)
            rows = conn.execute(
                "SELECT id, repo_path FROM projects WHERE repo_path IS NOT NULL"
            ).fetchall()
            owners = [r["id"] for r in rows if r["repo_path"] == main_repo]
            if not owners:
                same_name = folder.name.lower()
                owners = [r["id"] for r in rows if Path(r["repo_path"]).name.lower() == same_name]
            if len(owners) == 1:
                add_path_rule(conn, owners[0], folder)

    for extra in cfg.extra_projects:
        project_id = add_project(conn, slug=extra.slug, name=extra.name, area=extra.area)
        for path in extra.paths:
            add_path_rule(conn, project_id, path)

    return SeedResult(
        projects=conn.execute("SELECT count(*) FROM projects").fetchone()[0],
        rules=conn.execute("SELECT count(*) FROM project_rules").fetchone()[0],
    )
