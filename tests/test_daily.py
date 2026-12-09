"""The day at a glance: what a day added up to, the morning brief, and closing the day."""

from datetime import UTC, date, datetime, timedelta

import pytest

from overview import daily, habits, projects, tasks
from overview.daily import DayNumbers

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)  # a Saturday; tz=UTC makes it the lived day
TODAY = date(2026, 12, 5)
YESTERDAY = date(2026, 12, 4)
STAMP = "%Y-%m-%dT%H:%M:%S.%fZ"


def span(conn, start: datetime, minutes: float, *, project_id=None, url=None) -> None:
    end = start + timedelta(minutes=minutes)
    conn.execute(
        "INSERT INTO activity_spans (start_at, end_at, day, seconds, app, url, project_id)"
        " VALUES (?, ?, ?, ?, 'code', ?, ?)",
        (
            start.strftime(STAMP),
            end.strftime(STAMP),
            str(start.date()),
            minutes * 60,
            url,
            project_id,
        ),
    )


def ai_cost(conn, day: str, model: str, cost: float) -> None:
    conn.execute(
        "INSERT INTO ai_usage_daily (day, agent, account, project_key, model, cost_usd)"
        " VALUES (?, 'claude', 'A', 'k', ?, ?)",
        (day, model, cost),
    )


def commit(conn, sha: str, day: str, at: str | None = None) -> None:
    conn.execute(
        "INSERT INTO git_commits (repo, sha, day, authored_at, files, insertions, deletions)"
        " VALUES ('/code/alpha', ?, ?, ?, 1, 1, 0)",
        (sha, day, at or f"{day}T10:00:00Z"),
    )


@pytest.mark.parametrize(
    ("seconds", "said"),
    [(30, "<1 min"), (60, "1 min"), (3599, "59 min"), (3600, "1 h 00 min"), (3725, "1 h 02 min")],
)
def test_a_duration_reads_as_hours_and_minutes(seconds, said):
    assert daily.duration(seconds) == said


def test_a_day_adds_up_computer_time_ai_cost_and_commits_of_that_day_only(conn):
    alpha = projects.add_project(conn, slug="alpha", name="Alpha", area="personal")
    beta = projects.add_project(conn, slug="beta", name="Beta", area="personal")
    span(conn, datetime(2026, 12, 4, 9, 0, tzinfo=UTC), 30, project_id=alpha)
    span(conn, datetime(2026, 12, 4, 10, 0, tzinfo=UTC), 40, project_id=beta)
    span(conn, datetime(2026, 12, 4, 11, 0, tzinfo=UTC), 20, project_id=alpha)
    span(conn, datetime(2026, 12, 4, 12, 0, tzinfo=UTC), 15)
    span(conn, datetime(2026, 12, 5, 9, 0, tzinfo=UTC), 60, project_id=beta)
    ai_cost(conn, "2026-12-04", "fable", 1.25)
    ai_cost(conn, "2026-12-04", "opus", 0.5)
    ai_cost(conn, "2026-12-05", "fable", 9.0)
    for sha, day in (("a1", "2026-12-04"), ("a2", "2026-12-04"), ("a3", "2026-12-05")):
        commit(conn, sha, day)

    assert daily.numbers(conn, YESTERDAY, UTC) == DayNumbers(
        active_seconds=105 * 60,
        project_seconds=90 * 60,
        top_project="Alpha",
        top_project_seconds=50 * 60,
        ai_cost_usd=1.75,
        commits=2,
    )
    assert daily.numbers(conn, date(2026, 12, 3), UTC) == DayNumbers(0, 0, None, 0.0, 0, 0)


def test_the_hours_after_midnight_count_for_the_day_before(conn):
    span(conn, datetime(2026, 12, 4, 23, 0, tzinfo=UTC), 60)
    span(conn, datetime(2026, 12, 5, 2, 0, tzinfo=UTC), 30)
    span(conn, datetime(2026, 12, 5, 4, 0, tzinfo=UTC), 10)
    commit(conn, "late", "2026-12-05", at="2026-12-05T03:59:59Z")
    commit(conn, "morning", "2026-12-05", at="2026-12-05T04:00:00Z")

    yesterday, today = daily.numbers(conn, YESTERDAY, UTC), daily.numbers(conn, TODAY, UTC)

    assert (yesterday.active_seconds, yesterday.commits) == (90 * 60, 1)
    assert (today.active_seconds, today.commits) == (10 * 60, 1)


def test_the_numbers_line_names_only_what_was_tracked():
    assert daily.numbers_line("Yesterday", DayNumbers(0, 0, None, 0, 0, 0)) == (
        "Yesterday: nothing tracked."
    )
    assert daily.numbers_line("Yesterday", DayNumbers(3725, 1800, "Overview", 1200, 1.5, 1)) == (
        "Yesterday: 1 h 02 min at the computer, 30 min on projects (most: Overview, 20 min),"
        " AI 1.50 USD at API prices, 1 commit."
    )
    assert daily.numbers_line("So far", DayNumbers(0, 0, None, 0, 0.75, 2)) == (
        "So far: AI 0.75 USD at API prices, 2 commits."
    )


