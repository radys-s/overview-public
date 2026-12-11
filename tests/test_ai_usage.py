import json
import sqlite3
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pytest

from overview import projects
from overview.collectors import ai_usage
from overview.config import ClaudeAccount, Config

FIXTURES = Path(__file__).parent / "fixtures"
ALPHA = "-home-u-code-alpha"
SCRATCH = "-home-u-scratch-note-1"


@pytest.fixture
def cfg(tmp_path):
    return Config(
        data_dir=tmp_path,
        claude_accounts=(ClaudeAccount("A", Path("/acc/a")), ClaudeAccount("B", Path("/acc/b"))),
        ccusage_cmd=("ccusage",),
        grok_home=tmp_path / "grok",
    )


class FakeRunner:
    """Serves the saved ccusage output and remembers how it was called."""

    def __init__(self, fail_agent=None, overrides=None):
        self.calls = []
        self.fail_agent = fail_agent
        self.overrides = overrides or {}

    def __call__(self, argv, env):
        self.calls.append((list(argv), dict(env)))
        agent = argv[1]
        if agent == self.fail_agent:
            raise ai_usage.CcusageError(f"{agent} is not installed")
        name = agent
        if agent == "claude":
            name = "claude_" + Path(env["CLAUDE_CONFIG_DIR"]).name
        elif argv[2] == "session":
            assert argv[3:] == ["--since", argv[4], "--until", argv[4], "--json"]
            name = f"{agent}_session_{argv[4]}"
        if name in self.overrides:
            return json.dumps(self.overrides[name])
        return (FIXTURES / f"ccusage_{name}.json").read_text()


def fake_cwd(config_dir, project_key):
    return {ALPHA: "/home/u/code/alpha", SCRATCH: "/home/u/scratch/note-1"}.get(project_key)


SESSION_FOLDERS = {
    "2026/12/02/rollout-a": "/home/u/code/alpha",
    "ses_one": "/home/u/code/alpha",
    "ses_two": "/home/u/scratch/note-1",
}


def one_day(day):
    return ["--since", day, "--until", day]


def fake_session_cwd(cfg, agent, row):
    return SESSION_FOLDERS.get(row["sessionId"])


def collect(conn, cfg, now, runner=None):
    return ai_usage.collect(conn, cfg, now, runner or FakeRunner(), fake_cwd, fake_session_cwd)


def usage_rows(conn):
    return [
        tuple(r)
        for r in conn.execute("SELECT * FROM ai_usage_daily ORDER BY agent, account, day, model")
    ]


def test_collect_stores_one_row_per_agent_account_project_day_model(conn, cfg, now):
    stats = collect(conn, cfg, now)

    counts = dict(
        conn.execute("SELECT agent || '/' || account, count(*) FROM ai_usage_daily GROUP BY 1")
    )
    assert counts == {
        "claude/A": 4,
        "claude/B": 1,
        "codex/default": 3,
        "opencode/default": 2,
    }
    assert (stats.rows_read, stats.rows_changed) == (10, 10)
    row = conn.execute(
        "SELECT * FROM ai_usage_daily WHERE account = 'A' AND project_key = ?"
        " AND day = '2026-12-03' AND model = 'claude-fable-5-2'",
        (ALPHA,),
    ).fetchone()
    assert dict(row) == {
        "day": "2026-12-03",
        "agent": "claude",
        "account": "A",
        "project_key": ALPHA,
        "cwd": "/home/u/code/alpha",
        "project_id": None,
        "model": "claude-fable-5-2",
        "input_tokens": 100,
        "output_tokens": 5000,
        "cache_read_tokens": 900000,
        "cache_write_tokens": 20000,
        "cost_usd": 1.25,
        "priced": 1,
    }


def test_each_claude_account_is_read_from_its_own_folder(conn, cfg, now):
    runner = FakeRunner()
    collect(conn, cfg, now, runner)
    assert runner.calls == [
        (
            ["ccusage", "claude", "daily", "--instances", "--json"],
            {"CLAUDE_CONFIG_DIR": str(Path("/acc/a"))},
        ),
        (
            ["ccusage", "claude", "daily", "--instances", "--json"],
            {"CLAUDE_CONFIG_DIR": str(Path("/acc/b"))},
        ),
        (["ccusage", "codex", "daily", "--json"], {}),
        (["ccusage", "codex", "session", *one_day("2026-12-03"), "--json"], {}),
        (["ccusage", "opencode", "daily", "--json"], {}),
        (["ccusage", "opencode", "session", *one_day("2026-12-04"), "--json"], {}),
    ]


