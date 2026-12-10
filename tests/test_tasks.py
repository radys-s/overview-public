from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from overview import days, projects, tasks

TODAY = date(2026, 12, 4)  # a Friday
PRAGUE = ZoneInfo("Europe/Prague")


@pytest.mark.parametrize(
    ("clock", "day"),
    [
        ("2026-12-04T23:30:00+01:00", date(2026, 12, 4)),
        ("2026-12-05T00:30:00+01:00", date(2026, 12, 4)),
        ("2026-12-05T03:59:00+01:00", date(2026, 12, 4)),
        ("2026-12-05T04:00:00+01:00", date(2026, 12, 5)),
        ("2026-12-05T02:30:00+00:00", date(2026, 12, 4)),  # 03:30 in Prague
    ],
)
def test_a_day_runs_from_four_to_four_local_time(clock, day):
    assert days.lived_day(datetime.fromisoformat(clock), PRAGUE) == day


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("today", date(2026, 12, 4)),
        ("Tomorrow", date(2026, 12, 5)),
        ("yesterday", date(2026, 12, 3)),
        ("+3", date(2026, 12, 7)),
        ("mon", date(2026, 12, 7)),
        ("friday", date(2026, 12, 11)),  # today is Friday: the next one
        ("2026-12-24", date(2026, 12, 24)),
    ],
)
def test_a_day_can_be_written_in_words(text, day):
    assert days.parse_day(text, TODAY) == day


@pytest.mark.parametrize("text", ["", "soon", "fries", "2026-13-01", "+x"])
def test_a_day_that_is_not_understood_is_refused(text):
    with pytest.raises(days.DayError, match="is not a day"):
        days.parse_day(text, TODAY)


def titles(rows):
    return [(r["title"], r["when"]) for r in rows]


def test_open_tasks_come_most_urgent_first(conn, now):
    tasks.add(conn, "someday thing", now)
    tasks.add(conn, "next week", now, due=date(2026, 12, 10))
    tasks.add(conn, "due today", now, due=TODAY)
    tasks.add(conn, "late", now, due=date(2026, 12, 1))

    assert titles(tasks.open_tasks(conn, TODAY)) == [
        ("late", "overdue"),
        ("due today", "today"),
        ("next week", "later"),
        ("someday thing", "someday"),
    ]


def test_a_task_carries_its_project(conn, now):
    projects.add_project(conn, slug="alpha", name="Alpha", area="personal")
    tasks.add(conn, "  fix   the login ", now, project="alpha")
    (task,) = tasks.open_tasks(conn, TODAY)
    assert (task["title"], task["project"], task["project_name"]) == (
        "fix the login",
        "alpha",
        "Alpha",
    )


def test_a_done_task_leaves_the_open_list_and_is_listed_for_its_day(conn, now):
    first = tasks.add(conn, "one", now, due=TODAY)
    tasks.add(conn, "two", now, due=TODAY)

    assert tasks.done(conn, first, now, TODAY) is None

    assert titles(tasks.open_tasks(conn, TODAY)) == [("two", "today")]
    assert [t["title"] for t in tasks.done_on(conn, TODAY)] == ["one"]
    assert tasks.done_on(conn, date(2026, 12, 3)) == []


def test_marking_a_done_task_done_again_changes_nothing(conn, now):
    task = tasks.add(conn, "daily", now, due=TODAY, repeat="daily")
    tasks.done(conn, task, now, TODAY)
    assert tasks.done(conn, task, now, TODAY) is None
    assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 2


@pytest.mark.parametrize(
    ("repeat", "due", "done_day", "next_due"),
    [
        ("daily", "2026-12-04", "2026-12-04", "2026-12-05"),
        ("daily", "2026-11-27", "2026-12-04", "2026-12-05"),  # skipped for a week: back once
        ("daily", "2026-12-06", "2026-12-04", "2026-12-07"),  # done ahead of time
        ("weekdays", "2026-12-04", "2026-12-04", "2026-12-07"),  # Friday to Monday
        ("weekdays", "2026-12-03", "2026-12-05", "2026-12-07"),  # done on Saturday
        ("weekly", "2026-12-04", "2026-12-04", "2026-12-11"),
        ("weekly", "2026-11-20", "2026-12-04", "2026-12-11"),  # keeps its weekday
        ("weekly", None, "2026-12-04", "2026-12-11"),
    ],
)
def test_a_repeating_task_comes_back_on_its_next_day(conn, now, repeat, due, done_day, next_due):
    task = tasks.add(
        conn, "water plants", now, due=date.fromisoformat(due) if due else None, repeat=repeat
    )

    following = tasks.done(conn, task, now, date.fromisoformat(done_day))

    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (following,)).fetchone()
    assert (row["title"], row["due_day"], row["repeat"], row["done_day"]) == (
        "water plants",
        next_due,
        repeat,
        None,
    )


