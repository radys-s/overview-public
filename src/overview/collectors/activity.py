"""Computer activity: which window was in front while the person was at the computer.

Source: the local ActivityWatch server. Three kinds of bucket are read: the front window
(app and title), afk status, and the browser tab the extension reports. Every event is
kept in raw_events; activity_spans is derived from them: active time cut into stretches
with one app, title, page and project.

Active time is window time inside a "not-afk" stretch. Time with no window record (the
watcher was not running, the laptop slept) is not counted at all.
"""

from __future__ import annotations

import json
import sqlite3
from bisect import bisect_right
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from urllib.parse import urlsplit

from overview.attribution import Attribution
from overview.aw import Client
from overview.collectors import SPAN_STAMP, RunStats, recorded_run, upsert_raw
from overview.config import Config
from overview.watcher import page_title

SOURCE = "activity"
KINDS = {"currentwindow": "window", "afkstatus": "afk", "web.tab.current": "tab"}
# Events can still change this long after a run: the last event of a bucket grows, and
# the watcher starts an afk event at the last input, up to three minutes back.
REREAD = timedelta(hours=1)
PAGE = 200
# A page counts as the window's page when the extension reported it this close in time.
TAB_REACH = timedelta(minutes=10)


@dataclass(frozen=True)
class Event:
    start: datetime
    end: datetime
    data: Mapping


@dataclass(frozen=True)
class Span:
    """Active time with one front window. `url` is set for a browser page that is known."""

    start: datetime
    end: datetime
    app: str
    title: str
    url: str | None


def _parse(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp).astimezone(UTC)