def test_collecting_twice_changes_nothing(conn, cfg, now):
    collect(conn, cfg, now)
    before = usage_rows(conn)
    stats = collect(conn, cfg, now)
    assert stats.rows_changed == 0
    assert usage_rows(conn) == before
    assert conn.execute("SELECT count(*) FROM raw_events").fetchone()[0] == 12


def test_a_grown_day_updates_its_row_and_adds_none(conn, cfg, now):
    collect(conn, cfg, now)
    grown = json.loads((FIXTURES / "ccusage_claude_b.json").read_text())
    grown["projects"][ALPHA][0]["modelBreakdowns"][0]["outputTokens"] = 1500

    stats = collect(conn, cfg, now, FakeRunner(overrides={"claude_b": grown}))

    assert stats.rows_changed == 1
    assert conn.execute("SELECT count(*) FROM ai_usage_daily").fetchone()[0] == 10
    out = conn.execute("SELECT output_tokens FROM ai_usage_daily WHERE account = 'B'").fetchone()
    assert out[0] == 1500


def test_codex_session_cost_is_split_by_token_share(conn, cfg, now):
    collect(conn, cfg, now)
    cost = dict(
        conn.execute(
            "SELECT model, cost_usd FROM ai_usage_daily WHERE agent = 'codex' AND cwd IS NOT NULL"
        )
    )
    assert cost["gpt-6.2-sol"] == pytest.approx(0.9 * 1566000 / 2599000)
    assert cost["gpt-6-luna"] == pytest.approx(0.9 * 1033000 / 2599000)
    total = conn.execute("SELECT sum(cost_usd) FROM ai_usage_daily WHERE agent = 'codex'")
    assert total.fetchone()[0] == pytest.approx(1.2)


def test_models_without_a_price_are_marked(conn, cfg, now):
    collect(conn, cfg, now)
    priced = {
        r[0] for r in conn.execute("SELECT priced FROM ai_usage_daily WHERE agent = 'opencode'")
    }
    assert priced == {0}


def test_one_failing_agent_keeps_the_others_and_fails_the_run(conn, cfg, now):
    with pytest.raises(ai_usage.CcusageError, match="codex"):
        collect(conn, cfg, now, FakeRunner(fail_agent="codex"))

    agents = {r[0] for r in conn.execute("SELECT DISTINCT agent FROM ai_usage_daily")}
    assert agents == {"claude", "opencode"}
    run = conn.execute("SELECT ok, rows_read, error FROM collector_runs").fetchone()
    assert (run["ok"], run["rows_read"]) == (0, 7)
    assert "codex is not installed" in run["error"]


def test_output_that_is_not_json_fails_that_agent_only(conn, cfg, now):
    def runner(argv, env):
        return "Downloading ccusage..." if argv[1] == "opencode" else FakeRunner()(argv, env)

    with pytest.raises(ai_usage.CcusageError, match="opencode.*not JSON"):
        collect(conn, cfg, now, runner)
    assert conn.execute("SELECT count(*) FROM ai_usage_daily").fetchone()[0] == 8


def test_derive_assigns_projects_by_working_directory(conn, cfg, now):
    alpha = projects.add_project(conn, slug="alpha", name="Alpha", area="personal")
    projects.add_path_rule(conn, alpha, "/home/u/code/alpha")

    collect(conn, cfg, now)

    by_key = dict(
        conn.execute("SELECT DISTINCT project_key, project_id FROM ai_usage_daily").fetchall()
    )
    assert by_key == {
        ALPHA: alpha,
        SCRATCH: None,
        "/home/u/code/alpha": alpha,
        "/home/u/scratch/note-1": None,
        "": None,
    }


def test_derive_rebuilds_the_same_rows_from_raw_events(conn, cfg, now):
    collect(conn, cfg, now)
    before = usage_rows(conn)
    conn.execute("DELETE FROM ai_usage_daily")
    assert ai_usage.derive(conn) == 10
    assert usage_rows(conn) == before


def test_claude_cwd_reads_the_path_from_a_transcript(tmp_path):
    folder = tmp_path / "projects" / ALPHA
    folder.mkdir(parents=True)
    (folder / "session.jsonl").write_text(
        'not json\n{"type": "summary"}\n{"type": "user", "cwd": "/home/u/code/alpha"}\n'
    )
    assert ai_usage.claude_cwd(tmp_path, ALPHA) == "/home/u/code/alpha"
    assert ai_usage.claude_cwd(tmp_path, "-missing") is None


def test_session_usage_is_tied_to_the_folder_the_session_ran_in(conn, cfg, now):
    alpha = projects.add_project(conn, slug="alpha", name="Alpha", area="personal")
    projects.add_path_rule(conn, alpha, "/home/u/code/alpha")
    collect(conn, cfg, now)
    rows = conn.execute(
        "SELECT agent, project_id, sum(input_tokens) FROM ai_usage_daily"
        " WHERE agent IN ('codex', 'opencode') GROUP BY 1, 2 ORDER BY 1, 2"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("codex", None, 30000),
        ("codex", alpha, 90000),
        ("opencode", None, 400000),
        ("opencode", alpha, 500000),
    ]