def test_the_tasks_line_counts_what_is_due_and_names_the_first_three():
    rows = [{"title": "Pay rent", "when": "overdue"}]
    rows += [{"title": t, "when": "today"} for t in ("Invoice", "Bank", "Plants")]
    rows += [{"title": "Someday", "when": "later"}]
    assert daily.tasks_line(rows) == (
        "Tasks: 1 overdue and 3 for today: Pay rent, Invoice, Bank and 1 more."
    )
    assert daily.tasks_line(rows[1:2]) == "Tasks: 1 for today: Invoice."
    assert daily.tasks_line(rows[-1:]) == "Tasks: nothing due today."


def quota(window="weekly", hours: float | None = 10, used=40.0) -> dict:
    resets = NOW + timedelta(hours=hours) if hours is not None else None
    return {
        "provider": "claude",
        "account": "A",
        "window_name": window,
        "resets_at": resets.strftime("%Y-%m-%dT%H:%M:%SZ") if resets else None,
        "used_percent": used,
    }


def test_quota_that_resets_within_a_day_is_named_with_its_reset(conn, monkeypatch):
    left_out = [quota("session", hours=2), quota(hours=None), quota(used=95), quota(hours=30)]
    monkeypatch.setattr(daily.reports, "quota_status", lambda c, at: [quota(), *left_out])
    assert daily.quota_line(conn, NOW, UTC) == (
        "Quota resetting within a day: Claude A weekly at 40% (resets Sat 19:00)."
    )
    monkeypatch.setattr(daily.reports, "quota_status", lambda c, at: left_out)
    assert daily.quota_line(conn, NOW, UTC) is None


def test_the_brief_is_claimed_once_a_day_and_a_release_gives_it_back(conn):
    assert daily.claim_brief(conn, TODAY, NOW)
    assert not daily.claim_brief(conn, TODAY, NOW + timedelta(hours=1))
    assert daily.claim_brief(conn, TODAY + timedelta(days=1), NOW)
    daily.release_brief(conn, TODAY)
    assert daily.claim_brief(conn, TODAY, NOW)


def test_the_brief_names_the_challenge_day_and_what_is_still_open(conn, monkeypatch):
    habits.start_challenge(conn, "90-day challenge", TODAY - timedelta(days=2))
    habits.add(conn, "Talk to someone", challenge="90-day challenge")
    tasks.add(conn, "Send the invoice", NOW, due=TODAY)
    monkeypatch.setattr(daily, "quota_line", lambda c, now, tz=None: "Quota: soon.")

    brief = daily.brief(conn, NOW, UTC)

    assert brief.title == "Saturday 5 December · 90-day challenge: day 3 of 90"
    assert brief.lines == (
        "Yesterday: nothing tracked.",
        "Not answered for yesterday: Talk to someone.",
        "Habits today: Talk to someone (streak 0).",
        "Tasks: 1 for today: Send the invoice.",
        "Quota: soon.",
    )
    assert brief.text().splitlines() == [brief.title, *brief.lines]


def test_an_answered_yesterday_is_not_asked_for_again_and_counts_in_the_streak(conn):
    habits.start_challenge(conn, "90-day challenge", YESTERDAY)
    habit = habits.get(conn, habits.add(conn, "Talk to someone", challenge="90-day challenge"))
    habits.answer(conn, habit, YESTERDAY, True, NOW, TODAY)

    assert daily.brief(conn, NOW, UTC).lines == (
        "Yesterday: nothing tracked.",
        "Habits today: Talk to someone (streak 1).",
        "Tasks: nothing due today.",
    )


def test_without_habits_the_brief_has_no_challenge_and_no_habit_lines(conn):
    brief = daily.brief(conn, NOW, UTC)
    assert brief.title == "Saturday 5 December"
    assert brief.lines == ("Yesterday: nothing tracked.", "Tasks: nothing due today.")


# --- Closing the day -----------------------------------------------------------------------


class Terminal:
    """Answers each prompt by what it asks; the task list for tomorrow comes line by line.

    An answer is given once. Running out of lines for tomorrow is an end of input.
    """

    def __init__(self, answers: dict[str, str], tomorrow: list[str]):
        self.answers = dict(answers)
        self.tomorrow = list(tomorrow)
        self.said: list[str] = []
        self.asked: list[str] = []

    def ask(self, prompt: str) -> str:
        self.asked.append(prompt)
        if prompt == "> ":
            if not self.tomorrow:
                raise EOFError
            return self.tomorrow.pop(0)
        return self.answers.pop(prompt.split(":")[0])

    def say(self, line: str) -> None:
        self.said.append(line)


