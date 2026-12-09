import urllib.error
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest

from overview.collectors import NotSetUp, ai_usage, openrouter, upsert_raw, web
from overview.config import Config

PRAGUE = ZoneInfo("Europe/Prague")
KEY = "sk-or-v1-not-a-real-key"


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path)


def answer(grain, rows):
    # The bucket keys and formats the real API sends.
    bucket = "created_at__hour" if grain == "hour" else "date__day"
    return {
        "data": {
            "data": [{bucket: at, **r} for at, r in rows],
            "metadata": {"row_count": len(rows), "truncated": False},
        }
    }


def figures(prompt, completion, cached=0, written=0, cost=0.0, model="nvidia/x:free"):
    # Counts as strings, as the API may send them.
    return {
        "model": model,
        "tokens_prompt": str(prompt),
        "tokens_completion": str(completion),
        "cached_tokens": str(cached),
        "cache_write_tokens": str(written),
        "total_usage": cost,
    }


class FakePost:
    def __init__(self, hourly=(), daily=()):
        self.bodies = []
        self.headers = []
        self.answers = {"hour": answer("hour", hourly), "day": answer("day", daily)}

    def __call__(self, url, body, headers, label):
        assert url == openrouter.URL
        self.bodies.append(body)
        self.headers.append(dict(headers))
        return self.answers[body["granularity"]]


def run(conn, cfg, now, post, key=KEY):
    return openrouter.collect(conn, cfg, now, post=post, lookup=lambda name: key, tz=PRAGUE)


def other_apps(conn):
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT day, model, input_tokens, output_tokens, cache_read_tokens, cost_usd"
            " FROM ai_usage_daily WHERE agent = 'openrouter' ORDER BY day"
        )
    ]


def opencode_row(conn, now, day, model, inp, out, cost=0.0):
    record = {
        "agent": "opencode",
        "account": "default",
        "project_key": "/home/u/a",
        "cwd": "/home/u/a",
        "day": day,
        "model": model,
        "input_tokens": inp,
        "output_tokens": out,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cost_usd": cost,
        "priced": True,
        "session": "ses_x",
    }
    key = f"opencode|default|session:ses_x|{day}|{model}"
    upsert_raw(conn, ai_usage.SOURCE, key, record, now)


def test_without_a_key_nothing_runs(conn, cfg, now):
    with pytest.raises(NotSetUp):
        run(conn, cfg, now, FakePost(), key=None)
    assert conn.execute("SELECT count(*) FROM collector_runs").fetchone()[0] == 0


def test_the_first_run_reads_hours_and_a_year_of_days_then_hours_only(conn, cfg, now):
    post = FakePost()
    run(conn, cfg, now, post)
    assert [b["granularity"] for b in post.bodies] == ["hour", "day"]
    hour, day = post.bodies
    assert hour["dimensions"] == ["model"]
    assert hour["time_range"] == {"start": "2026-12-02T00:00:00Z", "end": "2026-12-04T16:00:00Z"}
    assert day["time_range"] == {"start": "2025-12-04T00:00:00Z", "end": "2026-12-04T00:00:00Z"}
    # The API refuses a year of daily totals with a token-kind metric such as cache writes.
    assert "cache_write_tokens" in hour["metrics"]
    assert "cache_write_tokens" not in day["metrics"]
    assert post.headers[0]["Authorization"] == f"Bearer {KEY}"
    run(conn, cfg, now + timedelta(minutes=15), post)
    assert [b["granularity"] for b in post.bodies] == ["hour", "day", "hour"]
    run(conn, cfg, now + timedelta(days=1, minutes=1), post)
    assert [b["granularity"] for b in post.bodies][-2:] == ["hour", "day"]


def test_records_take_cached_tokens_out_of_the_prompt():
    got = list(
        openrouter.records(
            answer(
                "hour",
                [("2026-12-04 13:00:00", figures(1000, 40, cached=300, written=100, cost="0.5"))],
            ),
            "hour",
        )
    )
    assert got == [
        {
            "grain": "hour",
            "start": "2026-12-04T13:00:00+00:00",
            "model": "nvidia/x:free",
            "input_tokens": 600,
            "output_tokens": 40,
            "cache_read_tokens": 300,
            "cache_write_tokens": 100,
            "cost_usd": 0.5,
        }
    ]