def test_sessions_of_one_folder_day_and_model_add_up(conn, cfg, now):
    def everything_in_alpha(cfg, agent, row):
        return "/home/u/code/alpha"

    ai_usage.collect(conn, cfg, now, FakeRunner(), fake_cwd, everything_in_alpha)
    row = conn.execute(
        "SELECT count(*), sum(input_tokens), sum(cost_usd) FROM ai_usage_daily"
        " WHERE agent = 'codex' AND model = 'gpt-6.2-sol'"
    ).fetchone()
    assert (row[0], row[1]) == (1, 90000)
    assert row[2] == pytest.approx(0.9 * 1566000 / 2599000 + 0.3)


def test_a_day_whose_total_did_not_change_is_not_asked_for_again(conn, cfg, now):
    collect(conn, cfg, now)
    runner = FakeRunner()
    collect(conn, cfg, now, runner)
    assert [argv[1:3] for argv, _ in runner.calls if argv[1] != "claude"] == [
        ["codex", "daily"],
        ["opencode", "daily"],
    ]


def test_a_day_that_grew_is_read_again(conn, cfg, now):
    collect(conn, cfg, now)
    daily = json.loads((FIXTURES / "ccusage_codex.json").read_text())
    daily["daily"][0]["totalTokens"] += 1000
    sessions = json.loads((FIXTURES / "ccusage_codex_session_2026-12-03.json").read_text())
    sessions["sessions"][1]["models"]["gpt-6.2-sol"]["inputTokens"] += 1000
    runner = FakeRunner(overrides={"codex": daily, "codex_session_2026-12-03": sessions})

    stats = collect(conn, cfg, now, runner)

    assert stats.rows_changed == 1
    tokens = conn.execute(
        "SELECT input_tokens FROM ai_usage_daily WHERE agent = 'codex' AND cwd IS NULL"
    ).fetchone()[0]
    assert tokens == 31000


def test_a_session_spanning_two_days_counts_on_each_day(conn, cfg, now):
    daily = json.loads((FIXTURES / "ccusage_codex.json").read_text())
    second = {**daily["daily"][0], "date": "2026-12-04", "totalTokens": 533000, "costUSD": 0.3}
    daily["daily"].append(second)
    sessions = json.loads((FIXTURES / "ccusage_codex_session_2026-12-03.json").read_text())
    next_day = {"sessions": [{**sessions["sessions"][0], "costUSD": 0.5}], "totals": {}}
    runner = FakeRunner(overrides={"codex": daily, "codex_session_2026-12-04": next_day})

    collect(conn, cfg, now, runner)

    cost = dict(
        conn.execute(
            "SELECT day, sum(cost_usd) FROM ai_usage_daily"
            " WHERE agent = 'codex' AND cwd = '/home/u/code/alpha' GROUP BY day"
        )
    )
    assert cost == {"2026-12-03": pytest.approx(0.9), "2026-12-04": pytest.approx(0.5)}


def test_a_day_whose_sessions_could_not_be_read_is_asked_for_again(conn, cfg, now):
    def broken(argv, env):
        if argv[1:3] == ["codex", "session"]:
            raise ai_usage.CcusageError("timeout")
        return FakeRunner()(argv, env)

    with pytest.raises(ai_usage.CcusageError, match="codex: timeout"):
        collect(conn, cfg, now, broken)
    runner = FakeRunner()
    collect(conn, cfg, now, runner)
    assert ["ccusage", "codex", "session", *one_day("2026-12-03"), "--json"] in [
        argv for argv, _ in runner.calls
    ]
    assert conn.execute("SELECT count(*) FROM ai_usage_daily").fetchone()[0] == 10


def test_codex_cwd_reads_live_and_archived_session_files(tmp_path):
    live = tmp_path / "sessions" / "2026" / "12" / "03"
    live.mkdir(parents=True)
    meta = {"type": "session_meta", "payload": {"cwd": "/home/u/code/alpha"}}
    (live / "rollout-b.jsonl").write_text(json.dumps(meta) + "\n{}\n")
    (tmp_path / "archived_sessions").mkdir()
    archived = {"type": "session_meta", "payload": {"cwd": "/home/u/code/beta"}}
    (tmp_path / "archived_sessions" / "rollout-old.jsonl").write_text(json.dumps(archived))

    live_row = {"sessionId": "2026/12/03/rollout-b", "sessionFile": "rollout-b"}
    old_row = {"sessionId": "rollout-old", "sessionFile": "rollout-old"}
    assert ai_usage.codex_cwd(tmp_path, live_row) == "/home/u/code/alpha"
    assert ai_usage.codex_cwd(tmp_path, old_row) == "/home/u/code/beta"
    assert ai_usage.codex_cwd(tmp_path, {"sessionId": "gone", "sessionFile": "gone"}) is None


