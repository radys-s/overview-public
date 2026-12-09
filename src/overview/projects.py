"""The project registry: which projects exist and which paths belong to them."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def add_project(
    conn: sqlite3.Connection,
    *,
    slug: str,
    name: str,
    area: str,
    status: str = "active",
    repo_path: Path | str | None = None,
    remote_url: str | None = None,
) -> int:
    """Insert a project, or update the one with the same slug. Returns its id."""
    conn.execute(
        "INSERT INTO projects (slug, name, area, status, repo_path, remote_url)"
        " VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (slug) DO UPDATE SET name = excluded.name, area = excluded.area,"
        " status = excluded.status, repo_path = excluded.repo_path,"
        " remote_url = excluded.remote_url",
        (slug, name, area, status, str(repo_path) if repo_path else None, remote_url),
    )
    return conn.execute("SELECT id FROM projects WHERE slug = ?", (slug,)).fetchone()["id"]


def add_path_rule(conn: sqlite3.Connection, project_id: int, path: Path | str) -> None:
    """Everything at or below `path` belongs to the project. A path has one owner."""
    conn.execute(
        "INSERT INTO project_rules (project_id, kind, pattern) VALUES (?, 'path_prefix', ?)"
        " ON CONFLICT (kind, pattern) DO UPDATE SET project_id = excluded.project_id",
        (project_id, str(path).rstrip("/")),
    )


def resolve_path(conn: sqlite3.Connection, path: Path | str | None) -> int | None:
    """The project that owns `path`: the longest path_prefix rule at or above it."""
    if not path:
        return None
    text = str(path).rstrip("/")
    row = conn.execute(
        "SELECT project_id FROM project_rules"
        " WHERE kind = 'path_prefix' AND (? = pattern OR substr(?, 1, length(pattern) + 1)"
        " = pattern || '/')"
        " ORDER BY length(pattern) DESC LIMIT 1",
        (text, text),
    ).fetchone()
    return row["project_id"] if row else None
