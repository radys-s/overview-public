from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from overview import aw, db, projects, reports
from overview.api import create_app
from overview.collectors import activity
from overview.collectors.activity import Event, Span
from overview.config import Config

PRAGUE = ZoneInfo("Europe/Prague")
HOME = Path("/home/dev")
T3 = "com.t3tools.T3Code"
WINDOW, AFK, WEB = "aw-watcher-window_pc", "aw-watcher-afk_pc", "aw-watcher-web-chrome"
AFK_ON = {"status": "not-afk"}


def at(clock: str, day: str = "2026-12-04") -> datetime:
    """A UTC moment from "HH:MM" or "HH:MM:SS"."""
    return datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=UTC)


def window(start: str, end: str, app: str, title: str = "") -> Event:
    return Event(at(start), at(end), {"app": app, "title": title})


def afk(start: str, end: str, status: str = "not-afk") -> Event:
    return Event(at(start), at(end), {"status": status})


def tab(start: str, end: str, title: str, url: str, incognito: bool = False) -> Event:
    return Event(at(start), at(end), {"title": title, "url": url, "incognito": incognito})


class FakeAw:
    """An ActivityWatch server holding events per bucket, answering newest first."""

    TYPES = {WINDOW: "currentwindow", AFK: "afkstatus", WEB: "web.tab.current"}

    def __init__(self):
        self.stored: dict[str, list[dict]] = {}
        self.limits: list[int | None] = []

    def add(self, bucket: str, event: Event, ident: int | None = None) -> None:
        rows = self.stored.setdefault(bucket, [])
        rows.append(
            {
                "id": ident if ident is not None else len(rows) + 1,
                # The server's own form: UTC with a "Z".
                "timestamp": event.start.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "duration": (event.end - event.start).total_seconds(),
                "data": dict(event.data),
            }
        )

    def buckets(self) -> dict:
        known = {name: {"type": kind} for name, kind in self.TYPES.items() if name in self.stored}
        return {**known, "aw-watcher-input_pc": {"type": "os.hid.input"}}

    def events(self, bucket, start=None, end=None, limit=None):
        assert start is None and end is None, "a time range makes the server cut events"
        self.limits.append(limit)
        rows = sorted(self.stored.get(bucket, []), key=lambda e: e["timestamp"], reverse=True)
        return rows if limit is None else rows[:limit]


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path)


@pytest.fixture
def alpha(conn):
    return projects.add_project(
        conn, slug="alpha", name="Alpha", area="personal", repo_path="/home/dev/code/alpha"
    )


def stored_spans(conn):
    return [
        (r["start_at"][11:16], r["end_at"][11:16], r["app"], r["project_id"])
        for r in conn.execute("SELECT * FROM activity_spans ORDER BY start_at")
    ]


# --- spans ---------------------------------------------------------------------------------


def test_window_time_counts_only_while_at_the_computer():
    result = list(
        activity.spans(
            [window("10:00", "10:30", "editor", "notes")],
            [afk("10:00", "10:10"), afk("10:10", "10:20", "afk"), afk("10:20", "10:40")],
            [],
        )
    )
    assert result == [
        Span(at("10:00"), at("10:10"), "editor", "notes", None),
        Span(at("10:20"), at("10:30"), "editor", "notes", None),
    ]


def test_time_without_a_window_record_is_not_counted():
    result = list(
        activity.spans(
            [window("10:00", "10:05", "editor"), window("10:20", "10:25", "editor")],
            [afk("09:00", "11:00")],
            [],
        )
    )
    assert [(s.start, s.end) for s in result] == [
        (at("10:00"), at("10:05")),
        (at("10:20"), at("10:25")),
    ]


def test_of_two_windows_recorded_at_once_the_later_one_wins():
    result = list(
        activity.spans(
            [window("10:00", "10:20", "editor"), window("10:10", "10:15", "terminal")],
            [afk("10:00", "11:00")],
            [],
        )
    )
    assert [(s.start, s.end, s.app) for s in result] == [
        (at("10:00"), at("10:10"), "editor"),
        (at("10:10"), at("10:15"), "terminal"),
    ]


def test_touching_not_afk_stretches_do_not_split_a_window():
    result = list(
        activity.spans(
            [window("10:00", "10:30", "editor")], [afk("10:00", "10:10"), afk("10:10", "10:30")], []
        )
    )
    assert [(s.start, s.end) for s in result] == [(at("10:00"), at("10:30"))]


def chrome(start: str, end: str, page: str) -> Event:
    return window(start, end, "google-chrome", f"{page} - Google Chrome")


def one_url(windows, tabs) -> str | None:
    (span,) = activity.spans(windows, [afk("00:00", "23:00")], tabs)
    return span.url