def test_opencode_cwd_reads_the_session_directory(tmp_path):
    path = tmp_path / "opencode.db"
    other = sqlite3.connect(path)
    other.execute("CREATE TABLE session_v2 (id TEXT PRIMARY KEY, directory TEXT)")
    other.execute("INSERT INTO session_v2 VALUES ('ses_one', '/home/u/code/alpha')")
    other.commit()
    other.close()

    assert ai_usage.opencode_cwd(path, "ses_one") == "/home/u/code/alpha"
    assert ai_usage.opencode_cwd(path, "ses_unknown") is None
    assert ai_usage.opencode_cwd(tmp_path / "missing.db", "ses_one") is None


def test_opencode_cwd_survives_a_database_without_the_table(tmp_path):
    path = tmp_path / "opencode.db"
    other = sqlite3.connect(path)
    other.execute("CREATE TABLE something_else (id TEXT)")
    other.commit()
    other.close()
    assert ai_usage.opencode_cwd(path, "ses_one") is None


PRAGUE = ZoneInfo("Europe/Prague")


def grok_session(home, cwd, session, turns):
    folder = home / "sessions" / quote(cwd, safe="") / session
    folder.mkdir(parents=True)
    (folder / "usage.json").write_text(json.dumps({"sessionId": session, "turns": turns}))


def grok_turn(ended, model="grok-4.7", tokens=(1000, 50, 600, 0), ticks=12_000_000_000):
    inp, out, cached, created = tokens
    usage = {
        "inputTokens": inp,
        "outputTokens": out,
        "cachedReadTokens": cached,
        "cacheCreationTokens": created,
        "totalTokens": inp + out,
        "costUsdTicks": ticks,
    }
    return {"endedAt": ended, **usage, "modelUsage": {model: usage}}


def test_grok_usage_is_read_per_session_local_day_and_model(conn, cfg, now):
    grok_session(
        cfg.grok_home,
        "/home/u/code/alpha",
        "s1",
        [
            # 23:30 and 00:30 in Prague: two lived calendar days.
            grok_turn("2026-12-03T22:30:00.123456789+00:00"),
            grok_turn("2026-12-03T23:30:00+00:00", tokens=(500, 20, 0, 100), ticks=5_000_000_000),
        ],
    )
    ai_usage.collect(conn, cfg, now, FakeRunner(), fake_cwd, fake_session_cwd, tz=PRAGUE)
    rows = conn.execute(
        "SELECT day, account, cwd, model, input_tokens, output_tokens, cache_read_tokens,"
        " cache_write_tokens, cost_usd FROM ai_usage_daily WHERE agent = 'grok' ORDER BY day"
    ).fetchall()
    # Grok counts cache reads inside its input; they move to the cache column.
    assert [tuple(r) for r in rows] == [
        ("2026-12-03", "default", "/home/u/code/alpha", "grok-4.7", 400, 50, 600, 0, 1.2),
        ("2026-12-04", "default", "/home/u/code/alpha", "grok-4.7", 400, 20, 0, 100, 0.5),
    ]


def test_grok_turns_of_one_day_add_up_and_empty_sessions_are_skipped(conn, cfg, now):
    grok_session(
        cfg.grok_home,
        "/home/u/scratch/note-1",
        "s2",
        [grok_turn("2026-12-04T08:00:00Z"), grok_turn("2026-12-04T09:00:00Z")],
    )
    grok_session(cfg.grok_home, "/home/u/x", "empty", [{"endedAt": "2026-12-04T08:00:00Z"}])
    ai_usage.collect(conn, cfg, now, FakeRunner(), fake_cwd, fake_session_cwd, tz=PRAGUE)
    rows = conn.execute(
        "SELECT cwd, input_tokens, cost_usd FROM ai_usage_daily WHERE agent = 'grok'"
    ).fetchall()
    assert [tuple(r) for r in rows] == [("/home/u/scratch/note-1", 800, 2.4)]
    before = usage_rows(conn)
    ai_usage.collect(conn, cfg, now, FakeRunner(), fake_cwd, fake_session_cwd, tz=PRAGUE)
    assert usage_rows(conn) == before


def test_no_grok_folder_reads_nothing(conn, cfg, now):
    collect(conn, cfg, now)
    assert (
        conn.execute("SELECT count(*) FROM ai_usage_daily WHERE agent = 'grok'").fetchone()[0] == 0
    )
