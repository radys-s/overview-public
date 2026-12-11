import json
import stat
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import pytest

from overview import browser, daily, school
from overview.collectors import NotSetUp, microsoft
from overview.config import Config

PRAGUE = ZoneInfo("Europe/Prague")
API = "https://assignments.onenote.com/api/v1.0/edu/me"


def test_the_kept_sign_in_is_the_persistent_login_cookie():
    end = datetime(2027, 3, 5, 12, 0, tzinfo=UTC)
    cookies = [
        {"name": "ESTSAUTH", "expires": -1},
        {"name": microsoft.KEPT, "expires": end.timestamp()},
        {"name": "buid", "expires": end.timestamp() + 999},
    ]
    assert microsoft.kept_until(cookies) == end
    # "Stay signed in?" answered No leaves only a session cookie: nothing is kept.
    assert microsoft.kept_until([{"name": microsoft.KEPT, "expires": -1}]) is None
    assert microsoft.kept_until([]) is None


@pytest.mark.posix_only
def test_a_profile_folder_is_readable_by_its_owner_alone(tmp_path):
    folder = browser.profile(Config(data_dir=tmp_path), "microsoft")
    assert folder == tmp_path / "browser" / "microsoft" and folder.is_dir()
    for path in (folder, folder.parent):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700


def work_url(where: str) -> str:
    """A work request as the page sends it, spaces as %20."""
    query = {"$filter": where, "$top": "20", "$orderby": "dueDateTime asc"}
    return f"{API}/work?{urlencode(query, quote_via=quote)}"


def test_the_page_lists_are_told_apart_by_their_request():
    assigned = "status eq 'assigned' and isCompleted eq false"
    upcoming = work_url(f"{assigned} and dueDateTime ge 2026-12-06T23:00:00.000Z")
    past = work_url(f"{assigned} and dueDateTime le 2026-12-07T12:12:20.305Z")

    assert microsoft.list_name("GET", f"{API}/classes") == "classes"
    assert microsoft.list_name("GET", upcoming) == "upcoming"
    assert microsoft.list_name("GET", past) == "past"
    assert microsoft.list_name("POST", upcoming) is None
    assert microsoft.list_name("GET", work_url("isCompleted eq true")) is None
    assert microsoft.list_name("GET", f"{API}/work/a1/submissions") is None


def assignment(key, class_id, title, due, state="working"):
    return {
        "id": key,
        "classId": class_id,
        "displayName": title,
        "dueDateTime": due,
        "status": "assigned",
        "submissions": [{"status": state}],
    }


def page_lists(upcoming=(), past=()):
    classes = [{"id": "c1", "name": "Fyzika  4.B"}, {"id": "c2", "name": "Matematika"}]
    return {
        "classes": {"value": classes},
        "upcoming": {"value": list(upcoming)},
        "past": {"value": list(past)},
    }


def test_work_not_turned_in_is_kept_under_its_local_due_day():
    lists = page_lists(
        upcoming=[
            assignment("a1", "c1", " Protokol\n 3 ", "2026-12-17T22:59:00Z"),
            # 00:30 the next day in Prague.
            assignment("a2", "c2", "Sada 2", "2026-12-17T23:30:00Z"),
            assignment("a3", "c2", "Turned in", "2026-12-18T10:00:00Z", "submitted"),
            assignment("a4", "c2", "Marked", "2026-12-18T10:00:00Z", "returned"),
            assignment("a5", "gone", "From a class not listed", "2026-12-19T10:00:00Z"),
            {"id": "a6", "classId": "c1", "displayName": "No due time", "submissions": []},
        ],
        past=[
            assignment("a1", "c1", "Protokol 3", "2026-12-17T22:59:00Z"),
            assignment("a7", "c1", "To redo", "2026-12-01T07:00:00.0000000Z", "reassigned"),
        ],
    )

    assert microsoft.items(lists, PRAGUE) == [
        ("a1", {"subject": "Fyzika 4.B", "topic": "Protokol 3", "day": "2026-12-17"}),
        ("a2", {"subject": "Matematika", "topic": "Sada 2", "day": "2026-12-18"}),
        ("a5", {"subject": "?", "topic": "From a class not listed", "day": "2026-12-19"}),
        ("a7", {"subject": "Fyzika 4.B", "topic": "To redo", "day": "2026-12-01"}),
    ]


@pytest.fixture
def cfg(tmp_path):
    cfg = Config(data_dir=tmp_path)
    # A profile a browser has opened, as after the sign-in.
    (browser.profile(cfg, "microsoft") / "Default").mkdir()
    return cfg


