from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from overview import daily, school
from overview.collectors import NotSetUp, i4
from overview.config import Config, ConfigError, parse_config

PRAGUE = ZoneInfo("Europe/Prague")
SCHOOL = "https://i4.example.cz/"
PASSWORD = "s3cret_pass"


def ms(day: str) -> int:
    """i4's date: JavaScript milliseconds of local midnight."""
    return int(datetime.fromisoformat(day).replace(tzinfo=PRAGUE).timestamp() * 1000)


def answer(*rows) -> dict:
    """A classification.show.my.grades answer: (subject, sid, grades) rows."""
    return {
        "categories": [],
        "teachers": [],
        "items": [{"subject": {"name": n, "sid": sid}, "grades": g} for n, sid, g in rows],
    }


def announced(day: str, topic: str) -> dict:
    return {"type": "placeholder", "content": topic, "date": ms(day), "cat": 1}


def grade(day: str, value: str, topic: str = "") -> dict:
    return {"type": "common", "content": topic, "date": ms(day), "value": value, "cat": 1}


@pytest.fixture
def first_half():
    return answer(
        (
            "Matematika",
            "M",
            [grade("2026-11-20", "2", "Funkce"), None, announced("2026-12-11", "Derivace")],
        ),
        ("Fyzika", "F", [announced("2026-12-07", "")]),
        (
            "Angličtina",
            "A",
            [grade("2026-11-25", "1-", "Unit 4"), grade("2026-11-25", "1", "Unit 4")],
        ),
    )


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path, i4_user="novak.ja21", i4_url=SCHOOL)


class FakeI4:
    def __init__(self, grades=None, refuse=None, error=None):
        self.grades = grades
        self.refuse = refuse
        self.error = error
        self.calls = []

    def __call__(self, url, user, password):
        self.calls.append((url, user, password))
        if self.refuse:
            raise i4.LoginRefused(self.refuse)
        if self.error:
            raise i4.I4Error(self.error)
        return self.grades


class FakePage:
    """The page's request function as i4 answers it: grades only once the grades module is
    open, which takes asking for its config, and only for a half that has started."""

    def __init__(self, halves, current=1, module_opens=True):
        self.halves = halves
        self.current = current
        self.module_opens = module_opens
        self.open = False
        self.asked = []

    def evaluate(self, script, args):
        from playwright.sync_api import Error

        assert script == i4.ASK
        command, extra, _ = args
        self.asked.append((command, extra.get("period")))
        if command == "classification.module.config" and self.module_opens:
            self.open = True
            return {"config": {"period": self.current, "readonly": False}, "panels": []}
        if command == "classification.show.my.grades" and self.open:
            if extra["period"] > self.current:
                raise Error("Neplatný argument.")
            return self.halves[extra["period"]]
        raise Error("Přístup odepřen")


def test_grades_are_asked_for_once_the_grades_module_is_open(first_half):
    page = FakePage({1: first_half})

    assert i4._grades(page) == {1: first_half, 2: {"items": []}}
    assert page.asked == [
        ("classification.module.config", None),
        ("classification.show.my.grades", 1),
    ]

    second_half = answer(("Fyzika", "F", [grade("2027-03-01", "3")]))
    page = FakePage({1: first_half, 2: second_half}, current=2)
    assert i4._grades(page) == {1: first_half, 2: second_half}

    with pytest.raises(i4.I4Error, match="the grades module did not open: Přístup odepřen"):
        i4._grades(FakePage({1: first_half}, module_opens=False))


def test_a_half_that_has_not_started_clears_last_years_items(conn, cfg, now, first_half):
    last_year = answer(("Fyzika", "F", [grade("2026-03-01", "3")]))
    collect(conn, cfg, now, FakeI4({1: first_half, 2: last_year}))
    assert ("grade", "Fyzika", "", "2026-03-01", "3") in school_rows(conn)

    stats = collect(conn, cfg, now, FakeI4(i4._grades(FakePage({1: first_half}))))

    assert stats.notes == []
    assert ("grade", "Fyzika", "", "2026-03-01", "3") not in school_rows(conn)


def collect(conn, cfg, now, site, forgotten=None):
    return i4.collect(
        conn,
        cfg,
        now,
        browse=site,
        secret=lambda name: PASSWORD,
        forget=(forgotten.append if forgotten is not None else lambda name: None),
        tz=PRAGUE,
    )


def school_rows(conn):
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT kind, subject, topic, day, value FROM school_items ORDER BY day"
        )
    ]


def test_tests_and_grades_are_read_and_collecting_twice_changes_nothing(conn, cfg, now, first_half):
    site = FakeI4({1: first_half, 2: answer()})
    stats = collect(conn, cfg, now, site)
    assert site.calls == [(SCHOOL, "novak.ja21", PASSWORD)]
    assert school_rows(conn) == [
        ("grade", "Matematika", "Funkce", "2026-11-20", "2"),
        ("grade", "Angličtina", "Unit 4", "2026-11-25", "1-"),
        ("grade", "Angličtina", "Unit 4", "2026-11-25", "1"),
        ("test", "Fyzika", "", "2026-12-07", None),
        ("test", "Matematika", "Derivace", "2026-12-11", None),
    ]
    assert (stats.rows_read, stats.rows_changed) == (5, 5)
    assert collect(conn, cfg, now, site).rows_changed == 0