def test_closing_the_day_answers_habits_settles_tasks_and_plans_tomorrow(conn):
    projects.add_project(conn, slug="alpha", name="Alpha", area="personal")
    habits.start_challenge(conn, "90-day challenge", YESTERDAY)
    habit_id = habits.add(conn, "Talk to someone", challenge="90-day challenge")
    ids = {
        title: tasks.add(conn, title, NOW, due=due)
        for title, due in (
            ("Pay rent", date(2026, 12, 3)),
            ("Send invoice", TODAY),
            ("Call bank", TODAY),
            ("Water plants", TODAY),
            ("Next week", date(2026, 12, 12)),
        )
    }
    term = Terminal(
        {
            "Talk to someone, yesterday": "Y",
            "Talk to someone, today": "no",
            "Pay rent (overdue)": "d",
            "Send invoice (today)": "t",
            "Call bank (today)": "x",
            "Water plants (today)": "",
        },
        tomorrow=["Buy milk", "Call Alex @monday", "Fix it #nowhere", "Plan sprint #alpha", ""],
    )

    closed = daily.evening(conn, NOW, term.ask, term.say, UTC)

    assert term.answers == {}
    assert closed == daily.Closed(answered=2, done=1, moved=1, dropped=1, planned=3)
    (item,) = habits.report(conn, TODAY, UTC)
    assert item.habit.id == habit_id
    assert [s.status for s in item.states] == ["kept", "broken"]
    assert [t["title"] for t in tasks.done_on(conn, TODAY)] == ["Pay rent"]
    due = {t["title"]: t["due_day"] for t in tasks.open_tasks(conn, TODAY)}
    assert due == {
        "Water plants": "2026-12-05",
        "Send invoice": "2026-12-06",
        "Buy milk": "2026-12-06",
        "Plan sprint": "2026-12-06",
        "Call Alex": "2026-12-07",
        "Next week": "2026-12-12",
    }
    assert ids["Call bank"] not in {t["id"] for t in tasks.open_tasks(conn, TODAY)}
    assert term.said[0] == "Closing Saturday 5 December."
    assert any(
        line.startswith("not added: no project with the slug 'nowhere'") for line in term.said
    )
    assert term.said[-1] == (
        "Day closed: 2 habit answer(s), 1 done, 1 moved, 1 dropped, 3 planned for tomorrow."
    )


def test_an_empty_answer_leaves_the_habit_open(conn):
    habits.start_challenge(conn, "90-day challenge", TODAY)
    habits.add(conn, "Talk to someone", challenge="90-day challenge")
    term = Terminal({"Talk to someone, today": "  "}, tomorrow=[])

    assert daily.evening(conn, NOW, term.ask, term.say, UTC).answered == 0
    (item,) = habits.report(conn, TODAY, UTC)
    assert item.state(TODAY).status == "open"


def test_an_end_of_input_stops_closing_and_still_sums_up(conn):
    habits.start_challenge(conn, "90-day challenge", TODAY)
    habits.add(conn, "Talk to someone", challenge="90-day challenge")
    tasks.add(conn, "Send invoice", NOW, due=TODAY)

    def closed_terminal(prompt: str) -> str:
        raise EOFError

    said: list[str] = []
    assert daily.evening(conn, NOW, closed_terminal, said.append, UTC) == daily.Closed()
    assert said[-1].startswith("Day closed: 0 habit answer(s), 0 done")
    assert [t["title"] for t in tasks.open_tasks(conn, TODAY)] == ["Send invoice"]


def test_a_day_the_laptop_broke_is_reported_not_asked(conn):
    habits.start_challenge(conn, "90-day challenge", YESTERDAY)
    habits.add(
        conn,
        "No scrolling",
        kind="avoid",
        challenge="90-day challenge",
        watches=("instagram.com",),
        limit_minutes=5,
    )
    span(conn, datetime(2026, 12, 4, 20, 0, tzinfo=UTC), 10, url="https://www.instagram.com/")
    term = Terminal({"No scrolling, today": ""}, tomorrow=[])

    daily.evening(conn, NOW, term.ask, term.say, UTC)

    assert term.asked == ["No scrolling, today: kept? [y/n, empty skips] ", "> "]
    assert (
        "No scrolling, yesterday: broken by the laptop (10 min on watched pages);"
        " `overview check` changes it."
    ) in term.said


def test_the_brief_opens_with_todays_calendar(conn, now):
    from zoneinfo import ZoneInfo

    prague = ZoneInfo("Europe/Prague")
    conn.execute(
        "INSERT INTO calendar_events (event_key, uid, day, last_day, start_at, end_at, all_day,"
        " title) VALUES ('m|1', 'm', '2026-12-04', '2026-12-04', '2026-12-04T07:00:00Z',"
        " '2026-12-04T08:45:00Z', 0, 'Math test')"
    )
    brief = daily.brief(conn, now, prague)
    assert brief.lines[0] == "Calendar: 08:00 Math test."
    assert brief.lines[1].startswith("Yesterday:")
    later = daily.brief(conn, now + timedelta(days=1), prague)
    assert later.lines[0].startswith("Yesterday:")