def test_a_browser_window_gets_the_address_of_the_tab_with_its_title():
    tabs = [
        tab("10:00", "10:05", "Docs", "https://example.com/docs"),
        tab("10:05", "10:20", "Mail", "https://mail.example.com/inbox"),
    ]
    assert one_url([chrome("10:06", "10:15", "Mail")], tabs) == "https://mail.example.com/inbox"


def test_of_two_tabs_with_the_same_title_the_one_open_then_is_used():
    tabs = [
        tab("09:00", "09:30", "Home", "https://old.example.com/"),
        tab("10:00", "10:30", "Home", "https://new.example.com/"),
        tab("11:00", "11:30", "Home", "https://later.example.com/"),
    ]
    assert one_url([chrome("10:05", "10:10", "Home")], tabs) == "https://new.example.com/"


def test_a_tab_reported_shortly_before_or_after_still_gives_the_address():
    tabs = [tab("10:00", "10:01", "Docs", "https://example.com/docs")]
    assert one_url([chrome("10:05", "10:08", "Docs")], tabs) == "https://example.com/docs"
    assert one_url([chrome("09:55", "09:58", "Docs")], tabs) == "https://example.com/docs"


def test_a_tab_from_another_time_of_day_is_not_used():
    tabs = [tab("08:00", "08:05", "Docs", "https://example.com/docs")]
    assert one_url([chrome("10:05", "10:08", "Docs")], tabs) is None


def test_a_private_tab_or_another_title_gives_no_address():
    tabs = [
        tab("10:00", "10:30", "Docs", "https://example.com/private", incognito=True),
        tab("10:00", "10:30", "Other", "https://example.com/other"),
    ]
    assert one_url([chrome("10:05", "10:08", "Docs")], tabs) is None


def test_a_window_without_a_recorded_title_has_no_address():
    tabs = [tab("10:00", "10:30", "", "https://example.com/")]
    assert one_url([window("10:05", "10:08", "google-chrome", "")], tabs) is None


def test_a_span_across_local_midnight_is_cut_into_its_days():
    # 23:50 to 00:10 in Prague, which is one hour ahead of UTC in December.
    span = Span(at("22:50"), at("23:10"), "editor", "", None)
    assert list(activity.by_day(span, PRAGUE)) == [
        (date(2026, 12, 4), at("22:50"), at("23:00")),
        (date(2026, 12, 5), at("23:00"), at("23:10")),
    ]


def test_midnight_follows_the_clock_change():
    # Prague is two hours ahead of UTC in summer and one in winter.
    assert activity.midnight(date(2026, 7, 1), PRAGUE) == at("22:00", "2026-06-30")
    assert activity.midnight(date(2026, 12, 1), PRAGUE) == at("23:00", "2026-11-30")


@pytest.mark.parametrize(
    ("url", "site"),
    [
        ("https://www.youtube.com/watch?v=1", "youtube.com"),
        ("http://Docs.Example.com:8080/a", "docs.example.com"),
        ("chrome://newtab/", None),
        ("file:///home/dev/a.html", None),
        ("not a url", None),
        (None, None),
    ],
)
def test_domain_is_the_site_of_a_web_page_only(url, site):
    assert activity.domain(url) == site


# --- collect and derive --------------------------------------------------------------------


def day_of_work() -> FakeAw:
    server = FakeAw()
    server.add(WINDOW, window("10:00", "10:20", T3, "Alpha / Fix the login"))
    server.add(WINDOW, chrome("10:20", "10:30", "Docs"))
    server.add(AFK, afk("10:00", "10:25"))
    server.add(AFK, afk("10:25", "10:30", "afk"))
    server.add(WEB, tab("10:20", "10:30", "Docs", "https://www.example.com/docs"))
    return server


def test_collect_stores_every_event_and_derives_spans_with_projects(conn, cfg, alpha, now):
    stats = activity.collect(conn, cfg, now, client=day_of_work(), home=HOME, tz=PRAGUE)

    assert (stats.rows_read, stats.rows_changed) == (5, 5)
    rows = conn.execute("SELECT * FROM activity_spans ORDER BY start_at").fetchall()
    assert [
        (r["day"], r["seconds"], r["app"], r["domain"], r["project_id"], r["matched_by"])
        for r in rows
    ] == [
        ("2026-12-04", 1200.0, T3, None, alpha, "t3"),
        ("2026-12-04", 300.0, "google-chrome", "example.com", None, None),
    ]
    assert rows[1]["url"] == "https://www.example.com/docs"
    assert rows[0]["start_at"] == "2026-12-04T10:00:00.000000Z"


