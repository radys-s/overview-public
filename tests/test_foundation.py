import tomllib
from datetime import timedelta

import pytest

from overview import cli, db, projects
from overview.collectors import recorded_run, upsert_raw
from overview.config import ConfigError, default_config_text, parse_config


def test_migrate_twice_applies_each_migration_once(conn):
    assert db.migrate(conn) == []
    names = [r["name"] for r in conn.execute("SELECT name FROM schema_migrations")]
    assert names == [name for name, _ in db._migration_files()]
    assert names[0] == "0001_init.sql"


def test_per_day_codex_and_opencode_records_make_way_for_session_records(monkeypatch, now):
    connection = db.connect(":memory:")
    every = db._migration_files()
    monkeypatch.setattr(db, "_migration_files", lambda: every[:1])
    db.migrate(connection)
    day = {"agent": "codex", "day": "2026-12-03", "model": "gpt-6.2-sol"}
    upsert_raw(connection, "ai_usage", "codex|default||2026-12-03|gpt-6.2-sol", day, now)
    upsert_raw(connection, "ai_usage", "codex|default|session:s|d|m", {**day, "session": "s"}, now)
    upsert_raw(connection, "ai_usage", "claude|A|p|d|m", {**day, "agent": "claude"}, now)

    monkeypatch.setattr(db, "_migration_files", lambda: every[:2])
    assert db.migrate(connection) == ["0002_usage_per_session.sql"]

    keys = [r[0] for r in connection.execute("SELECT ext_key FROM raw_events ORDER BY 1")]
    assert keys == ["claude|A|p|d|m", "codex|default|session:s|d|m"]


def test_failed_migration_leaves_no_partial_schema(monkeypatch):
    connection = db.connect(":memory:")
    broken = [("0001_bad.sql", "CREATE TABLE a (x);\nCREATE TABLE a (x);\n")]
    monkeypatch.setattr(db, "_migration_files", lambda: broken)
    with pytest.raises(Exception, match="already exists"):
        db.migrate(connection)
    tables = {r["name"] for r in connection.execute("SELECT name FROM sqlite_master")}
    assert "a" not in tables
    assert connection.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 0


def test_upsert_raw_reports_only_real_changes(conn, now):
    later = now + timedelta(hours=1)
    assert upsert_raw(conn, "s", "k1", {"a": 1, "b": 2}, now) is True
    assert upsert_raw(conn, "s", "k1", {"b": 2, "a": 1}, later) is False
    assert upsert_raw(conn, "s", "k1", {"a": 1, "b": 3}, later) is True
    row = conn.execute("SELECT * FROM raw_events").fetchone()
    assert (row["first_seen_at"], row["updated_at"]) == (
        "2026-12-04T15:00:00Z",
        "2026-12-04T16:00:00Z",
    )
    assert conn.execute("SELECT count(*) FROM raw_events").fetchone()[0] == 1


def test_recorded_run_stores_success_and_failure(conn, now):
    with recorded_run(conn, "ok-source", now) as stats:
        stats.rows_read = 3
        stats.rows_changed = 2
    with pytest.raises(RuntimeError), recorded_run(conn, "bad-source", now) as stats:
        stats.rows_read = 1
        raise RuntimeError("source went away")
    rows = {r["source"]: r for r in conn.execute("SELECT * FROM collector_runs")}
    assert (rows["ok-source"]["ok"], rows["ok-source"]["rows_changed"]) == (1, 2)
    assert rows["bad-source"]["ok"] == 0
    assert rows["bad-source"]["error"] == "RuntimeError: source went away"
    assert rows["bad-source"]["finished_at"] is not None


def test_resolve_path_picks_the_longest_matching_prefix(conn):
    outer = projects.add_project(conn, slug="outer", name="Outer", area="personal")
    inner = projects.add_project(conn, slug="inner", name="Inner", area="work")
    projects.add_path_rule(conn, outer, "/home/u/code")
    projects.add_path_rule(conn, inner, "/home/u/code/inner/")
    assert projects.resolve_path(conn, "/home/u/code") == outer
    assert projects.resolve_path(conn, "/home/u/code/app/src") == outer
    assert projects.resolve_path(conn, "/home/u/code/inner") == inner
    assert projects.resolve_path(conn, "/home/u/code/inner/x") == inner
    assert projects.resolve_path(conn, "/home/u/code-other") is None
    assert projects.resolve_path(conn, None) is None


def test_add_project_updates_the_row_with_the_same_slug(conn):
    first = projects.add_project(conn, slug="p", name="Old", area="personal")
    second = projects.add_project(conn, slug="p", name="New", area="school", status="paused")
    row = conn.execute("SELECT * FROM projects").fetchone()
    assert first == second
    assert (row["name"], row["area"], row["status"]) == ("New", "school", "paused")


def test_default_config_lists_only_existing_folders_and_parses(tmp_path):
    (tmp_path / "Projekty" / "Osobni").mkdir(parents=True)
    (tmp_path / "Projekty" / "IOAI").mkdir()
    (tmp_path / ".t3" / "worktrees").mkdir(parents=True)
    (tmp_path / ".t3" / "scratch").mkdir()
    (tmp_path / ".claude" / "projects").mkdir(parents=True)
    (tmp_path / ".claude-w" / "projects").mkdir(parents=True)
    (tmp_path / ".claude-mem").mkdir()

    text = default_config_text(tmp_path)
    cfg = parse_config(tomllib.loads(text), tmp_path / "data")

    assert [(r.path.name, r.area, r.mode) for r in cfg.project_roots] == [
        ("Osobni", "personal", "repos"),
        ("IOAI", "olympiad", "self"),
    ]
    assert [p.name for p in cfg.worktree_roots] == ["worktrees"]
    assert [(a.name, a.config_dir.name) for a in cfg.claude_accounts] == [
        ("A", ".claude"),
        ("W", ".claude-w"),
    ]
    assert [e.slug for e in cfg.extra_projects] == ["scratch", "temp"]
    assert str(tmp_path) not in text


def test_config_error_names_the_bad_key(tmp_path):
    with pytest.raises(ConfigError, match=r"project_roots\[0\]\.area"):
        parse_config({"project_roots": [{"path": "~/x", "area": "hobby"}]}, tmp_path)


@pytest.mark.parametrize(
    "command",
    [["projects", "list"], ["timer", "status"], ["report", "ai"], ["report", "git"]],
)
def test_a_reading_command_creates_the_tables_it_reads(tmp_path, monkeypatch, capsys, command):
    """A report run before the first `collect` after an update must not meet a missing table."""
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("OVERVIEW_CONFIG", str(config))
    monkeypatch.setenv("OVERVIEW_DATA_DIR", str(tmp_path / "data"))

    assert cli.main(command) == 0
