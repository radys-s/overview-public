"""Git activity: commits and line changes per repository and day.

Reads only commits authored by the configured user (or global git user.email). A project
folder that is not a git repository has no commits and is passed over without a note.

Every run lists the user's commits reachable from a branch, remote branch or tag, which is
cheap because it computes no diffs. Commits not stored yet are then read with their line
counts, and stored commits that are no longer reachable (amended, rebased, dropped) are
removed. The stored commits therefore match the repository: an amended commit counts once,
and a commit fetched long after it was written is still found.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from pathlib import Path

from overview.collectors import RunStats, iso, recorded_run, upsert_raw
from overview.config import Config
from overview.projects import resolve_path

SOURCE = "git"
# --all would also read stashes, notes and filter-branch backups, which are not work.
_REFS = ("--branches", "--remotes", "--tags")
_LIST_FORMAT = "%H%x1f%ae"
_FORMAT = "%x1e%H%x1f%ae%x1f%aI%x1f%s"
# Commits whose details are asked for in one git call; keeps the command line short.
_BATCH = 200

Runner = Callable[[Sequence[str]], str]


class GitError(RuntimeError):
    """git could not be run or returned a non-zero exit status."""


def run_git(args: Sequence[str]) -> str:
    try:
        result = subprocess.run(["git", *args], capture_output=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(f"git could not run: {type(exc).__name__}") from None
    if result.returncode != 0:
        # The arguments hold author addresses, so the message names only git's answer.
        lines = result.stderr.decode("utf-8", "replace").strip().splitlines()
        suffix = f": {lines[-1]}" if lines else ""
        raise GitError(f"git exited with {result.returncode}{suffix}")
    # Decoded here because text mode would turn a carriage return in a subject into a
    # line break.
    return result.stdout.decode("utf-8", "replace")


def _authors(cfg: Config, run: Runner) -> tuple[str, ...]:
    if cfg.git_authors:
        return cfg.git_authors
    try:
        out = run(["config", "--global", "--get-all", "user.email"])
    except GitError:
        return ()
    return tuple(line.strip() for line in out.splitlines() if line.strip())


def _listed(text: str, emails: set[str]) -> set[str]:
    """Hashes of the commits by one of `emails` in `--format=%H%x1f%ae` output.

    `-F --author` matches any part of the author, so the address is compared in full here.
    """
    shas = set()
    for line in text.split("\n"):
        sha, _, email = line.partition("\x1f")
        if sha and email.lower() in emails:
            shas.add(sha)
    return shas


def _count(value: str) -> int | None:
    """A --numstat line count; "-" marks a binary file, which has no lines."""
    if value == "-":
        return 0
    return int(value) if value.isascii() and value.isdigit() else None


def _parse_commits(repo: str, text: str) -> Iterator[dict]:
    """Commits in `--format=_FORMAT --numstat` output. Lines that do not fit are skipped."""
    for chunk in text.split("\x1e"):
        header, _, body = chunk.partition("\n")
        fields = header.split("\x1f", 3)
        if len(fields) != 4:
            continue
        sha, email, authored_raw, subject = fields
        files = insertions = deletions = 0
        for line in body.split("\n"):
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            added, deleted = _count(parts[0]), _count(parts[1])
            if added is None or deleted is None:
                continue
            files += 1
            insertions += added
            deletions += deleted
        yield {
            "repo": repo,
            "sha": sha,
            "author_email": email,
            "authored_at": iso(datetime.fromisoformat(authored_raw)),
            "subject": subject,
            "files": files,
            "insertions": insertions,
            "deletions": deletions,
        }


def _stored(conn: sqlite3.Connection, repo: str) -> dict[str, str]:
    """Commits stored for `repo`: hash to raw_events key."""
    rows = conn.execute(
        "SELECT json_extract(payload, '$.sha'), ext_key FROM raw_events"
        " WHERE source = ? AND json_extract(payload, '$.repo') = ?",
        (SOURCE, repo),
    )
    return {row[0]: row[1] for row in rows}


def _read(
    repo: str, author_args: list[str], emails: set[str], known: set[str], run: Runner
) -> tuple[set[str], list[dict]]:
    """The user's reachable commits in `repo`, and the details of those not in `known`."""
    listing = run(
        ["-C", repo, "log", *_REFS, "--no-merges", "-F", *author_args, f"--format={_LIST_FORMAT}"]
    )
    reachable = _listed(listing, emails)
    new = sorted(reachable - known)
    details: list[dict] = []
    for start in range(0, len(new), _BATCH):
        batch = new[start : start + _BATCH]
        out = run(
            ["-C", repo, "log", "--no-walk=unsorted", f"--format={_FORMAT}", "--numstat",
             *batch, "--"]
        )  # fmt: skip
        details.extend(_parse_commits(repo, out))
    return reachable, details


def collect(
    conn: sqlite3.Connection,
    cfg: Config,
    now: datetime,
    run: Runner = run_git,
) -> RunStats:
    """Collect the user's commits across every registered project repository."""
    with recorded_run(conn, SOURCE, now) as stats:
        authors = _authors(cfg, run)
        if not authors:
            stats.notes.append("no git author configured")
            derive(conn)
            return stats

        emails = {a.lower() for a in authors}
        author_args = [f"--author={a}" for a in authors]
        repos = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT repo_path FROM projects WHERE repo_path IS NOT NULL ORDER BY 1"
            )
        ]
        for repo in repos:
            if not Path(repo).is_dir():
                stats.notes.append(f"missing folder: {repo}")
                continue
            if not (Path(repo) / ".git").exists():
                continue
            stored = _stored(conn, repo)
            try:
                reachable, details = _read(repo, author_args, emails, set(stored), run)
            except GitError as exc:
                stats.notes.append(f"{repo}: {exc}")
                continue
            stats.rows_read += len(reachable)
            for payload in details:
                key = f"{repo}:{payload['sha']}"
                stats.rows_changed += upsert_raw(conn, SOURCE, key, payload, now)
            gone = [(SOURCE, key) for sha, key in stored.items() if sha not in reachable]
            conn.executemany("DELETE FROM raw_events WHERE source = ? AND ext_key = ?", gone)
            stats.rows_changed += len(gone)

        derive(conn)
    return stats


def derive(
    conn: sqlite3.Connection,
    to_local: Callable[[datetime], datetime] = lambda d: d.astimezone(),
) -> int:
    """Rebuild git_commits from raw_events. Returns the number of rows written."""
    rows: list[dict] = []
    project_ids: dict[str, int | None] = {}
    for raw in conn.execute(
        "SELECT payload FROM raw_events WHERE source = ? ORDER BY ext_key", (SOURCE,)
    ):
        p = json.loads(raw["payload"])
        repo = p["repo"]
        if repo not in project_ids:
            project_ids[repo] = resolve_path(conn, repo)
        authored = datetime.fromisoformat(p["authored_at"])
        rows.append(
            {
                "repo": repo,
                "sha": p["sha"],
                "project_id": project_ids[repo],
                "day": to_local(authored).date().isoformat(),
                "authored_at": p["authored_at"],
                "files": p["files"],
                "insertions": p["insertions"],
                "deletions": p["deletions"],
            }
        )
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM git_commits")
        conn.executemany(
            "INSERT INTO git_commits (repo, sha, project_id, day, authored_at,"
            " files, insertions, deletions)"
            " VALUES (:repo, :sha, :project_id, :day, :authored_at,"
            " :files, :insertions, :deletions)",
            rows,
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(rows)
