from datetime import UTC, date, datetime, timedelta

import pytest

from overview import me, projects
from overview.collectors import SPAN_STAMP
from overview.config import ConfigError, Goal, parse_config


def span(conn, start, minutes, project):
    """Active time on a project from `start` ("2026-12-04 09:00", UTC) for `minutes`."""
    begin = datetime.fromisoformat(start).replace(tzinfo=UTC)
    conn.execute(
        "INSERT INTO activity_spans (start_at, end_at, day, seconds, app, project_id)"
        " VALUES (?, ?, ?, ?, 'code', ?)",
        (
            begin.strftime(SPAN_STAMP),
            (begin + timedelta(minutes=minutes)).strftime(SPAN_STAMP),
            begin.date().isoformat(),
            60 * minutes,
            project,
        ),
    )


# The pinned clock is Friday 2026-12-04 15:00 UTC, so the week began Monday 30 Nov 04:00.


@pytest.fixture
def work(conn):
    return projects.add_project(conn, slug="job", name="Job", area="work")


def test_week_start_is_the_monday():
    assert me.week_start(date(2026, 12, 4)) == date(2026, 11, 30)
    assert me.week_start(date(2026, 11, 30)) == date(2026, 11, 30)


def test_countdown_goal_counts_days_and_drops_once_past(conn, now):
    rows = me.goals(
        conn,
        [
            Goal("Exam", day=date(2026, 12, 6)),
            Goal("Today", day=date(2026, 12, 4)),
            Goal("Gone", day=date(2026, 12, 3)),
        ],
        now,
        UTC,
    )
    assert [(r["name"], r["value"]) for r in rows] == [("Exam", "2 days"), ("Today", "today")]
    assert rows[0]["note"] == "6 December 2026"
    assert rows[0]["share"] is None


def test_weekly_goal_counts_only_this_week_and_its_area(conn, now, work):
    other = projects.add_project(conn, slug="fun", name="Fun", area="personal")
    span(conn, "2026-11-30 05:00", 90, work)  # this week
    span(conn, "2026-11-30 03:00", 60, work)  # before Monday 04:00: last week
    span(conn, "2026-12-02 10:00", 60, other)  # another area
    rows = me.goals(conn, [Goal("Job", hours=3, area="work")], now, UTC)
    assert rows[0]["value"] == "1 h 30 min of 3 h this week"
    assert rows[0]["short"] == "1.5 / 3 h"
    assert rows[0]["note"] == "1 h 30 min to go"
    assert rows[0]["share"] == 50.0
    assert not rows[0]["done"]


def test_weekly_goal_reached(conn, now, work):
    span(conn, "2026-12-01 09:00", 120, work)
    (row,) = me.goals(conn, [Goal("Job", hours=1, project="job")], now, UTC)
    assert row["done"] and row["note"] == "reached" and row["share"] == 100.0


def test_week_compares_with_last_week_by_the_same_moment(conn, now, work):
    span(conn, "2026-12-01 09:00", 60, work)  # this week
    span(conn, "2026-11-24 09:00", 30, work)  # last week, before the same moment
    span(conn, "2026-11-27 16:00", 30, work)  # last week, after the same moment: not counted
    got = me.week(conn, now, UTC)
    first = got["rows"][0]
    assert (first["label"], first["this"], first["last"]) == (
        "At the computer",
        "1 h 00 min",
        "30 min",
    )
    assert first["way"] == "up" and first["change"].startswith("+")
    assert got["rows"][-1]["this"] == "Job, 1 h 00 min"
    assert got["since"] == "Mon 30 Nov"


def test_streaks_count_up_to_yesterday_and_keep_the_best():
    found = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-12-02", "2026-12-03"]
    assert me._streaks(found, date(2026, 12, 4)) == (2, 3)
    assert me._streaks(found, date(2026, 12, 6)) == (0, 3)


def test_sentence_leads_with_the_countdown_then_the_weekly_goal():
    rows = [
        {"kind": "weekly", "name": "Job", "value": "1 h of 3 h this week"},
        {"kind": "countdown", "name": "Exam", "value": "2 days"},
    ]
    assert me.sentence(rows, {}) == "2 days to Exam, 1 h of 3 h for Job this week."
    assert me.sentence([], {"active": 3600, "commits": 1}) == (
        "1 h 00 min at the computer and 1 commit this week so far."
    )


def test_goals_config(tmp_path):
    cfg = parse_config(
        {
            "goals": [
                {"name": "Exam", "date": "2027-07-04"},
                {"name": "Job", "hours": 15, "area": "work"},
            ]
        },
        tmp_path,
    )
    assert cfg.goals == (
        Goal("Exam", day=date(2027, 7, 4)),
        Goal("Job", hours=15.0, area="work"),
    )
    for bad in (
        {"name": "x"},
        {"name": "x", "date": "July"},
        {"name": "x", "date": "2027-07-04", "hours": 2},
        {"name": "x", "hours": 0},
        {"name": "x", "hours": 2, "project": "a", "area": "work"},
    ):
        with pytest.raises(ConfigError):
            parse_config({"goals": [bad]}, tmp_path)