def collect(conn, cfg, now, lists):
    return microsoft.collect(conn, cfg, now, browse=lambda c: lists, tz=PRAGUE)


def stored(conn):
    rows = conn.execute(
        "SELECT item_key, source, kind, subject, topic, day, value FROM school_items"
        " ORDER BY item_key"
    )
    return [tuple(r) for r in rows]


def test_the_stored_assignments_mirror_the_work_not_turned_in(conn, cfg, now):
    first = page_lists(
        upcoming=[
            assignment("a1", "c1", "Protokol 3", "2026-12-07T07:00:00Z"),
            assignment("a2", "c2", "Sada 2", "2026-12-10T22:59:00Z"),
        ]
    )
    stats = collect(conn, cfg, now, first)
    assert (stats.rows_read, stats.rows_changed) == (2, 2)
    assert collect(conn, cfg, now, first).rows_changed == 0

    turned_in = page_lists(
        upcoming=[
            assignment("a1", "c1", "Protokol 3", "2026-12-07T07:00:00Z", "submitted"),
            assignment("a2", "c2", "Sada 2", "2026-12-10T22:59:00Z"),
        ]
    )
    stats = collect(conn, cfg, now + timedelta(hours=4), turned_in)

    assert (stats.rows_read, stats.rows_changed) == (1, 1)
    assert stored(conn) == [
        ("a2", "teams", "assignment", "Matematika", "Sada 2", "2026-12-10", None)
    ]


def test_a_failed_read_keeps_the_stored_assignments(conn, cfg, now):
    collect(conn, cfg, now, page_lists(upcoming=[assignment("a1", "c1", "P", "2026-12-07T07:00Z")]))

    def signed_out(cfg):
        raise microsoft.TeamsError("Microsoft asks for a new sign-in")

    with pytest.raises(microsoft.TeamsError):
        microsoft.collect(conn, cfg, now + timedelta(hours=4), browse=signed_out, tz=PRAGUE)
    assert [row[0] for row in stored(conn)] == ["a1"]


def test_before_the_first_sign_in_teams_is_not_set_up(conn, tmp_path, now):
    def no_browser(cfg):
        raise AssertionError("no browser starts before the first sign-in")

    with pytest.raises(NotSetUp, match="overview microsoft signin"):
        microsoft.collect(conn, Config(data_dir=tmp_path), now, browse=no_browser)
    assert conn.execute("SELECT count(*) FROM collector_runs").fetchone()[0] == 0


class Answer:
    """A response of the page, as far as the reader looks at it."""

    def __init__(self, status=200, body=None, text=None):
        self.status, self.ok = status, 200 <= status < 300
        self.body, self.text = body, text

    def json(self):
        return json.loads(self.text) if self.text is not None else self.body


def test_a_list_that_is_not_what_the_page_expects_fails_the_run():
    assert microsoft._body(Answer(body={"value": []})) == {"value": []}
    for answer, reason in (
        (Answer(401), "HTTP 401"),
        (Answer(text="<html>"), "changed its form"),
        (Answer(body={"error": {"code": "x"}}), "changed its form"),
    ):
        with pytest.raises(microsoft.TeamsError, match=reason):
            microsoft._body(answer)


def test_the_brief_lists_work_due_in_two_weeks_and_up_to_a_week_overdue(conn, cfg, now):
    # now is Friday 4 December, 16:00 in Prague.
    lists = page_lists(
        upcoming=[
            assignment("a1", "c2", "Sada 2", "2026-12-04T22:00:00Z"),
            assignment("a2", "c1", "Protokol 3", "2026-12-05T07:00:00Z"),
            assignment("a3", "c1", "Fifteen days out", "2026-12-19T07:00:00Z"),
        ],
        past=[
            assignment("a4", "c2", "A week late", "2026-11-27T07:00:00Z"),
            assignment("a5", "c2", "Eight days late", "2026-11-26T07:00:00Z"),
        ],
    )
    collect(conn, cfg, now, lists)

    line = (
        "Assignments: overdue since Fri 27 Nov Matematika (A week late);"
        " today Matematika (Sada 2); tomorrow Fyzika 4.B (Protokol 3)."
    )
    assert school.assignments_line(conn, date(2026, 12, 4)) == line
    assert line in daily.brief(conn, now, PRAGUE).lines
    assert school.assignments_line(conn, date(2027, 1, 4)) is None