def status_of(conn, task_id):
    open_ = {t["id"]: t["status"] for t in tasks.open_tasks(conn, TODAY)}
    done = {t["id"]: t["status"] for t in tasks.done_on(conn, TODAY)}
    return open_.get(task_id) or done.get(task_id)


def test_a_task_goes_from_to_do_to_working_on_it_to_done_and_back(conn, now):
    task = tasks.add(conn, "essay", now, due=TODAY)
    assert status_of(conn, task) == "todo"

    tasks.set_status(conn, task, "working", now, TODAY)
    assert status_of(conn, task) == "working"

    assert tasks.set_status(conn, task, "done", now, TODAY) is None
    assert status_of(conn, task) == "done"

    tasks.set_status(conn, task, "working", now, TODAY)
    assert status_of(conn, task) == "working"
    assert tasks.done_on(conn, TODAY) == []

    tasks.set_status(conn, task, "todo", now, TODAY)
    assert status_of(conn, task) == "todo"


def test_a_repeating_task_that_is_done_is_not_reopened(conn, now):
    task = tasks.add(conn, "stretch", now, due=TODAY, repeat="daily")
    tasks.set_status(conn, task, "working", now, TODAY)
    following = tasks.set_status(conn, task, "done", now, TODAY)

    with pytest.raises(tasks.TaskError, match="already planned"):
        tasks.set_status(conn, task, "todo", now, TODAY)
    assert status_of(conn, task) == "done"
    assert (
        conn.execute("SELECT started_at FROM tasks WHERE id = ?", (following,)).fetchone()[0]
        is None
    )


def test_an_unknown_status_is_refused(conn, now):
    task = tasks.add(conn, "x", now)
    with pytest.raises(tasks.TaskError, match="status must be one of"):
        tasks.set_status(conn, task, "blocked", now, TODAY)


def test_a_task_can_be_moved_and_dropped(conn, now):
    task = tasks.add(conn, "call", now, due=TODAY)
    tasks.move(conn, task, date(2026, 12, 9))
    assert titles(tasks.open_tasks(conn, TODAY)) == [("call", "later")]
    tasks.move(conn, task, None)
    assert titles(tasks.open_tasks(conn, TODAY)) == [("call", "someday")]
    tasks.drop(conn, task)
    assert tasks.open_tasks(conn, TODAY) == []


def test_what_cannot_be_stored_or_found_is_refused(conn, now):
    with pytest.raises(tasks.TaskError, match="no text"):
        tasks.add(conn, "   ", now)
    with pytest.raises(tasks.TaskError, match="repeat must be one of"):
        tasks.add(conn, "x", now, repeat="hourly")
    with pytest.raises(tasks.TaskError, match="no project with the slug"):
        tasks.add(conn, "x", now, project="missing")
    for action in (
        lambda: tasks.done(conn, 99, now, TODAY),
        lambda: tasks.move(conn, 99, TODAY),
        lambda: tasks.drop(conn, 99),
    ):
        with pytest.raises(tasks.TaskError, match="no task 99"):
            action()


def test_done_at_is_stored_in_utc(conn):
    moment = datetime(2026, 12, 4, 23, 30, tzinfo=PRAGUE)
    task = tasks.add(conn, "x", moment)
    tasks.done(conn, task, moment, TODAY)
    row = conn.execute("SELECT created_at, done_at FROM tasks").fetchone()
    assert row["done_at"] == "2026-12-04T22:30:00Z" == row["created_at"]
    assert moment.astimezone(UTC).hour == 22


@pytest.mark.parametrize(
    ("text", "entry"),
    [
        ("Fix the login #alpha @fri", tasks.Entry("Fix the login", date(2026, 12, 11), "alpha")),
        ("Water the plants @daily", tasks.Entry("Water the plants", None, None, "daily")),
        ("@tomorrow   call   Alex", tasks.Entry("call Alex", date(2026, 12, 5))),
        ("mail alex@example.com about #2", tasks.Entry("mail alex@example.com about", None, "2")),
        ("plain words # @", tasks.Entry("plain words # @")),
    ],
)
def test_a_task_typed_on_one_line_is_read_into_its_parts(text, entry):
    assert tasks.parse_entry(text, TODAY) == entry


def test_an_unknown_day_in_a_typed_task_is_refused():
    with pytest.raises(tasks.TaskError, match="is not a day"):
        tasks.parse_entry("call @someday", TODAY)


def test_a_repeating_task_without_a_day_is_due_today(conn, now):
    task_id = tasks.add(conn, "Water plants", now, repeat="daily")
    (task,) = tasks.open_tasks(conn, TODAY)
    assert (task["id"], task["due_day"], task["when"]) == (task_id, "2026-12-04", "today")
