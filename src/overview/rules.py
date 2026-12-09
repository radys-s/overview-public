"""Rules a person sets: this site, app or title text belongs to that project or group."""

from __future__ import annotations

import sqlite3

GROUPS = ("learning", "entertainment", "communication", "other")
# What a person calls a rule's kind, and what the tables call it.
KINDS = {"site": "domain", "app": "window_class", "title": "window_title"}


class RuleError(ValueError):
    """The rule cannot be stored; the message says why."""


def _clean(kind: str, pattern: str) -> tuple[str, str]:
    if kind not in KINDS:
        raise RuleError(f"kind must be one of {', '.join(KINDS)}, got {kind!r}")
    text = pattern.strip()
    if kind == "site":
        text = text.lower()
        for prefix in ("https://", "http://", "www."):
            text = text.removeprefix(prefix)
        text = text.strip("/")
        if "/" in text or any(c.isspace() for c in text):
            raise RuleError(f"{pattern!r} is not a site: a rule takes a site like youtube.com")
    if not text:
        raise RuleError("the pattern is empty")
    return KINDS[kind], text


def clear(conn: sqlite3.Connection, kind: str, pattern: str) -> int:
    """Remove the rule for this site, app or title. Returns how many rules went."""
    column, text = _clean(kind, pattern)
    gone = 0
    for table in ("project_rules", "group_rules"):
        gone += conn.execute(
            f"DELETE FROM {table} WHERE kind = ? AND lower(pattern) = lower(?)", (column, text)
        ).rowcount
    return gone


def assign(
    conn: sqlite3.Connection,
    kind: str,
    pattern: str,
    *,
    project: str | None = None,
    group: str | None = None,
) -> None:
    """Give a site, app or title text to a project (by slug) or to a group.

    A pattern has one owner: assigning it again moves it.
    """
    if (project is None) == (group is None):
        raise RuleError("name a project or a group, not both and not neither")
    column, text = _clean(kind, pattern)
    if group is not None and group not in GROUPS:
        raise RuleError(f"group must be one of {', '.join(GROUPS)}, got {group!r}")
    project_id = None
    if project is not None:
        row = conn.execute("SELECT id FROM projects WHERE slug = ?", (project,)).fetchone()
        if row is None:
            raise RuleError(f"no project with the slug {project!r}; see `overview projects list`")
        project_id = row["id"]
    conn.execute("BEGIN")
    try:
        clear(conn, kind, pattern)
        if project_id is not None:
            conn.execute(
                "INSERT INTO project_rules (project_id, kind, pattern) VALUES (?, ?, ?)",
                (project_id, column, text),
            )
        else:
            conn.execute(
                "INSERT INTO group_rules (kind, pattern, time_group) VALUES (?, ?, ?)",
                (column, text, group),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
