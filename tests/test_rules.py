from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from overview import cli, db, projects, reports, rules
from overview.attribution import Attribution, Match
from overview.collectors import activity
from overview.collectors.activity import Event

HOME = Path("/home/dev")
PRAGUE = ZoneInfo("Europe/Prague")


@pytest.fixture
def alpha(conn):
    return projects.add_project(conn, slug="alpha", name="Alpha", area="personal")


def match(conn, app="google-chrome", title="Page", url=None):
    return Attribution(conn, HOME).match(app, title, url)


def group_of(conn, **window):
    found = match(conn, **window)
    return found.group if found.matched_by and found.matched_by.startswith("group:") else None


def test_the_starting_set_sorts_well_known_sites_and_apps(conn):
    assert group_of(conn, url="https://www.youtube.com/watch?v=1") == "entertainment"
    assert group_of(conn, url="https://mail.google.com/mail/u/0/") == "communication"
    assert group_of(conn, app="Spotify", title="Song") == "entertainment"
    assert match(conn, url="https://example.com/") == Match(None, None)


def test_a_site_given_to_a_group_covers_its_subdomains(conn):
    rules.assign(conn, "site", "WWW.Example.com", group="learning")
    assert group_of(conn, url="https://example.com/a") == "learning"
    assert group_of(conn, url="https://docs.example.com/") == "learning"
    assert group_of(conn, url="https://notexample.com/") is None


def test_the_longer_site_pattern_wins(conn):
    rules.assign(conn, "site", "google.com", group="other")
    assert group_of(conn, url="https://mail.google.com/") == "communication"
    assert group_of(conn, url="https://maps.google.com/") == "other"


def test_an_app_and_a_title_text_can_be_grouped(conn):
    rules.assign(conn, "app", "Anki", group="learning")
    rules.assign(conn, "title", "lecture notes", group="learning")
    assert group_of(conn, app="anki", title="Deck") == "learning"
    assert group_of(conn, app="editor", title="Week 3 Lecture Notes.md") == "learning"


def test_a_project_wins_over_a_group(conn, alpha):
    rules.assign(conn, "title", "alpha demo", project="alpha")
    found = match(conn, title="Alpha demo", url="https://www.youtube.com/watch?v=1")
    assert found.project_id == alpha and found.group is None


def test_assigning_again_moves_the_pattern_to_its_new_owner(conn, alpha):
    rules.assign(conn, "site", "youtube.com", project="alpha")
    assert match(conn, url="https://youtube.com/x").project_id == alpha
    assert (
        conn.execute("SELECT count(*) FROM group_rules WHERE pattern = 'youtube.com'").fetchone()[0]
        == 0
    )

    rules.assign(conn, "site", "youtube.com", group="learning")
    assert group_of(conn, url="https://youtube.com/x") == "learning"
    assert (
        conn.execute("SELECT count(*) FROM project_rules WHERE pattern = 'youtube.com'").fetchone()[
            0
        ]
        == 0
    )


def test_clear_removes_the_rule(conn):
    assert rules.clear(conn, "site", "youtube.com") == 1
    assert match(conn, url="https://youtube.com/x") == Match(None, None)
    assert rules.clear(conn, "site", "youtube.com") == 0


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"project": "missing"}, "no project with the slug"),
        ({"group": "fun"}, "group must be one of"),
        ({}, "not both and not neither"),
        ({"project": "alpha", "group": "other"}, "not both and not neither"),
    ],
)
def test_a_rule_that_cannot_be_stored_is_refused_with_the_reason(conn, alpha, kwargs, message):
    with pytest.raises(rules.RuleError, match=message):
        rules.assign(conn, "site", "example.com", **kwargs)
    assert (
        conn.execute("SELECT count(*) FROM group_rules WHERE pattern = 'example.com'").fetchone()[0]
        == 0
    )


def test_an_empty_pattern_or_an_unknown_kind_is_refused(conn):
    with pytest.raises(rules.RuleError, match="empty"):
        rules.assign(conn, "site", "  ", group="other")
    with pytest.raises(rules.RuleError, match="kind must be one of"):
        rules.assign(conn, "folder", "x", group="other")


