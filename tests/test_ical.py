import http.client
from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pytest

from overview.collectors import NotSetUp, ical, web
from overview.config import Config

PRAGUE = ZoneInfo("Europe/Prague")
ADDRESS = "https://calendar.example.org/ical/private-0123456789abcdef/basic.ics"

EVENTS = {
    "math": """BEGIN:VEVENT
UID:math@test
DTSTART;TZID=Europe/Prague:20261204T080000
DTEND;TZID=Europe/Prague:20261204T094500
SUMMARY:Math test
LOCATION:Room 12
END:VEVENT""",
    "weekly": """BEGIN:VEVENT
UID:weekly@test
DTSTART:20261130T160000Z
DTEND:20261130T170000Z
RRULE:FREQ=WEEKLY;COUNT=4
SUMMARY:Robotics club
END:VEVENT""",
    "trip": """BEGIN:VEVENT
UID:trip@test
DTSTART;VALUE=DATE:20261204
DTEND;VALUE=DATE:20261207
SUMMARY:School trip
END:VEVENT""",
    "cancelled": """BEGIN:VEVENT
UID:cancelled@test
DTSTART:20261205T090000Z
DTEND:20261205T100000Z
STATUS:CANCELLED
SUMMARY:Cancelled thing
END:VEVENT""",
    "late": """BEGIN:VEVENT
UID:late@test
DTSTART;TZID=Europe/Prague:20261204T230000
DTEND;TZID=Europe/Prague:20261205T013000
SUMMARY:Night stream
END:VEVENT""",
    "meeting": """BEGIN:VEVENT
UID:meeting@test
DTSTART:20261202T090000Z
DTEND:20261202T100000Z
SUMMARY:Class meeting
END:VEVENT""",
}


CONFERENCE = """BEGIN:VEVENT
UID:conference@test
DTSTART;TZID=Europe/Prague:20261207T090000
DTEND;TZID=Europe/Prague:20261209T170000
SUMMARY:Conference
END:VEVENT"""


def calendar_of(*events: str) -> bytes:
    body = "\n".join(events)
    text = f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\n{body}\nEND:VCALENDAR\n"
    return text.replace("\n", "\r\n").encode()


def ics(*names: str) -> bytes:
    return calendar_of(*(EVENTS[name] for name in names))


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path)


def collect(conn, cfg, when, body):
    return ical.collect(
        conn, cfg, when, fetch=lambda address: body, secret=lambda name: ADDRESS, tz=PRAGUE
    )


def titles(conn):
    return [
        (row["day"], row["title"])
        for row in conn.execute("SELECT day, title FROM calendar_events ORDER BY start_at, title")
    ]


def test_collect_expands_series_skips_cancelled_and_is_idempotent(conn, cfg, now):
    stats = collect(conn, cfg, now, ics(*EVENTS))
    assert titles(conn) == [
        ("2026-12-04", "School trip"),
        ("2026-12-04", "Math test"),
        ("2026-12-04", "Night stream"),
        ("2026-12-07", "Robotics club"),
        ("2026-12-14", "Robotics club"),
    ]
    assert (stats.rows_read, stats.rows_changed) == (5, 5)
    again = collect(conn, cfg, now, ics(*EVENTS))
    assert (again.rows_read, again.rows_changed) == (5, 0)


def test_a_removed_event_disappears_but_past_ones_stay(conn, cfg, now):
    collect(conn, cfg, now - timedelta(days=3), ics(*EVENTS))
    assert ("2026-12-02", "Class meeting") in titles(conn)
    stats = collect(conn, cfg, now, ics("weekly", "trip", "late"))
    left = titles(conn)
    assert ("2026-12-04", "Math test") not in left
    # Before the read window, so not judged: the calendar may simply not send it any more.
    assert ("2026-12-02", "Class meeting") in left
    assert ("2026-11-30", "Robotics club") in left
    assert stats.notes == []


def test_the_day_line_lists_all_day_events_first_then_times_in_local_time(conn, cfg, now):
    collect(conn, cfg, now, ics(*EVENTS))
    line = ical.day_line(conn, date(2026, 12, 4), PRAGUE)
    assert line == "Calendar: School trip (all day), 08:00 Math test, 23:00 Night stream."
    # The stream ends at 01:30, before the day rolls over at 04:00.
    assert ical.day_line(conn, date(2026, 12, 5), PRAGUE) == "Calendar: School trip (all day)."
    assert ical.day_line(conn, date(2026, 12, 6), PRAGUE) == "Calendar: School trip (all day)."
    assert ical.day_line(conn, date(2026, 12, 7), PRAGUE) == "Calendar: 17:00 Robotics club."
    assert ical.day_line(conn, date(2026, 12, 8), PRAGUE) is None


def test_a_timed_event_over_several_days_shows_its_start_middle_and_end(conn, cfg, now):
    collect(conn, cfg, now, calendar_of(CONFERENCE))
    assert ical.day_line(conn, date(2026, 12, 7), PRAGUE) == "Calendar: 09:00 Conference."
    assert ical.day_line(conn, date(2026, 12, 8), PRAGUE) == "Calendar: Conference (all day)."
    assert ical.day_line(conn, date(2026, 12, 9), PRAGUE) == "Calendar: until 17:00 Conference."


def test_without_an_address_the_calendar_is_not_set_up(conn, cfg, now):
    with pytest.raises(NotSetUp, match="overview secret set calendar"):
        ical.collect(conn, cfg, now, fetch=lambda a: b"", secret=lambda name: None)
    assert conn.execute("SELECT count(*) FROM collector_runs").fetchone()[0] == 0


def test_errors_never_contain_the_private_address(conn, cfg, now, monkeypatch):
    def refuse(url, label, max_bytes=web.MAX_BYTES):
        raise web.FetchError(f"{label}: HTTP 404")

    monkeypatch.setattr(web, "get", refuse)
    with pytest.raises(ical.CalendarError) as caught:
        ical.collect(conn, cfg, now, secret=lambda name: ADDRESS)
    assert str(caught.value) == "calendar: HTTP 404"
    stored = conn.execute("SELECT error FROM collector_runs").fetchone()[0]
    assert "private-" not in stored and "calendar: HTTP 404" in stored
    with pytest.raises(ical.CalendarError, match="not an iCal calendar"):
        collect(conn, cfg, now, b"<html>Sign in</html>")


@pytest.mark.parametrize(
    "failure",
    [
        http.client.InvalidURL(f"URL can't contain control characters. {ADDRESS!r}"),
        http.client.IncompleteRead(b"BEGIN:VCALENDAR"),
    ],
)
def test_a_fetch_error_never_carries_the_address(monkeypatch, failure):
    def urlopen(request, timeout):
        raise failure

    monkeypatch.setattr(web.urllib.request, "urlopen", urlopen)
    with pytest.raises(web.FetchError) as caught:
        web.get(ADDRESS, "calendar")
    assert str(caught.value) == f"calendar: {type(failure).__name__}"