def test_collecting_twice_changes_nothing(conn, cfg, alpha, now):
    server = day_of_work()
    activity.collect(conn, cfg, now, client=server, home=HOME, tz=PRAGUE)
    before = stored_spans(conn)

    stats = activity.collect(
        conn, cfg, now + timedelta(minutes=15), client=server, home=HOME, tz=PRAGUE
    )

    assert (stats.rows_read, stats.rows_changed) == (5, 0)
    assert stored_spans(conn) == before
    assert conn.execute("SELECT count(*) FROM raw_events").fetchone()[0] == 5


def test_an_event_that_grew_replaces_its_earlier_record(conn, cfg, alpha, now):
    server = FakeAw()
    server.add(WINDOW, window("10:00", "10:10", "editor"))
    server.add(AFK, afk("10:00", "10:10"))
    activity.collect(conn, cfg, now, client=server, home=HOME, tz=PRAGUE)

    for bucket in (WINDOW, AFK):
        server.stored[bucket][0]["duration"] = 1500.0
    stats = activity.collect(
        conn, cfg, now + timedelta(minutes=15), client=server, home=HOME, tz=PRAGUE
    )

    assert stats.rows_changed == 2
    assert stored_spans(conn) == [("10:00", "10:25", "editor", None)]
    assert conn.execute("SELECT count(*) FROM raw_events").fetchone()[0] == 2


def test_a_later_run_reads_only_the_newest_events_and_never_a_time_range(conn, cfg, now):
    server = FakeAw()
    server.add(WINDOW, window("10:00", "10:10", "editor"))
    activity.collect(conn, cfg, now, client=server, home=HOME, tz=PRAGUE)
    assert server.limits == [None]

    activity.collect(conn, cfg, now + timedelta(minutes=15), client=server, home=HOME, tz=PRAGUE)
    assert server.limits[1:] == [activity.PAGE]


def test_reading_reaches_back_until_it_passes_the_cutoff():
    server = FakeAw()
    start = at("00:00")
    for i in range(1000):
        minute = start + timedelta(minutes=i)
        server.add(WINDOW, Event(minute, minute + timedelta(seconds=50), {"app": "editor"}))
    cutoff = start + timedelta(minutes=700)  # 300 events are newer than this

    events = activity._recent(server, WINDOW, cutoff)

    assert server.limits == [200, 800]
    assert len(events) == 800


def test_an_event_without_a_time_or_an_id_is_passed_over(conn, cfg, now):
    class Odd:
        def buckets(self):
            return {WINDOW: {"type": "currentwindow"}}

        def events(self, bucket, limit=None):
            return [
                {"id": 1, "timestamp": "2026-12-04T10:00:00Z", "duration": 600, "data": {}},
                {"id": 2, "duration": 5, "data": {"app": "no time"}},
                {"timestamp": "2026-12-04T11:00:00Z", "data": {"app": "no id"}},
                {"id": 4, "timestamp": "soon", "data": {"app": "odd time"}},
                {"id": 5, "timestamp": "2026-12-04T12:00:00Z", "duration": "long", "data": {}},
            ]

    stats = activity.collect(conn, cfg, now, client=Odd(), home=HOME, tz=PRAGUE)

    assert stats.rows_read == 1


def test_a_private_tab_is_never_stored(conn, cfg, now):
    server = FakeAw()
    server.add(WEB, tab("10:00", "10:05", "Docs", "https://example.com/docs"))
    server.add(WEB, tab("10:05", "10:10", "Secret", "https://example.com/s", incognito=True))

    stats = activity.collect(conn, cfg, now, client=server, home=HOME, tz=PRAGUE)

    assert stats.rows_read == 1
    assert "Secret" not in "".join(r["payload"] for r in conn.execute("SELECT * FROM raw_events"))


def test_a_window_in_front_for_days_keeps_its_time_when_a_later_day_is_rebuilt(conn, cfg, now):
    """The window record starts two days before the work done in it."""
    server = FakeAw()
    server.add(WINDOW, Event(at("15:00", "2026-12-02"), at("09:00"), {"app": "editor"}))
    server.add(AFK, afk("08:00", "09:00"))
    activity.collect(conn, cfg, now, client=server, home=HOME, tz=PRAGUE)
    assert stored_spans(conn) == [("08:00", "09:00", "editor", None)]

    # The next run only sees a new window; it rebuilds 4 December from the stored events.
    server.add(WINDOW, window("09:00", "09:10", "terminal"))
    server.add(AFK, afk("09:00", "09:10"))
    activity.collect(conn, cfg, now + timedelta(minutes=15), client=server, home=HOME, tz=PRAGUE)

    assert stored_spans(conn) == [
        ("08:00", "09:00", "editor", None),
        ("09:00", "09:10", "terminal", None),
    ]