def at(clock: str) -> datetime:
    return datetime.fromisoformat(f"2026-12-04T{clock}").replace(tzinfo=UTC)


def store(conn, now, windows, tabs=()):
    """Put windows (start, end, app, title) and tabs (start, end, title, url) in raw_events."""
    events = [("window", s, e, {"app": app, "title": title}) for s, e, app, title in windows]
    events += [("tab", s, e, {"title": title, "url": url}) for s, e, title, url in tabs]
    events.append(("afk", "00:00", "23:00", {"status": "not-afk"}))
    for ident, (kind, start, end, data) in enumerate(events):
        event = Event(at(start), at(end), data)
        raw = {
            "id": ident,
            "timestamp": event.start.isoformat(),
            "duration": (event.end - event.start).total_seconds(),
            "data": data,
        }
        payload = activity._payload(kind, kind, raw)
        activity.upsert_raw(conn, activity.SOURCE, f"{kind}|{ident}", payload, now)
    activity.derive(conn, HOME, PRAGUE)


def a_morning(conn, now):
    store(
        conn,
        now,
        windows=[
            ("10:00", "10:10", "google-chrome", "Video - Google Chrome"),
            ("10:10", "10:15", "google-chrome", "Docs - Google Chrome"),
            ("10:15", "10:18", "google-chrome", ""),
            ("10:18", "10:20", "omacalc", "Calculator"),
            ("10:20", "10:21", "google-chrome", "Local - Google Chrome"),
        ],
        tabs=[
            ("10:00", "10:10", "Video", "https://www.youtube.com/watch?v=1"),
            ("10:10", "10:15", "Docs", "https://example.com/docs"),
            ("10:20", "10:21", "Local", "file:///tmp/page.html"),
        ],
    )


def test_time_is_reported_by_group_and_the_inbox_lists_only_what_is_not_sorted(conn, now):
    a_morning(conn, now)
    since = "2026-12-04"

    assert [(r["label"], r["seconds"]) for r in reports.time_by_group(conn, since)] == [
        ("entertainment", 600.0),
        ("not sorted", 660.0),
    ]
    assert reports.inbox(conn, since) == [
        {"kind": "site", "pattern": "example.com", "seconds": 300.0},
        {"kind": "browser", "pattern": "google-chrome", "seconds": 240.0},
        {"kind": "app", "pattern": "omacalc", "seconds": 120.0},
    ]
    assert reports.inbox(conn, since, limit=1) == [
        {"kind": "site", "pattern": "example.com", "seconds": 300.0}
    ]


def test_the_assign_command_stores_the_rule_and_rebuilds_the_time(
    tmp_path, monkeypatch, capsys, now
):
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("OVERVIEW_CONFIG", str(config))
    monkeypatch.setenv("OVERVIEW_DATA_DIR", str(tmp_path / "data"))
    conn = db.open(tmp_path / "data" / "overview.sqlite")
    a_morning(conn, now)

    assert cli.main(["assign", "site", "example.com", "--group", "learning"]) == 0
    assert cli.main(["assign", "app", "omacalc", "--group", "other"]) == 0

    groups = {r["label"]: r["seconds"] for r in reports.time_by_group(conn, "2026-12-04")}
    assert groups == {
        "entertainment": 600.0,
        "learning": 300.0,
        "other": 120.0,
        "not sorted": 240.0,
    }
    assert cli.main(["assign", "site", "example.com", "--project", "missing"]) == 2
    assert "no project with the slug" in capsys.readouterr().err
    assert cli.main(["inbox"]) == 0


def test_a_pasted_address_is_stored_as_the_site_it_names(conn):
    rules.assign(conn, "site", "https://www.Example.org/", group="learning")
    assert group_of(conn, url="https://docs.example.org/a") == "learning"


def test_a_site_rule_cannot_take_a_path(conn):
    with pytest.raises(rules.RuleError, match="not a site"):
        rules.assign(conn, "site", "youtube.com/shorts", group="entertainment")
