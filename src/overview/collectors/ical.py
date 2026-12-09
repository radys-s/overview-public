"""Calendar: the events of the coming two weeks from a private iCal address.

The address, such as Google Calendar's "secret address in iCal format", is itself the
login, so it lives in the keyring as `calendar` and no message ever contains it. Recurring
events are expanded into their occurrences. An occurrence that disappears from the
calendar (moved, deleted, cancelled) is removed; past ones are kept.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from overview import days, secrets
from overview.collectors import NotSetUp, RunStats, iso, recorded_run, upsert_raw, web
from overview.config import Config

SOURCE = "calendar"
SECRET = "calendar"
BACK = timedelta(days=1)
AHEAD = timedelta(days=14)

Fetch = Callable[[str], bytes]
Secret = Callable[[str], str | None]


class CalendarError(RuntimeError):
    """The calendar could not be fetched or is not an iCal calendar."""


def _fetch(address: str) -> bytes:
    return web.get(address, "calendar")


def _stamp(value: date | datetime) -> str:
    """UTC for a moment (a floating time is local), the day itself for an all-day date."""
    return iso(value) if isinstance(value, datetime) else value.isoformat()


def occurrences(ics: bytes, start: datetime, end: datetime) -> list[dict]:
    """Every occurrence that overlaps [start, end), recurring events expanded."""
    import icalendar  # here, so the brief does not load it
    import recurring_ical_events

    try:
        calendar = icalendar.Calendar.from_ical(ics)
    except ValueError:
        raise CalendarError("calendar: not an iCal calendar") from None
    found = []
    for event in recurring_ical_events.of(calendar, skip_bad_series=True).between(start, end):
        if str(event.get("STATUS", "")).upper() == "CANCELLED":
            continue
        begin = event.decoded("DTSTART")
        if "DTEND" in event:
            finish = event.decoded("DTEND")
        elif "DURATION" in event:
            finish = begin + event.decoded("DURATION")
        else:
            finish = None
        found.append(
            {
                "uid": str(event.get("UID", "")),
                "start": _stamp(begin),
                "end": _stamp(finish) if finish is not None else None,
                "all_day": not isinstance(begin, datetime),
                "title": " ".join(str(event.get("SUMMARY", "")).split()) or "(no title)",
                "location": " ".join(str(event.get("LOCATION", "")).split()) or None,
            }
        )
    return found


def collect(
    conn: sqlite3.Connection,
    cfg: Config,
    now: datetime,
    fetch: Fetch = _fetch,
    secret: Secret = secrets.lookup,
    tz: tzinfo | None = None,
) -> RunStats:
    address = secret(SECRET)
    if not address:
        raise NotSetUp("no calendar address: run `overview secret set calendar`")
    with recorded_run(conn, SOURCE, now) as stats:
        start, end = now - BACK, now + AHEAD
        try:
            body = fetch(address)
        except web.FetchError as exc:
            raise CalendarError(str(exc)) from None
        seen = set()
        for payload in occurrences(body, start, end):
            key = f"{payload['uid']}|{payload['start']}"
            seen.add(key)
            stats.rows_read += 1
            stats.rows_changed += upsert_raw(conn, SOURCE, key, payload, now)
        stats.rows_changed += _drop_gone(conn, seen, start)
        derive(conn, tz)
    return stats


def _drop_gone(conn: sqlite3.Connection, seen: set[str], start: datetime) -> int:
    """Remove the stored occurrences from `start` on that the calendar no longer has."""
    gone = []
    for row in conn.execute(
        "SELECT ext_key, payload FROM raw_events WHERE source = ?", (SOURCE,)
    ).fetchall():
        p = json.loads(row["payload"])
        bound = start.date().isoformat() if p["all_day"] else iso(start)
        if p["start"] >= bound and row["ext_key"] not in seen:
            gone.append((SOURCE, row["ext_key"]))
    conn.executemany("DELETE FROM raw_events WHERE source = ? AND ext_key = ?", gone)
    return len(gone)


def _midnight(day: date, tz: tzinfo | None) -> datetime:
    naive = datetime.combine(day, time(0))
    return (naive.replace(tzinfo=tz) if tz is not None else naive.astimezone()).astimezone(UTC)


def derive(conn: sqlite3.Connection, tz: tzinfo | None = None) -> int:
    """Rebuild calendar_events from raw_events. Returns the number of rows written.

    A timed event belongs to the lived day (04:00 to 04:00) it starts and ends in; an
    all-day event to each date it covers.
    """
    rows = []
    for raw in conn.execute(
        "SELECT ext_key, payload FROM raw_events WHERE source = ?", (SOURCE,)
    ).fetchall():
        p = json.loads(raw["payload"])
        if p["all_day"]:
            first = date.fromisoformat(p["start"])
            after = date.fromisoformat(p["end"]) if p["end"] else first + timedelta(days=1)
            last = max(first, after - timedelta(days=1))
            start_at, end_at = iso(_midnight(first, tz)), iso(_midnight(after, tz))
        else:
            begin = datetime.fromisoformat(p["start"])
            finish = datetime.fromisoformat(p["end"]) if p["end"] else begin
            first = days.lived_day(begin, tz)
            # An event that ends exactly at a day's start does not reach into that day.
            last = max(first, days.lived_day(finish - timedelta(seconds=1), tz))
            start_at, end_at = p["start"], p["end"]
        rows.append(
            (
                raw["ext_key"],
                p["uid"],
                first.isoformat(),
                last.isoformat(),
                start_at,
                end_at,
                int(p["all_day"]),
                p["title"],
                p["location"],
            )
        )
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM calendar_events")
        conn.executemany(
            "INSERT INTO calendar_events (event_key, uid, day, last_day, start_at, end_at,"
            " all_day, title, location) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(rows)


def day_events(conn: sqlite3.Connection, day: date) -> list[sqlite3.Row]:
    """The events on a lived day: all-day ones first, then by start."""
    return conn.execute(
        "SELECT * FROM calendar_events WHERE day <= ? AND last_day >= ?"
        " ORDER BY all_day DESC, start_at, title",
        (day.isoformat(), day.isoformat()),
    ).fetchall()


def day_items(conn: sqlite3.Connection, day: date, tz: tzinfo | None = None) -> list[str]:
    """ "Exam week (all day)", "08:00 Math test": the events of a lived day. A timed event
    over several days shows its start on the first, "until" its end on the last, and
    "all day" in between."""
    parts = []
    shown = day.isoformat()
    for event in day_events(conn, day):
        if event["all_day"] or shown not in (event["day"], event["last_day"]):
            parts.append(f"{event['title']} (all day)")
        elif event["day"] == shown:
            begin = datetime.fromisoformat(event["start_at"]).astimezone(tz)
            parts.append(f"{begin:%H:%M} {event['title']}")
        else:
            finish = datetime.fromisoformat(event["end_at"]).astimezone(tz)
            parts.append(f"until {finish:%H:%M} {event['title']}")
    return parts


def day_line(conn: sqlite3.Connection, day: date, tz: tzinfo | None = None) -> str | None:
    """ "Calendar: Exam week (all day), 08:00 Math test." or None for an empty day."""
    parts = day_items(conn, day, tz)
    return f"Calendar: {', '.join(parts)}." if parts else None
