import json
import threading
import urllib.error
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from overview import reports
from overview.collectors import iso, plan_quota
from overview.config import ClaudeAccount, Config

SECRET_A = "token-of-account-a"
SECRET_B = "token-of-account-b"
SECRET_CODEX = "token-of-codex"

CLAUDE_ANSWER = {
    "five_hour": {"utilization": 81.0, "resets_at": "2026-12-04T18:09:59.529711+00:00"},
    "seven_day": {"utilization": 42.0, "resets_at": "2026-12-08T23:59:59.529733+00:00"},
    "seven_day_opus": None,
    "limits": [
        {"kind": "session", "percent": 81, "resets_at": "2026-12-04T18:09:59.529711+00:00"},
        {
            "kind": "weekly_scoped",
            "scope": {"model": {"display_name": "Fable"}},
            "percent": 67,
            "resets_at": "2026-12-08T23:59:59.529920+00:00",
        },
    ],
}
CODEX_ANSWER = {
    "email": "someone@example.com",
    "rate_limit": {
        "primary_window": {
            "used_percent": 100,
            "limit_window_seconds": 18000,
            "reset_at": 1796408304,
        },
        "secondary_window": {
            "used_percent": 67,
            "limit_window_seconds": 604800,
            "reset_at": 1796888958,
        },
    },
}


def login(folder: Path, token: str, now, valid_for=timedelta(hours=6)) -> Path:
    folder.mkdir(parents=True)
    expires = (now + valid_for).timestamp() * 1000
    stored = {"claudeAiOauth": {"accessToken": token, "expiresAt": expires}}
    (folder / ".credentials.json").write_text(json.dumps(stored))
    return folder


@pytest.fixture
def cfg(tmp_path, now):
    codex = tmp_path / "codex"
    codex.mkdir()
    tokens = {"access_token": SECRET_CODEX, "account_id": "acc-1"}
    (codex / "auth.json").write_text(json.dumps({"tokens": tokens}))
    return Config(
        data_dir=tmp_path,
        claude_accounts=(
            ClaudeAccount("A", login(tmp_path / "a", SECRET_A, now)),
            ClaudeAccount("B", login(tmp_path / "b", SECRET_B, now)),
        ),
        codex_home=codex,
    )


class FakeFetch:
    def __init__(self, answers=None, errors=None):
        self.calls = []
        self.answers = answers or {}
        self.errors = errors or {}

    def __call__(self, url, headers):
        token = headers["Authorization"].removeprefix("Bearer ")
        self.calls.append((url, token))
        if token in self.errors:
            raise self.errors[token]
        if token in self.answers:
            return self.answers[token]
        return CODEX_ANSWER if url == plan_quota.CODEX_URL else CLAUDE_ANSWER


def periods(conn):
    return [
        (r["provider"], r["account"], r["window_name"], r["resets_at"], r["used_percent"])
        for r in conn.execute(
            "SELECT * FROM quota_periods ORDER BY provider, account, window_minutes, window_name"
        )
    ]


def stored_text(conn) -> str:
    """Everything the collector wrote, to search for things that must not be there."""
    parts = [r[0] for r in conn.execute("SELECT payload || ext_key FROM raw_events")]
    parts += [r[0] or "" for r in conn.execute("SELECT error FROM collector_runs")]
    return "\n".join(parts)


def test_every_account_gets_one_period_per_window(conn, cfg, now):
    stats = plan_quota.collect(conn, cfg, now, FakeFetch())

    assert (stats.rows_read, stats.rows_changed, stats.notes) == (8, 8, [])
    assert periods(conn) == [
        ("claude", "A", "session", "2026-12-04T18:10:00Z", 81.0),
        ("claude", "A", "weekly", "2026-12-09T00:00:00Z", 42.0),
        ("claude", "A", "weekly Fable", "2026-12-09T00:00:00Z", 67.0),
        ("claude", "B", "session", "2026-12-04T18:10:00Z", 81.0),
        ("claude", "B", "weekly", "2026-12-09T00:00:00Z", 42.0),
        ("claude", "B", "weekly Fable", "2026-12-09T00:00:00Z", 67.0),
        ("codex", "default", "session", "2026-12-04T18:18:00Z", 100.0),
        ("codex", "default", "weekly", "2026-12-10T07:49:00Z", 67.0),
    ]


