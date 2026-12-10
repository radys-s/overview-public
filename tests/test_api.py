from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from overview import db, projects, reports
from overview.api import create_app
from overview.collectors import recorded_run
from overview.config import Config

TODAY = date(2026, 12, 4)
NOW = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path)


@pytest.fixture
def store(cfg, now):
    """A database on disk with one project, three usage rows and one collector run."""
    conn = db.connect(cfg.db_path)
    db.migrate(conn)
    alpha = projects.add_project(conn, slug="alpha", name="Alpha", area="personal")
    rows = [
        (
            "2026-12-04",
            "claude",
            "A",
            "k",
            "/code/alpha",
            alpha,
            "fable",
            100,
            2000,
            50000,
            300,
            2.5,
        ),
        ("2026-12-03", "codex", "default", "", None, None, "sol", 400, 600, 9000, 0, 0.75),
        ("2026-11-20", "claude", "A", "k", "/code/alpha", alpha, "fable", 1, 1, 1, 1, 9.0),
    ]
    conn.executemany(
        "INSERT INTO ai_usage_daily VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)", rows
    )
    with recorded_run(conn, "ai_usage", now) as stats:
        stats.rows_read = 3
    yield conn
    conn.close()


@pytest.fixture
def client(cfg, store):
    app = create_app(cfg, today=lambda: TODAY, now=lambda: NOW)
    return TestClient(app, base_url="http://localhost")


def test_usage_returns_the_numbers_of_the_report_queries(client, store):
    body = client.get("/api/ai/usage", params={"days": 2}).json()

    assert body["since"] == "2026-12-03"
    for name, query in (
        ("by_project", reports.usage_by_project),
        ("by_model", reports.usage_by_model),
        ("by_day", reports.usage_by_day),
    ):
        assert body[name] == [dict(row) for row in query(store, "2026-12-03")]
    assert [(r["label"], r["cost_usd"]) for r in body["by_day"]] == [
        ("2026-12-03", 0.75),
        ("2026-12-04", 2.5),
    ]


def test_usage_carries_the_project_identity(client):
    body = client.get("/api/ai/usage", params={"days": 2}).json()
    top = body["by_project"][0]
    assert (top["label"], top["slug"], top["area"], top["fresh_tokens"]) == (
        "Alpha",
        "alpha",
        "personal",
        2400,
    )


def test_a_longer_window_includes_older_days(client):
    body = client.get("/api/ai/usage", params={"days": 30}).json()
    assert sum(r["cost_usd"] for r in body["by_day"]) == 12.25


@pytest.mark.parametrize("days", [0, 367, "week"])
def test_a_window_outside_the_allowed_range_is_refused(client, days):
    assert client.get("/api/ai/usage", params={"days": days}).status_code == 422


def test_health_shows_the_last_run_of_each_source(client):
    sources = client.get("/api/health").json()["sources"]
    assert [(s["source"], s["ok"], s["rows_read"]) for s in sources] == [("ai_usage", 1, 3)]
    assert sources[0]["started_at"] == "2026-12-04T15:00:00Z"


def test_quota_shows_the_running_and_the_finished_window(client, store):
    store.executemany(
        "INSERT INTO quota_periods VALUES ('claude', 'A', 'weekly', ?, 10080, ?, ?, ?)",
        [
            ("2026-12-02T00:00:00Z", 39.0, "2026-11-25T09:00:00Z", "2026-12-01T22:00:00Z"),
            ("2026-12-09T00:00:00Z", 42.0, "2026-12-02T08:00:00Z", "2026-12-04T14:45:00Z"),
        ],
    )
    (window,) = client.get("/api/quota").json()["windows"]
    assert (window["account"], window["used_percent"], window["resets_at"]) == (
        "A",
        42.0,
        "2026-12-09T00:00:00Z",
    )
    assert window["finished"]["lost_percent"] == 61.0


def test_projects_are_listed(client):
    listed = client.get("/api/projects").json()["projects"]
    assert [(p["slug"], p["area"], p["status"]) for p in listed] == [
        ("alpha", "personal", "active")
    ]


def test_a_request_under_another_host_name_is_refused(cfg, store):
    outside = TestClient(create_app(cfg), base_url="http://evil.example")
    assert outside.get("/api/ai/usage").status_code == 400


def test_the_app_creates_its_database_when_there_is_none(cfg):
    client = TestClient(create_app(cfg), base_url="http://127.0.0.1")
    assert client.get("/api/ai/usage").json()["by_day"] == []


def test_tasks_can_be_added_moved_done_and_dropped(client):
    added = client.post("/api/tasks", json={"text": "Fix login #alpha @today"})
    assert added.status_code == 201
    task_id = added.json()["id"]
    assert client.post("/api/tasks", json={"text": "Plants", "repeat": "daily"}).status_code == 201

    listed = client.get("/api/tasks").json()
    assert listed["today"] == "2026-12-04"
    assert [(t["title"], t["project"], t["when"]) for t in listed["open"]] == [
        ("Fix login", "alpha", "today"),
        ("Plants", None, "today"),
    ]

    moved = client.patch(f"/api/tasks/{task_id}", json={"due": "2026-12-07"})
    assert moved.json() == {"id": task_id, "due_day": "2026-12-07"}
    assert client.post(f"/api/tasks/{task_id}/done").json() == {"next_id": None}
    assert [t["title"] for t in client.get("/api/tasks").json()["done_today"]] == ["Fix login"]
    assert client.delete(f"/api/tasks/{task_id}").status_code == 204
    assert client.delete(f"/api/tasks/{task_id}").status_code == 404


