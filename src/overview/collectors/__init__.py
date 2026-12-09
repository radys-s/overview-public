"""Collectors read one source each and store what they read in raw_events.

Shared rules, enforced by the helpers here:
- a collector is idempotent: running it twice changes nothing the second time;
- every run is recorded in collector_runs, also when it fails;
- the clock is passed in, never read inside a collector.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

# Activity spans keep the microseconds of ActivityWatch's event times; every other
# timestamp in the database is `iso`.
SPAN_STAMP = "%Y-%m-%dT%H:%M:%S.%fZ"
# The timer fires on the quarter hour, a little later each time: a run that is a few
# minutes short of its interval still counts as due.
SLACK = timedelta(minutes=5)


def iso(moment: datetime) -> str:
    """UTC timestamp in the format the database uses (spans use SPAN_STAMP)."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class NotSetUp(Exception):
    """The source has no account or secret configured yet. Not a failure: nothing is run."""


def due(
    conn: sqlite3.Connection,
    source: str,
    now: datetime,
    every: timedelta,
    retry: timedelta = timedelta(0),
) -> bool:
    """Whether a source should run now: its last good run is `every` old, its last failed
    one `retry` old."""
    good, bad = conn.execute(
        "SELECT max(CASE WHEN ok = 1 THEN started_at END),"
        " max(CASE WHEN ok = 0 THEN started_at END) FROM collector_runs WHERE source = ?",
        (source,),
    ).fetchone()
    if good is not None and good > iso(now - every + SLACK):
        return False
    return bad is None or (good is not None and bad < good) or bad <= iso(now - retry + SLACK)


@dataclass
class RunStats:
    rows_read: int = 0
    rows_changed: int = 0
    # What was left out on purpose, in words for the person reading the output.
    notes: list[str] = field(default_factory=list)


def upsert_raw(
    conn: sqlite3.Connection, source: str, ext_key: str, payload: dict, now: datetime
) -> bool:
    """Store one source record. Returns True when it is new or its payload changed."""
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    row = conn.execute(
        "SELECT id, payload FROM raw_events WHERE source = ? AND ext_key = ?",
        (source, ext_key),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO raw_events (source, ext_key, payload, first_seen_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (source, ext_key, text, iso(now), iso(now)),
        )
        return True
    if row["payload"] == text:
        return False
    conn.execute(
        "UPDATE raw_events SET payload = ?, updated_at = ? WHERE id = ?",
        (text, iso(now), row["id"]),
    )
    return True


def record_failure(conn: sqlite3.Connection, source: str, now: datetime, exc: Exception) -> None:
    """Record a failed run the collector did not record itself, because it failed before
    its run began (a keyring that did not answer), so `due` and the health view see it."""
    stamp = iso(now)
    recorded = conn.execute(
        "SELECT 1 FROM collector_runs WHERE source = ? AND started_at = ?", (source, stamp)
    ).fetchone()
    if recorded is None:
        conn.execute(
            "INSERT INTO collector_runs (source, started_at, finished_at, ok, error)"
            " VALUES (?, ?, ?, 0, ?)",
            (source, stamp, stamp, f"{type(exc).__name__}: {exc}"),
        )


@contextmanager
def recorded_run(conn: sqlite3.Connection, source: str, now: datetime) -> Iterator[RunStats]:
    """Record a collector run. A failure is stored with its message and re-raised."""
    run_id = conn.execute(
        "INSERT INTO collector_runs (source, started_at) VALUES (?, ?)", (source, iso(now))
    ).lastrowid
    stats = RunStats()
    try:
        yield stats
    except Exception as exc:
        conn.execute(
            "UPDATE collector_runs SET finished_at = ?, ok = 0, rows_read = ?,"
            " rows_changed = ?, error = ? WHERE id = ?",
            (iso(now), stats.rows_read, stats.rows_changed, f"{type(exc).__name__}: {exc}", run_id),
        )
        raise
    conn.execute(
        "UPDATE collector_runs SET finished_at = ?, ok = 1, rows_read = ?, rows_changed = ?"
        " WHERE id = ?",
        (iso(now), stats.rows_read, stats.rows_changed, run_id),
    )