def test_each_account_is_asked_with_its_own_login(conn, cfg, now):
    fetch = FakeFetch()
    plan_quota.collect(conn, cfg, now, fetch)
    assert fetch.calls == [
        (plan_quota.CLAUDE_URL, SECRET_A),
        (plan_quota.CLAUDE_URL, SECRET_B),
        (plan_quota.CODEX_URL, SECRET_CODEX),
    ]


def test_a_reset_time_that_wobbles_by_a_second_stays_one_period(conn, cfg, now):
    plan_quota.collect(conn, cfg, now, FakeFetch())
    later = {
        **CLAUDE_ANSWER,
        "five_hour": {"utilization": 90.0, "resets_at": "2026-12-04T18:10:00.288965+00:00"},
    }
    plan_quota.collect(conn, cfg, now + plan_quota.QUIET, FakeFetch({SECRET_A: later}))

    sessions = [p for p in periods(conn) if p[:3] == ("claude", "A", "session")]
    assert sessions == [("claude", "A", "session", "2026-12-04T18:10:00Z", 90.0)]
    row = conn.execute(
        "SELECT first_read_at, last_read_at FROM quota_periods"
        " WHERE account = 'A' AND window_name = 'session'"
    ).fetchone()
    assert tuple(row) == (iso(now), iso(now + plan_quota.QUIET))


def test_a_window_that_has_not_started_makes_no_period(conn, cfg, now):
    idle = {"five_hour": {"utilization": 0.0, "resets_at": None}, "seven_day": None}
    plan_quota.collect(conn, cfg, now, FakeFetch({SECRET_A: idle}))
    assert [p for p in periods(conn) if p[1] == "A"] == []


def test_an_expired_login_is_skipped_without_asking(conn, cfg, now, tmp_path):
    expired = login(tmp_path / "old", "token-expired", now, valid_for=timedelta(minutes=-5))
    cfg = Config(
        data_dir=cfg.data_dir,
        claude_accounts=(*cfg.claude_accounts, ClaudeAccount("W", expired)),
        codex_home=cfg.codex_home,
    )
    fetch = FakeFetch()

    stats = plan_quota.collect(conn, cfg, now, fetch)

    assert "token-expired" not in [token for _, token in fetch.calls]
    assert stats.notes == ["claude W: login expired; open Claude Code on this account once"]
    assert conn.execute("SELECT ok FROM collector_runs").fetchone()[0] == 1


def test_an_account_without_a_stored_login_is_skipped(conn, cfg, now, tmp_path):
    cfg = Config(
        data_dir=cfg.data_dir,
        claude_accounts=(ClaudeAccount("X", tmp_path / "nowhere"),),
        codex_home=tmp_path / "nowhere",
    )
    stats = plan_quota.collect(conn, cfg, now, FakeFetch())
    assert stats.notes == ["claude X: no stored login", "codex default: no stored login"]


def test_a_rejected_login_is_skipped(conn, cfg, now):
    rejected = plan_quota.QuotaError("api.anthropic.com: HTTP 401", status=401)
    stats = plan_quota.collect(conn, cfg, now, FakeFetch(errors={SECRET_B: rejected}))
    assert stats.notes == ["claude B: login rejected; open the CLI on this account once"]
    assert {p[1] for p in periods(conn)} == {"A", "default"}


def test_one_failing_account_keeps_the_others_and_fails_the_run(conn, cfg, now):
    limited = plan_quota.QuotaError("api.anthropic.com: HTTP 429", status=429)
    with pytest.raises(plan_quota.QuotaError, match="claude A: api.anthropic.com: HTTP 429"):
        plan_quota.collect(conn, cfg, now, FakeFetch(errors={SECRET_A: limited}))

    assert {p[1] for p in periods(conn)} == {"B", "default"}
    run = conn.execute("SELECT ok, error FROM collector_runs").fetchone()
    assert run["ok"] == 0
    assert "HTTP 429" in run["error"]