def test_buckets_of_other_kinds_are_not_read(conn, cfg, now):
    server = FakeAw()
    server.add("aw-watcher-input_pc", window("10:00", "10:10", "keys"))
    stats = activity.collect(conn, cfg, now, client=server, home=HOME, tz=PRAGUE)
    assert (stats.rows_read, server.limits) == (0, [])


def test_a_server_that_does_not_answer_fails_the_run_and_is_recorded(conn, cfg, now):
    class Down:
        def buckets(self):
            raise aw.AwError("ActivityWatch is not answering")

    with pytest.raises(aw.AwError):
        activity.collect(conn, cfg, now, client=Down(), home=HOME, tz=PRAGUE)
    run = conn.execute("SELECT ok, error FROM collector_runs WHERE source = 'activity'").fetchone()
    assert run["ok"] == 0 and "not answering" in run["error"]


def test_a_new_event_rebuilds_its_own_day_and_leaves_earlier_days(conn, cfg, now):
    server = FakeAw()
    server.add(WINDOW, Event(at("10:00", "2026-12-03"), at("10:30", "2026-12-03"), {"app": "old"}))
    server.add(AFK, Event(at("09:00", "2026-12-03"), at("11:00", "2026-12-03"), AFK_ON))
    activity.collect(conn, cfg, now, client=server, home=HOME, tz=PRAGUE)
    # Mark the earlier day's row: a rebuild of that day would write it anew.
    conn.execute("UPDATE activity_spans SET matched_by = 'kept'")

    server.add(WINDOW, window("10:00", "10:30", "new"))
    server.add(AFK, afk("09:00", "11:00"))
    activity.collect(conn, cfg, now + timedelta(minutes=15), client=server, home=HOME, tz=PRAGUE)

    rows = conn.execute("SELECT day, app, matched_by FROM activity_spans ORDER BY day").fetchall()
    assert [tuple(r) for r in rows] == [("2026-12-03", "old", "kept"), ("2026-12-04", "new", None)]


def test_a_full_derive_applies_a_project_added_later(conn, cfg, now):
    activity.collect(conn, cfg, now, client=day_of_work(), home=HOME, tz=PRAGUE)
    assert [row[3] for row in stored_spans(conn)] == [None, None]

    alpha = projects.add_project(conn, slug="alpha", name="Alpha", area="personal")
    written = activity.derive(conn, HOME, PRAGUE)

    assert written == 2
    assert [row[3] for row in stored_spans(conn)] == [alpha, None]


def test_a_derive_of_recent_days_reads_through_the_time_index(conn):
    plan = conn.execute(f"EXPLAIN QUERY PLAN {activity.RECENT_EVENTS}", ("2026-12-04",)).fetchall()
    assert any("raw_events_activity_end" in row["detail"] for row in plan)


# --- reports and API -----------------------------------------------------------------------


def test_reports_add_up_time_by_project_app_site_and_day(conn, cfg, alpha, now):
    activity.collect(conn, cfg, now, client=day_of_work(), home=HOME, tz=PRAGUE)
    since = "2026-12-01"

    def pairs(rows):
        return [(r["label"], r["seconds"]) for r in rows]

    assert pairs(reports.time_by_project(conn, since)) == [
        ("Alpha", 1200.0),
        ("outside projects", 300.0),
    ]
    assert pairs(reports.time_by_app(conn, since)) == [(T3, 1200.0), ("google-chrome", 300.0)]
    assert pairs(reports.time_by_site(conn, since)) == [("example.com", 300.0)]
    (day,) = reports.time_by_day(conn, since)
    assert (day["label"], day["seconds"], day["assigned_seconds"]) == ("2026-12-04", 1500.0, 1200.0)
    assert pairs(reports.time_by_group(conn, since)) == [("not sorted", 300.0)]
    assert reports.inbox(conn, since) == [
        {"kind": "site", "pattern": "example.com", "seconds": 300.0}
    ]
    assert reports.time_by_project(conn, "2026-12-05") == []


def test_the_api_returns_the_report_numbers(cfg, now):
    store = db.open(cfg.db_path)
    projects.add_project(store, slug="alpha", name="Alpha", area="personal")
    activity.collect(store, cfg, now, client=day_of_work(), home=HOME, tz=PRAGUE)
    client = TestClient(
        create_app(cfg, today=lambda: date(2026, 12, 4)), base_url="http://localhost"
    )

    body = client.get("/api/time", params={"days": 1}).json()

    assert body["since"] == "2026-12-04"
    assert [(r["label"], r["slug"], r["seconds"]) for r in body["by_project"]] == [
        ("Alpha", "alpha", 1200.0),
        ("outside projects", None, 300.0),
    ]
    assert body["inbox"] == [{"kind": "site", "pattern": "example.com", "seconds": 300.0}]
    assert body["by_group"] == [{"label": "not sorted", "seconds": 300.0}]
    store.close()
