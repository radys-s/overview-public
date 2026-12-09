from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from overview import days, habits

PRAGUE = ZoneInfo("Europe/Prague")
TODAY = date(2026, 12, 12)  # a Saturday
NOW = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
WATCHED = ("instagram.com", "tiktok.com", "youtube.com/shorts")


@pytest.fixture
def challenge(conn):
    habits.start_challenge(conn, "90-day challenge", date(2026, 12, 7))
    return "90-day challenge"


def add_habit(conn, challenge, **kwargs):
    habit_id = habits.add(
        conn, kwargs.pop("name", "Talk to someone"), challenge=challenge, **kwargs
    )
    return habits.get(conn, habit_id)


def answer(conn, habit, day: str, kept):
    habits.answer(conn, habit, date.fromisoformat(day), kept, NOW, TODAY)


def statuses(item):
    return [(s.day.day, s.status, s.by) for s in item.states]


def span(conn, local_start: str, minutes: float, url: str):
    start = datetime.fromisoformat(local_start).replace(tzinfo=PRAGUE).astimezone(UTC)
    end = start + timedelta(minutes=minutes)
    stamp = "%Y-%m-%dT%H:%M:%S.%fZ"
    conn.execute(
        "INSERT INTO activity_spans (start_at, end_at, day, seconds, app, title, url, domain)"
        " VALUES (?, ?, ?, ?, 'google-chrome', 'Page', ?, 'x')",
        (start.strftime(stamp), end.strftime(stamp), local_start[:10], minutes * 60, url),
    )


def test_a_missed_day_ends_the_streak_and_the_challenge_keeps_counting(conn, challenge):
    habit = add_habit(conn, challenge)
    for day in ("2026-12-07", "2026-12-08", "2026-12-10", "2026-12-11"):
        answer(conn, habit, day, True)
    # 9 December was never answered; today, the 12th, is not answered yet.

    item = habits.progress(conn, habit, TODAY, PRAGUE)

    assert statuses(item) == [
        (7, "kept", "you"),
        (8, "kept", "you"),
        (9, "missed", None),
        (10, "kept", "you"),
        (11, "kept", "you"),
        (12, "open", None),
    ]
    assert (item.day_number, item.total_days) == (6, 90)
    assert (item.kept, item.failed, item.streak, item.best) == (4, 1, 2, 2)


def test_today_counts_once_it_is_answered(conn, challenge):
    habit = add_habit(conn, challenge)
    answer(conn, habit, "2026-12-11", True)
    answer(conn, habit, "2026-12-12", True)
    assert habits.progress(conn, habit, TODAY, PRAGUE).streak == 2

    answer(conn, habit, "2026-12-12", False)
    item = habits.progress(conn, habit, TODAY, PRAGUE)
    assert (item.streak, item.best, item.state(TODAY).status) == (0, 1, "broken")

    answer(conn, habit, "2026-12-12", None)
    assert habits.progress(conn, habit, TODAY, PRAGUE).state(TODAY).status == "open"


def test_watched_pages_on_the_laptop_break_a_day_over_the_limit(conn, challenge):
    habit = add_habit(
        conn, challenge, name="No scrolling", kind="avoid", watches=WATCHED, limit_minutes=5
    )
    span(conn, "2026-12-08T20:00:00", 4, "https://www.instagram.com/")
    span(conn, "2026-12-08T21:00:00", 3, "https://m.youtube.com/shorts/abc")  # 7 min in all
    span(conn, "2026-12-09T20:00:00", 50, "https://www.youtube.com/watch?v=lecture")
    span(conn, "2026-12-10T20:00:00", 4, "https://www.instagram.com/p/1")  # under the limit
    span(conn, "2026-12-11T03:30:00", 9, "https://www.tiktok.com/")  # still the 10th

    item = habits.progress(conn, habit, TODAY, PRAGUE)

    assert [(s.day.day, s.status, s.by, s.minutes) for s in item.states[1:5]] == [
        (8, "broken", "laptop", 7.0),
        (9, "missed", None, 0.0),
        (10, "broken", "laptop", 13.0),
        (11, "missed", None, 0.0),
    ]


def test_an_answer_wins_over_the_laptop(conn, challenge):
    habit = add_habit(conn, challenge, name="No scrolling", kind="avoid", watches=WATCHED)
    span(conn, "2026-12-08T20:00:00", 30, "https://www.instagram.com/")
    answer(conn, habit, "2026-12-08", True)
    assert habits.progress(conn, habit, TODAY, PRAGUE).state(date(2026, 12, 8)).by == "you"


@pytest.mark.parametrize(
    ("pattern", "url", "watched"),
    [
        ("youtube.com/shorts", "https://www.youtube.com/shorts/abc", True),
        ("youtube.com/shorts", "https://m.youtube.com/shorts", True),
        ("youtube.com/shorts", "https://www.youtube.com/watch?v=1", False),
        ("youtube.com/shorts", "https://www.youtube.com/shortsfan", False),
        ("instagram.com", "https://www.instagram.com/reels/x", True),
        ("instagram.com", "https://notinstagram.com/", False),
        ("instagram.com", "file:///home/dev/instagram.com", False),
        ("instagram.com", None, False),
    ],
)
def test_a_watch_covers_its_site_and_path_only(pattern, url, watched):
    assert habits.watches_page(pattern, url) is watched


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("https://www.YouTube.com/shorts/", "youtube.com/shorts"),
        ("instagram.com", "instagram.com"),
    ],
)
def test_a_watched_page_is_stored_in_one_form(typed, stored):
    assert habits.clean_watch(typed) == stored


