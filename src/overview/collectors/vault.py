"""The Obsidian vault, read only: the note of each project, and open handoffs.

Project notes live in `AI paměť/02 Projekty` (one per project; its `repo:` field or its
title names the project). Handoffs between agents and the person live in `AI paměť/08
Předávání`, titled "<date> <from> → <to> - <what>", with `status: open` or `done` in the
frontmatter. Only titles, a few frontmatter fields and file times are kept, never the text.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

from overview import days
from overview.collectors import NotSetUp, RunStats, iso, recorded_run, upsert_raw
from overview.config import Config

SOURCE = "vault"
FOLDERS = {"project": "AI paměť/02 Projekty", "handoff": "AI paměť/08 Předávání"}
FIELDS = ("status", "repo", "type")
HANDOFF = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+(.+?)\s*→\s*(.+?)\s+-\s+(.+)$")
LIMIT = 3
# Handoffs to these go between agents; a handoff to any other name is for the person.
AGENTS = frozenset(
    {"agent", "antigravity", "claude", "codex", "gemini", "grok", "kimi", "opencode"}
)


def frontmatter(text: str) -> dict[str, str]:
    """The plain `key: value` lines of a note's frontmatter; lists and nesting are skipped."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    found = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep and key.strip() in FIELDS and not line[:1].isspace():
            found[key.strip()] = value.strip().strip("\"'")
    return found


def _repo(url: str | None) -> str | None:
    """github.com/owner/name from any form of a repository address."""
    if not url:
        return None
    text = url.strip().lower().removesuffix("/").removesuffix(".git")
    text = re.sub(r"^(https?://|git@|ssh://git@)", "", text).replace(":", "/", 1)
    return text or None


def _plain(text: str) -> str:
    """Letters and digits only, no accents: "Gym zápisník" and "gym-zapisnik" agree."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if c.isascii() and c.isalnum())


def _project(title: str, names: dict[str, int]) -> int | None:
    """The project a note title names: the same name, else the longest name it starts with
    ("CanSmallModelsModel - Discord agent" is about CanSmallModelsModel)."""
    plain = _plain(title)
    if plain in names:
        return names[plain]
    starts = [name for name in names if len(name) >= 4 and plain.startswith(name)]
    return names[max(starts, key=len)] if starts else None


def collect(conn: sqlite3.Connection, cfg: Config, now: datetime) -> RunStats:
    if cfg.vault is None or not cfg.vault.is_dir():
        raise NotSetUp('no vault folder: add `vault = "~/Documents/Obsidian Vault"`')
    with recorded_run(conn, SOURCE, now) as stats:
        keys = set()
        for kind, folder in FOLDERS.items():
            base = cfg.vault / folder
            if not base.is_dir():
                stats.notes.append(f"missing folder: {folder}")
                continue
            for note in sorted(base.glob("*.md")):
                head = note.read_text(encoding="utf-8", errors="replace")[:4000]
                fields = frontmatter(head)
                relative = note.relative_to(cfg.vault).as_posix()
                payload = {
                    "kind": kind,
                    "title": note.stem,
                    "status": fields.get("status"),
                    "repo": fields.get("repo"),
                    "modified_at": iso(datetime.fromtimestamp(note.stat().st_mtime, UTC)),
                }
                keys.add(relative)
                stats.rows_read += 1
                stats.rows_changed += upsert_raw(conn, SOURCE, relative, payload, now)
        stored = conn.execute("SELECT ext_key FROM raw_events WHERE source = ?", (SOURCE,))
        gone = [(SOURCE, row[0]) for row in stored.fetchall() if row[0] not in keys]
        conn.executemany("DELETE FROM raw_events WHERE source = ? AND ext_key = ?", gone)
        stats.rows_changed += len(gone)
        derive(conn)
    return stats


def derive(conn: sqlite3.Connection) -> int:
    """Rebuild vault_notes from raw_events, giving project notes their project."""
    by_repo, by_name = {}, {}
    for row in conn.execute("SELECT id, slug, name, remote_url FROM projects ORDER BY id"):
        if row["remote_url"]:
            by_repo[_repo(row["remote_url"])] = row["id"]
        by_name.setdefault(_plain(row["name"]), row["id"])
        by_name.setdefault(_plain(row["slug"]), row["id"])
    rows = []
    for raw in conn.execute(
        "SELECT ext_key, payload FROM raw_events WHERE source = ?", (SOURCE,)
    ).fetchall():
        p = json.loads(raw["payload"])
        project = None
        if p["kind"] == "project":
            project = by_repo.get(_repo(p["repo"])) or _project(p["title"], by_name)
        rows.append((raw["ext_key"], p["kind"], p["title"], p["status"], p["modified_at"], project))
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM vault_notes")
        conn.executemany(
            "INSERT INTO vault_notes (path, kind, title, status, modified_at, project_id)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(rows)


def handoffs(conn: sqlite3.Connection) -> list[dict]:
    """Open handoffs to the person (to a name that is not an agent's), newest first: what,
    from whom, and the day written."""
    found = []
    for row in conn.execute(
        "SELECT title FROM vault_notes WHERE kind = 'handoff' AND lower(status) = 'open'"
        " ORDER BY title DESC"
    ):
        match = HANDOFF.match(row["title"])
        if match and match.group(3).strip().casefold() not in AGENTS:
            day = datetime.strptime(match.group(1), "%Y-%m-%d").date()
            found.append({"what": match.group(4), "by": match.group(2), "day": day})
    return found


def handoffs_line(conn: sqlite3.Connection) -> str | None:
    """ "Handoffs for you: beta.3 physical test (codex, 9 Oct)." from open handoffs."""
    found = [f"{h['what']} ({h['by']}, {days.fmt(h['day'], '%-d %b')})" for h in handoffs(conn)]
    if not found:
        return None
    more = f"; and {len(found) - LIMIT} more" if len(found) > LIMIT else ""
    return f"Handoffs for you: {'; '.join(found[:LIMIT])}{more}."


def note_uri(vault: Path, path: str) -> str:
    """An obsidian:// link that opens the note in the app."""
    from urllib.parse import quote

    return f"obsidian://open?vault={quote(vault.name)}&file={quote(path.removesuffix('.md'))}"
