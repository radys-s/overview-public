"""News: a short hand-picked list of RSS and Atom feeds, release feeds among them.

Only the title, link and date of an item are kept, for two weeks: an older item leaves,
and an undated one once its feed no longer lists it. A release feed keeps only versions:
pre-releases (alpha, beta, rc, nightly, preview, canary), which some projects publish
several times a day, and build tags such as "mobile-ios-build/testflight/3.0.0/<sha>" are
dropped. A feed that fails is noted and the others still count; the run fails only when
every feed failed. A feed removed from the config takes its items with it.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from overview.collectors import NotSetUp, RunStats, iso, recorded_run, upsert_raw, web
from overview.config import Config

SOURCE = "news"
KEEP = timedelta(days=14)
FRESH = timedelta(hours=24)
PRERELEASE = re.compile(r"\b(alpha|beta|rc|nightly|preview|canary|dev|snapshot)\b", re.I)
VERSION = re.compile(r"\bv?\d+\.\d+")
# Headlines other than releases, rarest kind first.
KIND_ORDER = ("olympiad", "lab", "tech", "world")
TITLE_MAX = 90

Fetch = Callable[[str], bytes]


class NewsError(RuntimeError):
    """A document is not a feed, or no feed could be read."""


@dataclass(frozen=True)
class Item:
    key: str
    title: str
    link: str | None
    published_at: str | None


def http_get(url: str) -> bytes:
    return web.get(url, urlsplit(url).hostname or "feed")


def is_version(title: str) -> bool:
    """A release worth a line: a plain version, not a pre-release or a build tag."""
    return "/" not in title and bool(VERSION.search(title)) and not PRERELEASE.search(title)


def parse(body: bytes) -> list[Item]:
    """The items of an RSS or Atom document. Always bytes: given a string that looks like
    an address, feedparser would fetch it."""
    import feedparser  # here, so the brief does not load it

    parsed = feedparser.parse(body)
    if not parsed.entries and (parsed.bozo or not parsed.version):
        raise NewsError("not a feed")
    items = []
    for entry in parsed.entries:
        title = " ".join(str(entry.get("title", "")).split())
        if not title:
            continue
        link = entry.get("link") or None
        ident = entry.get("id") or link or title
        stamp = entry.get("published_parsed") or entry.get("updated_parsed")
        published = iso(datetime.fromtimestamp(calendar.timegm(stamp), UTC)) if stamp else None
        key = hashlib.sha1(ident.encode()).hexdigest()[:20]
        items.append(Item(key, title, link, published))
    return items


def collect(
    conn: sqlite3.Connection, cfg: Config, now: datetime, fetch: Fetch = http_get
) -> RunStats:
    if not cfg.feeds:
        raise NotSetUp("no feeds in the config")
    with recorded_run(conn, SOURCE, now) as stats:
        names = [feed.name for feed in cfg.feeds]
        dropped = conn.execute(
            "DELETE FROM raw_events WHERE source = ? AND json_extract(payload, '$.feed')"
            f" NOT IN ({','.join('?' * len(names))})",
            (SOURCE, *names),
        ).rowcount
        stats.rows_changed += dropped
        cutoff = iso(now - KEEP)
        failed = 0
        listed: dict[str, set[str]] = {}
        for feed in cfg.feeds:
            try:
                items = parse(fetch(feed.url))
            except (NewsError, web.FetchError) as exc:
                stats.notes.append(f"{feed.name}: {exc}")
                failed += 1
                continue
            listed[feed.name] = {f"{feed.name}:{item.key}" for item in items}
            for item in items:
                if item.published_at is not None and item.published_at < cutoff:
                    continue
                if feed.kind == "release" and not is_version(item.title):
                    continue
                stats.rows_read += 1
                payload = {
                    "feed": feed.name,
                    "kind": feed.kind,
                    "title": item.title,
                    "link": item.link,
                    "published_at": item.published_at,
                }
                stats.rows_changed += upsert_raw(
                    conn, SOURCE, f"{feed.name}:{item.key}", payload, now
                )
        stats.rows_changed += _prune(conn, cutoff, listed)
        # Rebuilt before a failure is raised, so what was dropped above leaves the table too.
        derive(conn)
        if failed == len(cfg.feeds):
            raise NewsError("no feed could be read: " + "; ".join(stats.notes))
    return stats


def _prune(conn: sqlite3.Connection, cutoff: str, listed: dict[str, set[str]]) -> int:
    """Remove the items older than `cutoff`: a dated one by its date, which also keeps it
    from being stored again; an undated one once its feed, read in this run, no longer
    lists it, since one still listed would come back as new."""
    gone = []
    for row in conn.execute(
        "SELECT ext_key, json_extract(payload, '$.feed') AS feed,"
        " json_extract(payload, '$.published_at') AS published FROM raw_events"
        " WHERE source = ?"
        " AND coalesce(json_extract(payload, '$.published_at'), first_seen_at) < ?",
        (SOURCE, cutoff),
    ).fetchall():
        unlisted = row["feed"] in listed and row["ext_key"] not in listed[row["feed"]]
        if row["published"] is not None or unlisted:
            gone.append((SOURCE, row["ext_key"]))
    conn.executemany("DELETE FROM raw_events WHERE source = ? AND ext_key = ?", gone)
    return len(gone)


def derive(conn: sqlite3.Connection) -> int:
    """Rebuild news_items from raw_events. Returns the number of rows written."""
    rows = []
    for raw in conn.execute(
        "SELECT ext_key, payload, first_seen_at FROM raw_events WHERE source = ?", (SOURCE,)
    ):
        p = json.loads(raw["payload"])
        rows.append(
            (
                raw["ext_key"],
                p["feed"],
                p["kind"],
                p["title"],
                p["link"],
                p["published_at"],
                raw["first_seen_at"],
            )
        )
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM news_items")
        conn.executemany(
            "INSERT INTO news_items (item_key, feed, kind, title, link, published_at,"
            " first_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(rows)


def _short(text: str) -> str:
    return text if len(text) <= TITLE_MAX else text[: TITLE_MAX - 1].rstrip() + "…"


def _named(feed: str, title: str) -> str:
    """A release title with its project's name, said once ("Hyprland v0.57.2")."""
    return title if title.lower().startswith(feed.lower()) else f"{feed} {title}"


