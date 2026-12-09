"""Read-only queries behind the reports and, later, the API."""

from __future__ import annotations

import sqlite3

from overview.watcher import BROWSERS

_TOTALS = (
    " sum(u.input_tokens + u.output_tokens + u.cache_write_tokens) AS fresh_tokens,"
    " sum(u.cache_read_tokens) AS cache_read_tokens,"
    " sum(u.cost_usd) AS cost_usd,"
    " min(u.priced) AS priced"
)
# The days of AI usage a report counts: from `since_day` up to `until_day`, or up to now.
_USAGE_DAYS = " u.day >= ? AND u.day <= coalesce(?, u.day)"

# The spans a time report counts: from a calendar day on ("2026-12-01", what the CLI and
# the API report), or a (start, end) range of start times, which is how the pages count
# lived days (04:00 to 04:00).
Window = str | tuple[str, str]


def _spans_in(window: Window) -> tuple[str, tuple[str, ...]]:
    if isinstance(window, str):
        return "s.day >= ?", (window,)
    return "s.start_at >= ? AND s.start_at < ?", window


def usage_by_project(
    conn: sqlite3.Connection, since_day: str, until_day: str | None = None
) -> list[sqlite3.Row]:
    """Usage per project since a day. Rows without a project are grouped by where they ran."""
    return conn.execute(
        "SELECT coalesce(p.name,"
        "   CASE WHEN u.cwd IS NOT NULL THEN '? ' || u.cwd"
        "        ELSE u.agent || ' (no project data)' END) AS label,"
        " (p.id IS NOT NULL OR u.cwd IS NULL) AS assigned, p.slug AS slug, p.area AS area,"
        + _TOTALS
        + " FROM ai_usage_daily u LEFT JOIN projects p ON p.id = u.project_id"
        " WHERE" + _USAGE_DAYS + " GROUP BY label ORDER BY cost_usd DESC, fresh_tokens DESC",
        (since_day, until_day),
    ).fetchall()


def usage_by_model(
    conn: sqlite3.Connection, since_day: str, until_day: str | None = None
) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT u.agent || ' ' || u.account AS account, u.model AS label,"
        + _TOTALS
        + " FROM ai_usage_daily u WHERE"
        + _USAGE_DAYS
        + " GROUP BY account, label ORDER BY cost_usd DESC, fresh_tokens DESC",
        (since_day, until_day),
    ).fetchall()


def usage_by_day(
    conn: sqlite3.Connection, since_day: str, until_day: str | None = None
) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT u.day AS label,"
        + _TOTALS
        + " FROM ai_usage_daily u WHERE"
        + _USAGE_DAYS
        + " GROUP BY u.day ORDER BY u.day",
        (since_day, until_day),
    ).fetchall()