def test_an_answer_that_is_not_an_object_fails_that_account(conn, cfg, now):
    with pytest.raises(plan_quota.QuotaError, match="claude A: api.anthropic.com: unexpected"):
        plan_quota.collect(conn, cfg, now, FakeFetch({SECRET_A: ["nope"]}))


def test_no_login_and_no_account_detail_reaches_the_database(conn, cfg, now):
    limited = plan_quota.QuotaError("api.anthropic.com: HTTP 429", status=429)
    with pytest.raises(plan_quota.QuotaError):
        plan_quota.collect(conn, cfg, now, FakeFetch(errors={SECRET_A: limited}))

    text = stored_text(conn)
    for secret in (SECRET_A, SECRET_B, SECRET_CODEX, "someone@example.com", "acc-1"):
        assert secret not in text


def test_a_failed_request_reports_the_host_and_status_only(monkeypatch):
    def refuse(request, timeout):
        assert request.get_header("Authorization") == f"Bearer {SECRET_A}"
        raise urllib.error.HTTPError(request.full_url, 429, f"slow down {SECRET_A}", {}, None)

    monkeypatch.setattr(plan_quota._OPENER, "open", refuse)
    with pytest.raises(plan_quota.QuotaError) as caught:
        plan_quota.http_json(plan_quota.CLAUDE_URL, {"Authorization": f"Bearer {SECRET_A}"})

    assert str(caught.value) == "api.anthropic.com: HTTP 429"
    assert caught.value.status == 429
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_a_network_fault_reports_its_kind_only(monkeypatch):
    def unreachable(request, timeout):
        raise urllib.error.URLError(f"no route for {SECRET_A}")

    monkeypatch.setattr(plan_quota._OPENER, "open", unreachable)
    with pytest.raises(plan_quota.QuotaError) as caught:
        plan_quota.http_json(plan_quota.CODEX_URL, {"Authorization": f"Bearer {SECRET_A}"})
    assert str(caught.value) == "chatgpt.com: URLError"


def test_derive_rebuilds_the_same_periods_from_raw_events(conn, cfg, now):
    plan_quota.collect(conn, cfg, now, FakeFetch())
    before = periods(conn)
    conn.execute("DELETE FROM quota_periods")
    assert plan_quota.derive(conn) == 8
    assert periods(conn) == before


def test_status_separates_the_running_window_from_the_finished_one(conn, cfg, now):
    last_week = {
        "seven_day": {"utilization": 39.0, "resets_at": "2026-12-02T00:00:00+00:00"},
        "five_hour": None,
    }
    plan_quota.collect(conn, cfg, now - timedelta(days=3), FakeFetch({SECRET_A: last_week}))
    plan_quota.collect(conn, cfg, now, FakeFetch())

    weekly = next(
        s
        for s in reports.quota_status(conn, iso(now))
        if (s["account"], s["window_name"]) == ("A", "weekly")
    )
    assert (weekly["used_percent"], weekly["resets_at"]) == (42.0, "2026-12-09T00:00:00Z")
    assert weekly["finished"] == {
        "resets_at": "2026-12-02T00:00:00Z",
        "used_percent": 39.0,
        "lost_percent": 61.0,
        "last_read_at": iso(now - timedelta(days=3)),
    }


def test_status_shows_nothing_used_after_a_reset_until_the_next_reading(conn, cfg, now):
    plan_quota.collect(conn, cfg, now, FakeFetch())
    after = iso(now + timedelta(hours=4))
    session = next(
        s
        for s in reports.quota_status(conn, after)
        if (s["account"], s["window_name"]) == ("A", "session")
    )
    assert (session["used_percent"], session["resets_at"]) == (0.0, None)
    assert session["finished"]["lost_percent"] == 19.0