def newest(conn: sqlite3.Connection, now: datetime) -> dict[str, sqlite3.Row]:
    """The newest item of each feed from the last day, the most recent feeds first."""
    found: dict[str, sqlite3.Row] = {}
    for row in conn.execute(
        "SELECT feed, kind, title, link FROM news_items"
        " WHERE coalesce(published_at, first_seen_at) >= ?"
        " ORDER BY coalesce(published_at, first_seen_at) DESC, item_key",
        (iso(now - FRESH),),
    ):
        found.setdefault(row["feed"], row)
    return found


def releases(items: dict[str, sqlite3.Row]) -> list[str]:
    """The release items, each named with its project ("Hyprland v0.57.2")."""
    return [_named(feed, row["title"]) for feed, row in items.items() if row["kind"] == "release"]


def in_turns(items: dict[str, sqlite3.Row]) -> list[sqlite3.Row]:
    """The other items, taking the kinds in turns, rarest first, so that no kind with
    many feeds fills every place."""
    by_kind = [[row for row in items.values() if row["kind"] == kind] for kind in KIND_ORDER]
    taken: list[sqlite3.Row] = []
    for turn in range(max(map(len, by_kind), default=0)):
        taken += [rows[turn] for rows in by_kind if turn < len(rows)]
    return taken


def recent(conn: sqlite3.Connection, kind: str, limit: int, per_feed: int) -> list[sqlite3.Row]:
    """The newest items of one kind, at most `per_feed` from a feed, so a feed that
    writes fifty a day leaves room for one that writes one a week."""
    taken: list[sqlite3.Row] = []
    count: dict[str, int] = {}
    for row in conn.execute(
        "SELECT feed, title, link, coalesce(published_at, first_seen_at) AS at, first_seen_at"
        " FROM news_items WHERE kind = ? ORDER BY at DESC, item_key",
        (kind,),
    ):
        if count.get(row["feed"], 0) >= per_feed:
            continue
        count[row["feed"]] = count.get(row["feed"], 0) + 1
        taken.append(row)
        if len(taken) == limit:
            break
    return taken


def headlines(conn: sqlite3.Connection, now: datetime, limit: int = 5) -> list[str]:
    """At most `limit` lines of the last day's news: new releases on one line, then the
    newest item of each other feed, the kinds in turns."""
    items = newest(conn, now)
    lines = []
    if names := releases(items):
        lines.append(_short("Releases: " + ", ".join(names)))
    lines += [f"{row['feed']}: {_short(row['title'])}" for row in in_turns(items)]
    return lines[:limit]