def test_an_answer_without_rows_fails_the_run(conn, cfg, now):
    with pytest.raises(openrouter.OpenRouterError):
        run(conn, cfg, now, lambda *a: {"error": "nope"})
    assert conn.execute("SELECT ok FROM collector_runs").fetchone()[0] == 0


def test_only_what_opencode_did_not_record_is_added_per_local_day(conn, cfg, now):
    opencode_row(conn, now, "2026-12-04", "nvidia/x:free", 600, 30)
    opencode_row(conn, now, "2026-12-04", "big-pickle", 9999, 999)  # Zen: not OpenRouter
    post = FakePost(
        hourly=[
            ("2026-12-04 09:00:00", figures(1000, 50)),
            # 23:00 UTC is midnight in Prague: the next local day.
            ("2026-12-04 23:00:00", figures(200, 10)),
        ]
    )
    run(conn, cfg, now, post)
    assert other_apps(conn) == [
        ("2026-12-04", "other apps", 400, 20, 0, 0.0),
        ("2026-12-05", "other apps", 200, 10, 0, 0.0),
    ]


def test_a_utc_day_read_in_full_by_the_hour_ignores_its_daily_total(conn, cfg, now):
    post = FakePost(
        hourly=[("2026-12-03 10:00:00", figures(100, 1))],
        daily=[("2026-12-03", figures(5000, 50)), ("2026-11-20", figures(700, 7, cost=0.25))],
    )
    run(conn, cfg, now, post)
    assert other_apps(conn) == [
        ("2026-11-20", "other apps", 700, 7, 0, 0.25),
        ("2026-12-03", "other apps", 100, 1, 0, 0.0),
    ]


def test_a_day_the_hourly_reads_left_half_done_takes_its_daily_total(conn, cfg, now):
    # The last run before three days off reads 4 Dec until 10:00; requests from elsewhere
    # go on all day. The run after the break reads hours from 5 Dec on, and 4 Dec in full
    # only among the daily totals.
    run(
        conn,
        cfg,
        now - timedelta(hours=5),
        FakePost(hourly=[("2026-12-04 08:00:00", figures(100, 1))]),
    )
    back = now + timedelta(days=2, hours=17)
    post = FakePost(
        hourly=[("2026-12-07 07:00:00", figures(200, 2))],
        daily=[("2026-12-04", figures(5000, 50))],
    )
    run(conn, cfg, back, post)
    assert other_apps(conn) == [
        ("2026-12-04", "other apps", 5000, 50, 0, 0.0),
        ("2026-12-07", "other apps", 200, 2, 0, 0.0),
    ]


def test_a_day_opencode_already_covers_adds_nothing(conn, cfg, now):
    opencode_row(conn, now, "2026-12-04", "nvidia/x:free", 5000, 500)
    run(conn, cfg, now, FakePost(hourly=[("2026-12-04 09:00:00", figures(1000, 50))]))
    assert other_apps(conn) == []


def test_ai_usage_keeps_the_openrouter_rows_when_it_rebuilds(conn, cfg, now):
    run(conn, cfg, now, FakePost(hourly=[("2026-12-04 09:00:00", figures(1000, 50))]))
    ai_usage.derive(conn, PRAGUE)
    assert other_apps(conn) == [("2026-12-04", "other apps", 1000, 50, 0, 0.0)]


def test_post_json_errors_name_neither_the_key_nor_the_address(monkeypatch):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(web.urllib.request, "urlopen", refuse)
    with pytest.raises(web.FetchError) as caught:
        web.post_json(openrouter.URL, {"a": 1}, {"Authorization": f"Bearer {KEY}"}, "openrouter")
    assert str(caught.value) == "openrouter: HTTP 403"
    assert KEY not in repr(caught.value) and "openrouter.ai" not in str(caught.value)