@pytest.mark.parametrize(
    "answer",
    [
        {"limits": {"kind": "weekly_scoped"}, "five_hour": [1, 2], "seven_day": "soon"},
        {"limits": [None, "x", {"kind": "weekly_scoped", "scope": "all"}]},
        {"limits": [{"kind": "weekly_scoped", "scope": {"model": ["Fable"]}}]},
        {"five_hour": {"utilization": "81", "resets_at": "2026-12-04T18:10:00+00:00"}},
        {"five_hour": {"utilization": 81, "resets_at": "next tuesday"}},
    ],
)
def test_an_answer_of_an_odd_shape_gives_no_period_and_no_crash(conn, cfg, now, answer):
    stats = plan_quota.collect(conn, cfg, now, FakeFetch({SECRET_A: answer}))
    assert [p for p in periods(conn) if p[1] == "A"] == []
    assert stats.rows_read == 5


@pytest.mark.parametrize(
    "answer",
    [
        {"rate_limit": ["primary_window"]},
        {"rate_limit": {"primary_window": {"used_percent": 5, "reset_at": 1796408304}}},
        {"rate_limit": {"primary_window": "x", "secondary_window": None}},
    ],
)
def test_a_codex_answer_of_an_odd_shape_gives_no_period_and_no_crash(conn, cfg, now, answer):
    plan_quota.collect(conn, cfg, now, FakeFetch({SECRET_CODEX: answer}))
    assert [p for p in periods(conn) if p[0] == "codex"] == []


def test_the_login_does_not_follow_a_redirect_to_another_server():
    received = []

    class Other(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    other = HTTPServer(("127.0.0.1", 0), Other)

    class Redirecting(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{other.server_port}/usage")
            self.end_headers()

        def log_message(self, *args):
            pass

    first = HTTPServer(("127.0.0.1", 0), Redirecting)
    threads = [threading.Thread(target=s.serve_forever) for s in (first, other)]
    for thread in threads:
        thread.start()
    try:
        with pytest.raises(plan_quota.QuotaError, match="127.0.0.1: HTTP 302"):
            plan_quota.http_json(
                f"http://127.0.0.1:{first.server_port}/usage",
                {"Authorization": f"Bearer {SECRET_A}"},
            )
    finally:
        for server in (first, other):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join()
    assert received == []


def test_an_account_read_recently_is_not_asked_again(conn, cfg, now):
    plan_quota.collect(conn, cfg, now, FakeFetch())
    fetch = FakeFetch()
    plan_quota.collect(conn, cfg, now + plan_quota.QUIET - timedelta(minutes=1), fetch)
    assert fetch.calls == []

    plan_quota.collect(conn, cfg, now + plan_quota.QUIET, fetch)
    assert len(fetch.calls) == 3


def test_a_failure_soon_after_a_reading_keeps_it_and_the_run_passes(conn, cfg, now):
    plan_quota.collect(conn, cfg, now, FakeFetch())
    limited = plan_quota.QuotaError("api.anthropic.com: HTTP 429", status=429)
    later = now + timedelta(hours=1)
    stats = plan_quota.collect(conn, cfg, later, FakeFetch(errors={SECRET_A: limited}))

    assert any(n.startswith("claude A: api.anthropic.com: HTTP 429; kept") for n in stats.notes)
    assert "A" in {p[1] for p in periods(conn)}
    assert conn.execute("SELECT ok FROM collector_runs ORDER BY rowid DESC").fetchone()["ok"] == 1


def test_a_failure_on_an_old_reading_fails_the_run(conn, cfg, now):
    plan_quota.collect(conn, cfg, now, FakeFetch())
    limited = plan_quota.QuotaError("api.anthropic.com: HTTP 429", status=429)
    later = now + plan_quota.GRACE
    with pytest.raises(plan_quota.QuotaError, match="claude A"):
        plan_quota.collect(conn, cfg, later, FakeFetch(errors={SECRET_A: limited}))