def source_health(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The latest run of every source, so a collector that stopped working is visible."""
    return conn.execute(
        "SELECT r.source, r.started_at, r.ok, r.rows_read, r.rows_changed, r.error,"
        " (SELECT max(started_at) FROM collector_runs g"
        "   WHERE g.source = r.source AND g.ok = 1) AS last_ok_at"
        " FROM collector_runs r"
        " WHERE r.id = (SELECT max(id) FROM collector_runs l WHERE l.source = r.source)"
        " ORDER BY r.source"
    ).fetchall()


def project_list(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Projects with their vault note's path ('' when none): of several notes about one
    project, the one with the shortest title, which is the project's own."""
    return conn.execute(
        "SELECT p.slug, p.name, p.area, p.status, coalesce(p.repo_path, '') AS repo_path,"
        " coalesce((SELECT v.path FROM vault_notes v WHERE v.project_id = p.id"
        " ORDER BY length(v.title), v.path LIMIT 1), '') AS note"
        " FROM projects p ORDER BY p.area, p.slug"
    ).fetchall()


def quota_status(conn: sqlite3.Connection, now: str) -> list[dict]:
    """Per account and window: what is used now, and what the last finished window left.

    `now` is a timestamp in the database's format. A window whose reset time has passed
    counts as finished; until a new one is read, nothing of the new window is used.
    """
    status: dict[tuple, dict] = {}
    for row in conn.execute(
        "SELECT * FROM quota_periods ORDER BY provider, account, window_minutes, window_name,"
        " resets_at"
    ):
        key = (row["provider"], row["account"], row["window_name"])
        entry = status.setdefault(
            key,
            {
                "provider": row["provider"],
                "account": row["account"],
                "window_name": row["window_name"],
                "used_percent": 0.0,
                "resets_at": None,
                "last_read_at": None,
                "finished": None,
            },
        )
        entry["last_read_at"] = row["last_read_at"]
        if row["resets_at"] > now:
            entry["used_percent"], entry["resets_at"] = row["used_percent"], row["resets_at"]
        else:
            # Rows arrive oldest first, so the last finished window wins.
            entry["finished"] = {
                "resets_at": row["resets_at"],
                "used_percent": row["used_percent"],
                "lost_percent": max(0.0, 100.0 - row["used_percent"]),
                "last_read_at": row["last_read_at"],
            }
    return list(status.values())


def commits_by_project(conn: sqlite3.Connection, since_day: str) -> list[sqlite3.Row]:
    """Commits per project since a day. Repos without a project keep their repo path."""
    return conn.execute(
        "SELECT coalesce(p.name, c.repo) AS label,"
        " p.slug AS slug, p.area AS area,"
        " count(*) AS commits, sum(c.insertions) AS insertions, sum(c.deletions) AS deletions"
        " FROM git_commits c LEFT JOIN projects p ON p.id = c.project_id"
        " WHERE c.day >= ? GROUP BY p.id, CASE WHEN p.id IS NULL THEN c.repo END"
        " ORDER BY commits DESC, insertions DESC, label",
        (since_day,),
    ).fetchall()


def commits_by_day(conn: sqlite3.Connection, since_day: str) -> list[sqlite3.Row]:
    """Commits per day since a day, oldest first."""
    return conn.execute(
        "SELECT c.day AS label, count(*) AS commits,"
        " sum(c.insertions) AS insertions, sum(c.deletions) AS deletions"
        " FROM git_commits c WHERE c.day >= ? GROUP BY c.day ORDER BY c.day",
        (since_day,),
    ).fetchall()


def time_by_project(conn: sqlite3.Connection, window: Window) -> list[sqlite3.Row]:
    """Active time per project in a window; the rest is one "outside projects" row."""
    where, args = _spans_in(window)
    return conn.execute(
        "SELECT coalesce(p.name, 'outside projects') AS label, p.slug AS slug, p.area AS area,"
        " (p.id IS NOT NULL) AS assigned, sum(s.seconds) AS seconds"
        " FROM activity_spans s LEFT JOIN projects p ON p.id = s.project_id"
        f" WHERE {where} GROUP BY p.id ORDER BY seconds DESC, label",
        args,
    ).fetchall()


def time_by_app(conn: sqlite3.Connection, window: Window) -> list[sqlite3.Row]:
    where, args = _spans_in(window)
    return conn.execute(
        "SELECT s.app AS label, sum(s.seconds) AS seconds FROM activity_spans s"
        f" WHERE {where} GROUP BY s.app ORDER BY seconds DESC, label",
        args,
    ).fetchall()


def time_by_site(conn: sqlite3.Connection, window: Window) -> list[sqlite3.Row]:
    """Active time per website. Browser time without a known page is not in here."""
    where, args = _spans_in(window)
    return conn.execute(
        "SELECT s.domain AS label, sum(s.seconds) AS seconds FROM activity_spans s"
        f" WHERE {where} AND s.domain IS NOT NULL GROUP BY s.domain"
        " ORDER BY seconds DESC, label",
        args,
    ).fetchall()


def time_by_day(conn: sqlite3.Connection, since_day: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT s.day AS label, sum(s.seconds) AS seconds,"
        " sum(CASE WHEN s.project_id IS NOT NULL THEN s.seconds ELSE 0 END) AS assigned_seconds"
        " FROM activity_spans s WHERE s.day >= ? GROUP BY s.day ORDER BY s.day",
        (since_day,),
    ).fetchall()


def time_by_group(conn: sqlite3.Connection, window: Window) -> list[sqlite3.Row]:
    """Active time outside projects per group; time no rule has sorted is "not sorted"."""
    where, args = _spans_in(window)
    return conn.execute(
        "SELECT coalesce(s.time_group, 'not sorted') AS label, sum(s.seconds) AS seconds"
        f" FROM activity_spans s WHERE {where} AND s.project_id IS NULL"
        " GROUP BY label ORDER BY (s.time_group IS NULL), seconds DESC",
        args,
    ).fetchall()


def inbox(conn: sqlite3.Connection, window: Window, limit: int = 20) -> list[dict]:
    """The largest pieces of active time with no project and no group, ready to be assigned.

    kind "site" and "app" can be given to a project or a group with that pattern. Kind
    "browser" is browser time without a web page (a private window, a local file, a new
    tab): it is listed so the sum is complete, and has no rule of its own.
    """
    items: dict[tuple[str, str], float] = {}
    where, args = _spans_in(window)
    for row in conn.execute(
        "SELECT s.app AS app, s.domain AS domain, sum(s.seconds) AS seconds"
        f" FROM activity_spans s WHERE {where} AND s.project_id IS NULL"
        " AND s.time_group IS NULL GROUP BY s.app, s.domain",
        args,
    ):
        if row["domain"]:
            key = ("site", row["domain"])
        elif row["app"].lower() in BROWSERS:
            key = ("browser", row["app"])
        else:
            key = ("app", row["app"])
        items[key] = items.get(key, 0.0) + row["seconds"]
    ranked = sorted(items.items(), key=lambda item: (-item[1], item[0]))
    return [{"kind": k, "pattern": p, "seconds": seconds} for (k, p), seconds in ranked[:limit]]