def _text(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _payload(bucket: str, kind: str, event: Mapping) -> dict | None:
    """What is stored for one ActivityWatch event; None when it is not a usable event."""
    try:
        start = _parse(event["timestamp"])
        duration = float(event.get("duration") or 0)
        ident = int(event["id"])
    except (KeyError, TypeError, ValueError):
        return None
    data = event.get("data")
    data = data if isinstance(data, dict) else {}
    if kind == "tab" and data.get("incognito"):
        # Private windows are not recorded, also when the extension is allowed in them.
        return None
    return {
        "bucket": bucket,
        "kind": kind,
        "id": ident,
        # One form for every event, so the stored text sorts by time. `end` is start plus
        # duration, stored so that the events of recent days can be found through an index.
        "timestamp": _text(start),
        "end": _text(start + timedelta(seconds=duration)),
        "duration": duration,
        "data": data,
    }


def _recent(client: Client, bucket: str, cutoff: datetime | None) -> list[dict]:
    """A bucket's events back to `cutoff`, unclipped; all of them when there is no cutoff.

    Asking ActivityWatch for a time range cuts events at its edges, which would store a
    shortened event. Asking for the newest N does not, so N grows until it reaches back
    far enough.
    """
    if cutoff is None:
        return client.events(bucket)
    limit = PAGE
    while True:
        events = client.events(bucket, limit=limit)
        if len(events) < limit:
            return events
        try:
            if min(_parse(e["timestamp"]) for e in events) < cutoff:
                return events
        except (KeyError, TypeError, ValueError):
            pass
        limit *= 4


def collect(
    conn: sqlite3.Connection,
    cfg: Config,
    now: datetime,
    client: Client | None = None,
    home: Path | None = None,
    tz: tzinfo | None = None,
) -> RunStats:
    """Store new and changed ActivityWatch events, then rebuild the days they touch."""
    client = client or Client()
    with recorded_run(conn, SOURCE, now) as stats:
        last_ok = conn.execute(
            "SELECT max(started_at) FROM collector_runs WHERE source = ? AND ok = 1", (SOURCE,)
        ).fetchone()[0]
        cutoff = _parse(last_ok) - REREAD if last_ok else None
        earliest: datetime | None = None
        for bucket, meta in sorted(client.buckets().items()):
            kind = KINDS.get(meta.get("type")) if isinstance(meta, dict) else None
            if kind is None:
                continue
            for event in _recent(client, bucket, cutoff):
                payload = _payload(bucket, kind, event)
                if payload is None:
                    continue
                stats.rows_read += 1
                if upsert_raw(conn, SOURCE, f"{bucket}|{payload['id']}", payload, now):
                    stats.rows_changed += 1
                    start = _parse(payload["timestamp"])
                    earliest = start if earliest is None else min(earliest, start)
        if earliest is not None:
            derive(conn, home or Path.home(), tz, since=local_day(earliest, tz))
    return stats


# --- From events to spans ------------------------------------------------------------------


def local_day(moment: datetime, tz: tzinfo | None) -> date:
    """The calendar day of a moment in `tz`, or in the system's zone when tz is None."""
    return moment.astimezone(tz).date()


def midnight(day: date, tz: tzinfo | None) -> datetime:
    """The moment `day` starts in `tz` (the system's zone when None), in UTC."""
    naive = datetime.combine(day, time())
    local = naive.replace(tzinfo=tz) if tz is not None else naive.astimezone()
    return local.astimezone(UTC)


def merged(intervals: Iterable[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Sorted intervals with overlapping and touching ones joined."""
    out: list[tuple[datetime, datetime]] = []
    for start, end in sorted(i for i in intervals if i[1] > i[0]):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


class Tabs:
    """The pages the browser extension reported, looked up by page title and time."""

    def __init__(self, events: Iterable[Event]) -> None:
        self._by_title: dict[str, list[Event]] = {}
        for event in sorted(events, key=lambda e: e.start):
            data = event.data
            title, url = data.get("title"), data.get("url")
            if title and isinstance(url, str) and url and not data.get("incognito"):
                self._by_title.setdefault(title, []).append(event)
        self._starts = {t: [e.start for e in es] for t, es in self._by_title.items()}

    def url(self, page: str, start: datetime, end: datetime) -> str | None:
        """The address of the tab titled `page` that was open then, or closest in time."""
        events = self._by_title.get(page)
        if not events:
            return None
        newest = bisect_right(self._starts[page], end + TAB_REACH)
        best: tuple[float, float] | None = None
        url = None
        for event in reversed(events[max(0, newest - 50) : newest]):
            overlap = (min(end, event.end) - max(start, event.start)).total_seconds()
            if overlap < -TAB_REACH.total_seconds():
                continue
            # More overlap wins; without overlap the smaller gap wins.
            score = (max(overlap, 0.0), min(overlap, 0.0))
            if best is None or score > best:
                best, url = score, event.data["url"]
        return url


def spans(windows: Iterable[Event], afk: Iterable[Event], tabs: Iterable[Event]) -> Iterator[Span]:
    """Window events cut down to the time the person was at the computer, oldest first."""
    active = merged((e.start, e.end) for e in afk if e.data.get("status") == "not-afk")
    pages = Tabs(tabs)
    ordered = sorted(windows, key=lambda e: e.start)
    position = 0
    for index, window in enumerate(ordered):
        end = window.end
        if index + 1 < len(ordered):
            # Two front windows at once cannot be: the later record wins.
            end = min(end, ordered[index + 1].start)
        app = str(window.data.get("app") or "")
        title = str(window.data.get("title") or "")
        while position < len(active) and active[position][1] <= window.start:
            position += 1
        cursor = position
        while cursor < len(active) and active[cursor][0] < end:
            start, stop = max(window.start, active[cursor][0]), min(end, active[cursor][1])
            if stop > start:
                page = page_title(app, title)
                yield Span(start, stop, app, title, pages.url(page, start, stop) if page else None)
            cursor += 1


def by_day(span: Span, tz: tzinfo | None) -> Iterator[tuple[date, datetime, datetime]]:
    """A span as (local day, start, end) pieces, cut at every local midnight it crosses."""
    start = span.start
    while start < span.end:
        day = local_day(start, tz)
        end = min(span.end, midnight(day + timedelta(days=1), tz))
        yield day, start, end
        start = end


def domain(url: str | None) -> str | None:
    """The site of a web address, without "www."; None for anything that is not a web page."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    return host.lower().removeprefix("www.")


# The recent read names its index: left alone, SQLite picks the (source, ext_key) index and
# walks every activity event ever stored.
ALL_EVENTS = f"SELECT payload FROM raw_events WHERE source = '{SOURCE}'"
RECENT_EVENTS = (
    "SELECT payload FROM raw_events INDEXED BY raw_events_activity_end"
    f" WHERE source = '{SOURCE}' AND json_extract(payload, '$.end') >= ?"
)


def _stored_events(conn: sqlite3.Connection, ending_from: datetime | None) -> dict[str, list]:
    """Stored events by kind: all of them, or those that end at or after a moment."""
    if ending_from is None:
        rows = conn.execute(ALL_EVENTS)
    else:
        rows = conn.execute(RECENT_EVENTS, (_text(ending_from),))
    events: dict[str, list[Event]] = {"window": [], "afk": [], "tab": []}
    for row in rows:
        p = json.loads(row["payload"])
        events[p["kind"]].append(Event(_parse(p["timestamp"]), _parse(p["end"]), p["data"]))
    return events


def derive(
    conn: sqlite3.Connection,
    home: Path,
    tz: tzinfo | None = None,
    since: date | None = None,
) -> int:
    """Rebuild activity_spans from raw_events: every day, or the days from `since` on.

    Returns the number of rows written.
    """
    first = midnight(since, tz) if since else None
    # A tab reported shortly before the first moment can still name a page after it.
    events = _stored_events(conn, first - TAB_REACH if first else None)
    attribution = Attribution(conn, home)
    matches: dict[tuple, tuple] = {}
    rows = []
    for span in spans(events["window"], events["afk"], events["tab"]):
        key = (span.app, span.title, span.url)
        if key not in matches:
            match = attribution.match(span.app, span.title, span.url)
            matches[key] = (match.project_id, match.matched_by, match.group)
        project_id, matched_by, group = matches[key]
        for day, start, end in by_day(span, tz):
            if since and day < since:
                continue
            rows.append(
                (
                    start.strftime(SPAN_STAMP),
                    end.strftime(SPAN_STAMP),
                    day.isoformat(),
                    (end - start).total_seconds(),
                    span.app,
                    span.title,
                    span.url,
                    domain(span.url),
                    project_id,
                    matched_by,
                    group,
                )
            )
    conn.execute("BEGIN")
    try:
        if since:
            conn.execute("DELETE FROM activity_spans WHERE day >= ?", (since.isoformat(),))
        else:
            conn.execute("DELETE FROM activity_spans")
        conn.executemany(
            "INSERT INTO activity_spans (start_at, end_at, day, seconds, app, title, url,"
            " domain, project_id, matched_by, time_group)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(rows)