def test_a_marked_test_leaves_the_tests_and_its_grade_arrives(conn, cfg, now, first_half):
    collect(conn, cfg, now, FakeI4({1: first_half}))
    marked = answer(
        (
            "Matematika",
            "M",
            [grade("2026-11-20", "2", "Funkce"), grade("2026-12-11", "1", "Derivace")],
        ),
    )
    collect(conn, cfg, now + timedelta(days=8), FakeI4({1: marked}))
    assert school_rows(conn) == [
        ("grade", "Matematika", "Funkce", "2026-11-20", "2"),
        ("grade", "Matematika", "Derivace", "2026-12-11", "1"),
    ]


def test_the_brief_lines_for_tests_and_new_grades(conn, cfg, now, first_half):
    collect(conn, cfg, now, FakeI4({1: first_half}))
    today = date(2026, 12, 4)
    assert (
        school.tests_line(conn, today)
        == "Tests: Mon 7 Dec Fyzika; Fri 11 Dec Matematika (Derivace)."
    )
    assert school.tests_line(conn, date(2026, 12, 7)).startswith("Tests: today Fyzika; Fri 11 Dec")
    assert school.tests_line(conn, date(2026, 12, 12)) is None
    # The first import is everything there is, so nothing in it counts as new.
    assert school.grades_line(conn, now) is None
    later = now + timedelta(hours=4)
    newer = answer(
        (
            "Matematika",
            "M",
            [grade("2026-11-20", "2", "Funkce"), grade("2026-12-04", "3", "Limity")],
        ),
    )
    collect(conn, cfg, later, FakeI4({1: newer}))
    assert school.grades_line(conn, later) == "New grades: Matematika 3 (Limity)."
    assert school.grades_line(conn, later + timedelta(days=2)) is None
    brief = daily.brief(conn, later, PRAGUE)
    assert "New grades: Matematika 3 (Limity)." in brief.lines


def test_a_half_that_was_not_read_keeps_its_items_and_they_are_not_new_again(
    conn, cfg, now, first_half
):
    second_half = answer(("Chemie", "CH", [announced("2027-02-15", "Kyseliny")]))
    collect(conn, cfg, now, FakeI4({1: first_half, 2: second_half}))
    stats = collect(conn, cfg, now + timedelta(hours=4), FakeI4({2: second_half}))
    assert stats.notes == ["half 1 was not read; its items were kept"]
    assert len(school_rows(conn)) == 6
    later = now + timedelta(hours=8)
    collect(conn, cfg, later, FakeI4({1: first_half, 2: second_half}))
    assert school.grades_line(conn, later) is None


def test_a_refused_login_removes_the_password_so_it_is_tried_once(conn, cfg, now):
    forgotten = []
    with pytest.raises(i4.I4Error, match="refused the login \\(denied\\)"):
        collect(conn, cfg, now, FakeI4(refuse="denied"), forgotten)
    assert forgotten == ["i4"]
    error = conn.execute("SELECT error FROM collector_runs").fetchone()[0]
    assert PASSWORD not in error


def test_other_failures_keep_the_password_and_the_stored_items(conn, cfg, now, first_half):
    collect(conn, cfg, now, FakeI4({1: first_half}))
    forgotten = []
    with pytest.raises(i4.I4Error, match="login answered stop"):
        collect(conn, cfg, now, FakeI4(error="i4: login answered stop"), forgotten)
    assert forgotten == []
    assert len(school_rows(conn)) == 5


def test_without_a_user_or_a_password_i4_is_not_set_up(conn, tmp_path, cfg, now):
    with pytest.raises(NotSetUp, match=r"\[i4\] user"):
        i4.collect(conn, Config(data_dir=tmp_path), now, browse=FakeI4(), secret=lambda n: PASSWORD)
    with pytest.raises(NotSetUp, match="overview secret set i4"):
        i4.collect(conn, cfg, now, browse=FakeI4(), secret=lambda n: None)


def test_dates_come_as_javascript_time_or_as_text():
    assert i4._day(ms("2026-12-11"), PRAGUE) == "2026-12-11"
    assert i4._day("2026-12-11 00:00:00", PRAGUE) == "2026-12-11"
    assert i4._day(None, PRAGUE) is None
    assert i4._day(True, PRAGUE) is None


def test_config_reads_the_i4_user(tmp_path):
    cfg = parse_config({"i4": {"user": "novak.ja21", "url": SCHOOL}}, tmp_path)
    assert (cfg.i4_user, cfg.i4_url) == ("novak.ja21", SCHOOL)
    with pytest.raises(ConfigError, match="i4.url is missing"):
        parse_config({"i4": {"user": "novak.ja21"}}, tmp_path)
    with pytest.raises(ConfigError, match="i4.user"):
        parse_config({"i4": {"user": "Jan Novák"}}, tmp_path)
    with pytest.raises(ConfigError, match="i4.url"):
        parse_config({"i4": {"user": "novak.ja21", "url": "http://i4.example"}}, tmp_path)
