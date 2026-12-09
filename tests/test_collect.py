from datetime import timedelta

import pytest

from overview import cli, secrets
from overview.collectors import NotSetUp, RunStats, due, news, recorded_run
from overview.config import Config


def run_at(conn, source, when, ok=True):
    try:
        with recorded_run(conn, source, when):
            if not ok:
                raise RuntimeError("down")
    except RuntimeError:
        pass


def test_due_follows_the_last_good_run_with_some_slack(conn, now):
    every = timedelta(hours=2)
    assert due(conn, "news", now, every)
    run_at(conn, "news", now - timedelta(minutes=30))
    assert not due(conn, "news", now, every)
    # The timer is a few minutes late or early; 1 h 56 min counts as two hours.
    assert due(conn, "news", now + timedelta(minutes=86), every)
    assert due(conn, "news", now, timedelta(0))


def test_a_failed_run_waits_for_its_retry_time(conn, now):
    every, retry = timedelta(hours=4), timedelta(hours=1)
    run_at(conn, "i4", now - timedelta(hours=5))
    run_at(conn, "i4", now - timedelta(minutes=20), ok=False)
    assert not due(conn, "i4", now, every, retry)
    assert due(conn, "i4", now + timedelta(minutes=40), every, retry)
    # Without a retry time a failure is tried again at the next tick.
    assert due(conn, "i4", now, every)


@pytest.fixture
def collect_setup(conn, monkeypatch, tmp_path, now):
    """cmd_collect against the test database, with only news as a real source."""
    monkeypatch.setattr(cli, "load_config", lambda: Config(data_dir=tmp_path))
    monkeypatch.setattr(cli.db, "open", lambda path: conn)
    monkeypatch.setattr(cli, "datetime", type("Clock", (), {"now": staticmethod(lambda tz: now)}))
    # Every source but news is a stand-in, also one added later: no test reaches the
    # keyring, the web, a browser or a vault.
    for module, *_ in cli.COLLECTORS:
        monkeypatch.setattr(module, "collect", lambda *a, **k: RunStats())
    calls = []

    def fake_news(conn_, cfg, when):
        calls.append(when)
        with recorded_run(conn_, news.SOURCE, when) as stats:
            return stats

    monkeypatch.setattr(cli.news, "collect", fake_news)
    return calls


def test_collect_skips_a_source_that_is_not_due_unless_asked(collect_setup, conn, now, capsys):
    run_at(conn, "news", now - timedelta(minutes=30))
    assert cli.main(["collect"]) == 0
    assert collect_setup == []
    assert cli.main(["collect", "--all"]) == 0
    assert collect_setup == [now]


def test_the_collect_tests_run_no_real_source(collect_setup, capsys):
    assert cli.main(["collect", "--all"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [f"{m.SOURCE}: 0 record(s) read, 0 changed" for m, *_ in cli.COLLECTORS]


def test_a_source_that_is_not_set_up_is_reported_but_not_a_failure(
    collect_setup, monkeypatch, capsys
):
    def not_set_up(*args):
        raise NotSetUp("no feeds in the config")

    monkeypatch.setattr(cli.news, "collect", not_set_up)
    assert cli.main(["collect"]) == 0
    assert "news: not set up: no feeds in the config" in capsys.readouterr().out


def test_a_failing_source_does_not_stop_the_others_and_is_recorded(
    collect_setup, conn, monkeypatch, capsys
):
    def locked(*args):
        raise secrets.SecretError("the keyring did not answer: is it unlocked?")

    def broken(*args):
        raise KeyError("DTSTART")

    ran = []
    monkeypatch.setattr(cli.ical, "collect", locked)
    monkeypatch.setattr(cli.mail, "collect", broken)
    monkeypatch.setattr(cli.vault, "collect", lambda *a: ran.append("vault") or RunStats())
    monkeypatch.setattr(cli.i4, "collect", lambda *a: ran.append("i4") or RunStats())
    assert cli.main(["collect"]) == 1
    assert ran == ["vault", "i4"]
    err = capsys.readouterr().err
    # A failure the collector knows is one line; anything else keeps its traceback.
    assert "calendar: failed: the keyring did not answer: is it unlocked?" in err
    assert "Traceback" in err and "KeyError: 'DTSTART'" in err
    failed = dict(conn.execute("SELECT source, error FROM collector_runs WHERE ok = 0"))
    assert failed == {
        "calendar": "SecretError: the keyring did not answer: is it unlocked?",
        "mail": "KeyError: 'DTSTART'",
    }
