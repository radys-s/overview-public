from datetime import UTC, date, timedelta

from overview import habits, plan, projects, tasks
from overview.config import Goal


def test_tasks_goals_and_challenges_in_one_list_with_their_board_column(conn, now):
    projects.add_project(conn, slug="job", name="Job", area="work")
    today = now.date()
    tasks.add(conn, "Overdue", now, due=today - timedelta(days=1))
    tasks.add(conn, "In three days", now, due=today + timedelta(days=3), project="job")
    tasks.add(conn, "In twenty days", now, due=today + timedelta(days=20))
    tasks.add(conn, "Some day", now)
    habits.start_challenge(conn, "Ninety days", today - timedelta(days=23))
    habits.add(conn, "No scrolling", challenge="Ninety days")
    habits.add(conn, "Read daily", start=today)  # no end: not a challenge
    goals = [
        Goal("Finals", day=date(2027, 5, 8)),
        Goal("Gone", day=date(2026, 12, 1)),
        Goal("Job", hours=12, project="job"),
    ]

    rows = plan.items(conn, goals, now, UTC)

    assert [(r["kind"], r["name"], r["group"]) for r in rows] == [
        ("task", "Overdue", "today"),
        ("task", "In three days", "week"),
        ("task", "In twenty days", "later"),
        ("task", "Some day", "later"),
        ("goal", "Finals", "running"),
        ("goal", "Job", "running"),
        ("challenge", "No scrolling", "running"),
    ]
    by_name = {r["name"]: r for r in rows}
    assert by_name["In three days"]["area"] == "work"
    assert by_name["Overdue"]["when"] == "overdue" and by_name["Overdue"]["id"]
    assert by_name["Finals"]["progress"] == "155 days" and by_name["Finals"]["share"] is None
    assert by_name["Job"]["progress"] == "0 / 12 h" and by_name["Job"]["share"] == 0
    assert by_name["Job"]["area"] == "work" and by_name["Job"]["due"] == date(2026, 12, 6)
    assert by_name["No scrolling"]["progress"] == "24 / 90"
    assert round(by_name["No scrolling"]["share"], 3) == round(24 / 90, 3)


def test_an_empty_plan_is_an_empty_list(conn, now):
    assert plan.items(conn, [], now, UTC) == []
