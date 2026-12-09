"""Assign computer activity (app, window title, URL) to a tracked project."""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from overview.projects import resolve_path

_T3_APP = "com.t3tools.T3Code"
_PATH_SPLIT_RE = re.compile(r'[\s"\'()\[\]:,;]+')


@dataclass(frozen=True)
class Match:
    """The attribution result for one window or tab observation."""

    project_id: int | None
    matched_by: str | None
    # The group of time outside projects ("learning", "entertainment", ...), when a group
    # rule matched and no project did.
    group: str | None = None


@dataclass(frozen=True)
class _Rule:
    id: int
    project_id: int
    pattern: str


@dataclass(frozen=True)
class _GroupRule:
    id: int
    kind: str
    pattern: str
    group: str


def _normalize_remote(remote: str) -> str | None:
    """Normalize https, ssh://, and scp-style git remotes to 'host/owner/repo'."""
    text = remote.strip()
    if not text:
        return None
    if "://" in text:
        try:
            parsed = urlparse(text)
        except ValueError:
            return None
        host = (parsed.hostname or "").lower()
        path = parsed.path.strip("/")
    elif ":" in text and "/" not in text.split(":", 1)[0]:
        left, path = text.split(":", 1)
        host = (left.split("@", 1)[1] if "@" in left else left).lower()
        path = path.strip("/")
    else:
        return None
    if not host or not path:
        return None
    path = path.removesuffix(".git").rstrip("/")
    if not path:
        return None
    return f"{host}/{path}"


def _parse_web_url(url: str) -> tuple[str, str] | None:
    """Extract lowercase host and scheme-free 'host/path' without query or fragment."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    path = parsed.path.strip("/")
    host_and_path = f"{host}/{path}" if path else host
    return host, host_and_path


class Attribution:
    """Match window/tab observations against loaded project rules and metadata."""

    def __init__(self, conn: sqlite3.Connection, home: Path) -> None:
        self._conn = conn
        self._home = str(home).rstrip("/")
        self._title_rules: list[_Rule] = []
        self._domain_rules: list[_Rule] = []
        self._class_rules: list[_Rule] = []
        self._t3_projects: dict[str, int] = {}
        self._remotes: list[tuple[str, int]] = []
        self._group_rules: list[_GroupRule] = []
        self._load()

    def _load(self) -> None:
        """Load project rules and project lookup tables once from the database."""
        by_kind: dict[str, list[_Rule]] = {
            "window_title": self._title_rules,
            "domain": self._domain_rules,
            "window_class": self._class_rules,
        }
        rule_rows = self._conn.execute(
            "SELECT id, project_id, kind, pattern FROM project_rules"
            " WHERE kind IN ('window_title', 'domain', 'window_class')"
            " ORDER BY id ASC"
        ).fetchall()
        for rule_id, project_id, kind, pattern in rule_rows:
            by_kind[kind].append(_Rule(rule_id, project_id, pattern.lower()))
        for rules in by_kind.values():
            rules.sort(key=lambda rule: (-len(rule.pattern), rule.id))

        group_rows = self._conn.execute(
            "SELECT id, kind, pattern, time_group FROM group_rules ORDER BY id ASC"
        ).fetchall()
        self._group_rules = sorted(
            (_GroupRule(row[0], row[1], row[2].lower(), row[3]) for row in group_rows),
            key=lambda rule: (-len(rule.pattern), rule.id),
        )

        t3_candidates: dict[str, set[int]] = defaultdict(set)
        remotes: list[tuple[str, int]] = []
        project_rows = self._conn.execute(
            "SELECT id, slug, name, repo_path, remote_url FROM projects ORDER BY id ASC"
        ).fetchall()
        for project_id, slug, name, repo_path, remote_url in project_rows:
            folder = Path(repo_path).name if repo_path else None
            for key in (name, slug, folder):
                if key:
                    t3_candidates[key.lower()].add(project_id)
            if remote_url:
                normalized = _normalize_remote(remote_url)
                if normalized:
                    remotes.append((normalized, project_id))

        # Ambiguous names across multiple projects must not guess.
        self._t3_projects = {
            key: next(iter(ids)) for key, ids in t3_candidates.items() if len(ids) == 1
        }
        self._remotes = sorted(remotes, key=lambda item: (-len(item[0]), item[1]))

    def match(self, app: str, title: str, url: str | None) -> Match:
        """Return the highest-priority project match for an observed window or tab."""
        parsed_url = _parse_web_url(url) if url else None

        rule_match = self._match_rules(app, title, parsed_url)
        if rule_match is not None:
            return rule_match

        if app == _T3_APP and " / " in title:
            t3_key = title.split(" / ", 1)[0].lower()
            project_id = self._t3_projects.get(t3_key)
            if project_id is not None:
                return Match(project_id, "t3")

        if url and url.startswith("file://"):
            project_id = resolve_path(self._conn, unquote(urlparse(url).path))
            if project_id is not None:
                return Match(project_id, "path")

        if parsed_url is not None:
            _, host_and_path = parsed_url
            for remote, project_id in self._remotes:
                if host_and_path == remote or host_and_path.startswith(remote + "/"):
                    return Match(project_id, "remote")

        for token in _PATH_SPLIT_RE.split(title):
            if len(token) < 2:
                continue
            if token.startswith("~/"):
                candidate = f"{self._home}{token[1:]}"
            elif token.startswith("/"):
                candidate = token
            else:
                continue
            project_id = resolve_path(self._conn, candidate)
            if project_id is not None:
                return Match(project_id, "path")

        return self._match_group(app, title, parsed_url)

    def _match_group(self, app: str, title: str, parsed_url: tuple[str, str] | None) -> Match:
        """The group of a window no project claims; the longest matching pattern wins."""
        host = parsed_url[0] if parsed_url else None
        app_lower, title_lower = app.lower(), title.lower()
        for rule in self._group_rules:
            if rule.kind == "domain":
                hit = host is not None and (
                    host == rule.pattern or host.endswith("." + rule.pattern)
                )
            elif rule.kind == "window_class":
                hit = app_lower == rule.pattern
            else:
                hit = rule.pattern in title_lower
            if hit:
                return Match(None, f"group:{rule.id}", rule.group)
        return Match(None, None)

    def _match_rules(
        self, app: str, title: str, parsed_url: tuple[str, str] | None
    ) -> Match | None:
        title_lower = title.lower()
        for rule in self._title_rules:
            if rule.pattern in title_lower:
                return Match(rule.project_id, f"rule:{rule.id}")

        if parsed_url is not None:
            host, _ = parsed_url
            for rule in self._domain_rules:
                if host == rule.pattern or host.endswith("." + rule.pattern):
                    return Match(rule.project_id, f"rule:{rule.id}")

        app_lower = app.lower()
        for rule in self._class_rules:
            if app_lower == rule.pattern:
                return Match(rule.project_id, f"rule:{rule.id}")

        return None