def test_a_task_status_is_set_through_the_api(client):
    task_id = client.post("/api/tasks", json={"text": "Essay @today"}).json()["id"]

    put = client.put(f"/api/tasks/{task_id}/status", json={"status": "working"})
    assert put.json() == {"id": task_id, "status": "working", "next_id": None}
    assert [t["status"] for t in client.get("/api/tasks").json()["open"]] == ["working"]

    assert client.put(f"/api/tasks/{task_id}/status", json={"status": "done"}).status_code == 200
    assert [t["status"] for t in client.get("/api/tasks").json()["done_today"]] == ["done"]
    bad = client.put(f"/api/tasks/{task_id}/status", json={"status": "later"})
    assert bad.status_code == 400
    assert client.put("/api/tasks/999/status", json={"status": "todo"}).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"text": "  "},
        {"text": "x #missing"},
        {"text": "x @soon"},
        {"text": "x", "repeat": "hourly"},
    ],
)
def test_a_task_that_cannot_be_stored_is_refused_with_the_reason(client, body):
    answer = client.post("/api/tasks", json=body)
    assert answer.status_code == 400
    assert answer.json()["detail"]


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 201),  # curl and other tools
        ({"Origin": "http://localhost"}, 201),  # the API's own page
        ({"Sec-Fetch-Site": "same-origin"}, 201),
        ({"Origin": "https://evil.example"}, 403),
        ({"Origin": "http://localhost:3000"}, 403),  # another local server
        ({"Origin": "null"}, 403),  # a sandboxed or file page
        ({"Sec-Fetch-Site": "cross-site"}, 403),
        ({"Sec-Fetch-Site": "same-site"}, 403),
    ],
)
def test_changes_are_accepted_only_from_the_apis_own_pages_or_without_a_browser(
    client, headers, status
):
    answer = client.post("/api/tasks", json={"text": "x"}, headers=headers)
    assert answer.status_code == status
    stored = len(client.get("/api/tasks").json()["open"])
    assert stored == (1 if status == 201 else 0)


def test_a_cross_site_form_cannot_mark_a_task_done(client):
    task_id = client.post("/api/tasks", json={"text": "x"}).json()["id"]
    form = client.post(
        f"/api/tasks/{task_id}/done",
        data={"a": "b"},
        headers={"Origin": "https://evil.example"},
    )
    assert form.status_code == 403
    assert client.get("/api/tasks").json()["done_today"] == []


def test_reading_is_not_limited_by_origin(client):
    assert client.get("/api/tasks", headers={"Origin": "https://evil.example"}).status_code == 200


def test_habits_are_listed_and_answered(client, store):
    from overview import habits

    habits.start_challenge(store, "90-day challenge", date(2026, 12, 3))
    habit_id = habits.add(store, "No scrolling", kind="avoid", challenge="90-day challenge")

    answered = client.put(f"/api/habits/{habit_id}/days/2026-12-03", json={"kept": True})
    assert answered.status_code == 200
    assert (answered.json()["streak"], answered.json()["days"][0]["status"]) == (1, "kept")

    (habit,) = client.get("/api/habits").json()["habits"]
    assert (habit["name"], habit["day_number"], habit["total_days"]) == ("No scrolling", 2, 90)
    assert [d["status"] for d in habit["days"]] == ["kept", "open"]

    cleared = client.put(f"/api/habits/{habit_id}/days/2026-12-03", json={"kept": None})
    assert cleared.json()["days"][0]["status"] == "missed"
    assert (
        client.put(f"/api/habits/{habit_id}/days/2026-12-05", json={"kept": True}).status_code
        == 400
    )
    assert client.put("/api/habits/99/days/2026-12-04", json={"kept": True}).status_code == 404
    refused = client.put(
        f"/api/habits/{habit_id}/days/2026-12-04",
        json={"kept": True},
        headers={"Origin": "https://evil.example"},
    )
    assert refused.status_code == 403


def test_today_brings_the_brief_habits_tasks_and_numbers_in_one_answer(client, store):
    from overview import habits, tasks

    habits.start_challenge(store, "90-day challenge", date(2026, 12, 3))
    habits.add(store, "Talk to someone", challenge="90-day challenge")
    tasks.add(store, "Send invoice", NOW, due=TODAY)

    body = client.get("/api/today").json()

    assert body["today"] == "2026-12-04"
    assert body["title"] == "Friday 4 December · 90-day challenge: day 2 of 90"
    assert body["brief"][0] == "Yesterday: AI 0.75 USD at API prices, 0 commits."
    assert [h["name"] for h in body["habits"]] == ["Talk to someone"]
    assert [t["title"] for t in body["tasks"]] == ["Send invoice"]
    assert body["done_today"] == []
    assert body["numbers"] == {
        "active_seconds": 0,
        "project_seconds": 0,
        "top_project": None,
        "top_project_seconds": 0.0,
        "ai_cost_usd": 2.5,
        "commits": 0,
    }


def test_the_bar_answers_with_a_count_for_an_empty_day(client):
    assert client.get("/api/bar").json() == {"count": 0, "pressing": False, "lines": []}