@pytest.mark.parametrize("typed", ["", "instagram", "you tube.com", "/shorts"])
def test_something_that_is_not_a_site_cannot_be_watched(typed):
    with pytest.raises(habits.HabitError, match="is not a site"):
        habits.clean_watch(typed)


def test_a_challenge_that_has_not_started_or_has_ended_has_no_day_number(conn):
    habits.start_challenge(conn, "Short", date(2026, 12, 13), length=3)
    habit = habits.get(conn, habits.add(conn, "Read", challenge="Short"))

    before = habits.progress(conn, habit, TODAY, PRAGUE)
    assert (before.states, before.day_number, before.total_days) == ((), None, 3)

    after = habits.progress(conn, habit, date(2026, 12, 20), PRAGUE)
    assert ([s.day.day for s in after.states], after.day_number) == ([13, 14, 15], None)


def test_starting_a_challenge_again_moves_its_first_day(conn, challenge):
    habit = add_habit(conn, challenge)
    habits.start_challenge(conn, challenge, date(2026, 12, 10))
    moved = habits.get(conn, habit.id)
    assert (moved.first_day, moved.last_day) == (date(2026, 12, 10), date(2027, 3, 9))


def test_a_habit_outside_a_challenge_runs_from_its_start_day(conn):
    habit = habits.get(conn, habits.add(conn, "Stretch", start=date(2026, 12, 11)))
    item = habits.progress(conn, habit, TODAY, PRAGUE)
    assert (habit.last_day, item.day_number, item.total_days) == (None, 2, None)


def test_answers_only_for_days_that_have_come_and_belong_to_the_habit(conn, challenge):
    habit = add_habit(conn, challenge)
    with pytest.raises(habits.HabitError, match="has not come yet"):
        answer(conn, habit, "2026-12-13", True)
    with pytest.raises(habits.HabitError, match="outside the days"):
        answer(conn, habit, "2026-12-06", True)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"challenge": "90-day challenge", "watches": ("x.com",)}, "only an 'avoid' habit"),
        ({"challenge": "90-day challenge", "start": TODAY}, "not both"),
        ({}, "not both"),
        ({"challenge": "Other"}, "no challenge named"),
        ({"challenge": "90-day challenge", "kind": "maybe"}, "kind must be one of"),
        ({"challenge": "90-day challenge", "limit_minutes": -1}, "cannot be negative"),
    ],
)
def test_a_habit_that_cannot_be_stored_says_why(conn, challenge, kwargs, message):
    with pytest.raises(habits.HabitError, match=message):
        habits.add(conn, "Read", **kwargs)
    assert habits.habits(conn) == []


@pytest.mark.parametrize("second", ["Read", " read ", "READ"])
def test_two_habits_cannot_share_a_name_in_any_case(conn, challenge, second):
    add_habit(conn, challenge, name="Read")
    with pytest.raises(habits.HabitError, match="exists already"):
        habits.add(conn, second, challenge=challenge)


def test_a_challenge_name_in_another_case_is_the_same_challenge(conn, challenge):
    assert habits.start_challenge(conn, "90-DAY CHALLENGE", date(2026, 12, 8)) == 1
    assert conn.execute("SELECT count(*) FROM challenges").fetchone()[0] == 1


def test_a_habit_is_found_by_id_name_or_the_start_of_its_name(conn, challenge):
    read = add_habit(conn, challenge, name="Read")
    talk = add_habit(conn, challenge, name="Talk to someone")
    add_habit(conn, challenge, name="Train")
    assert habits.find(conn, str(talk.id)) == talk
    assert habits.find(conn, "READ") == read
    assert habits.find(conn, "talk") == talk
    with pytest.raises(habits.HabitError, match="fits Talk to someone, Train"):
        habits.find(conn, "t")
    with pytest.raises(habits.HabitError, match="name the habit"):
        habits.find(conn, None)
    with pytest.raises(habits.HabitError, match="no habit"):
        habits.get(conn, 99)


def test_without_a_name_the_only_habit_is_meant(conn, challenge):
    habit = add_habit(conn, challenge)
    assert habits.find(conn, None) == habit


@pytest.mark.parametrize(
    ("text", "day"),
    [("fri", date(2026, 12, 11)), ("sat", date(2026, 12, 5)), ("mon", date(2026, 12, 7))],
)
def test_a_weekday_in_the_past_means_the_last_one(text, day):
    assert days.parse_day(text, TODAY, past=True) == day


def test_a_day_starts_at_four_in_the_morning_local_time():
    assert days.day_start(date(2026, 12, 12), PRAGUE) == datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
    assert days.day_start(date(2026, 7, 1), PRAGUE) == datetime(2026, 7, 1, 2, 0, tzinfo=UTC)


def test_names_are_looked_up_the_way_they_are_stored(conn):
    habits.start_challenge(conn, " 90-day   challenge", TODAY)
    habit_id = habits.add(conn, "No  scrolling ", challenge="90-DAY challenge  ")
    habit = habits.find(conn, "no   scrolling")
    assert (habit.id, habit.name, habit.challenge) == (habit_id, "No scrolling", "90-day challenge")
