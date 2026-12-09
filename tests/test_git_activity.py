import json
import os
import subprocess
from datetime import UTC, timedelta, timezone
from pathlib import Path

import pytest

from overview import projects, reports
from overview.collectors import git_activity
from overview.config import Config, ConfigError, parse_config

# sha, author email, authored at, subject, numstat lines (added, deleted, path)
Commit = tuple[str, str, str, str, list[tuple[str, str, str]]]


def _log_record(sha: str, email: str, authored_at: str, subject: str, stats) -> str:
    header = "\x1e" + "\x1f".join((sha, email, authored_at, subject))
    lines = [f"{a}\t{d}\t{p}" for a, d, p in stats]
    return "\n".join([header, *lines]) + "\n"


class FakeGit:
    """Answers the collector's listing and detail calls from commits per repository.

    The listing returns every commit, as `-F --author` would for a substring match.
    """

    def __init__(self, commits: dict[Path, list[Commit]]) -> None:
        self.commits = {str(repo): records for repo, records in commits.items()}
        self.calls: list[list[str]] = []

    def detail_calls(self) -> list[list[str]]:
        return [call for call in self.calls if "--no-walk=unsorted" in call]

    def __call__(self, args) -> str:
        args = list(args)
        self.calls.append(args)
        records = self.commits[args[1]]
        if "--no-walk=unsorted" in args:
            by_sha = {record[0]: record for record in records}
            wanted = args[args.index("--numstat") + 1 : args.index("--")]
            return "".join(_log_record(*by_sha[sha]) for sha in wanted)
        return "".join(f"{sha}\x1f{email}\n" for sha, email, *_ in records)


def _add_repo_project(conn, slug: str, name: str, repo_path: Path) -> int:
    if repo_path.is_dir():
        (repo_path / ".git").mkdir(exist_ok=True)
    pid = projects.add_project(conn, slug=slug, name=name, area="personal", repo_path=repo_path)
    projects.add_path_rule(conn, pid, repo_path)
    return pid


def _mine(sha: str, at: str = "2026-12-04T10:00:00Z", lines: str = "1") -> Commit:
    return (sha, "dev@example.com", at, f"Commit {sha}", [(lines, "0", "a.py")])


@pytest.fixture
def alpha(conn, tmp_path) -> Path:
    repo = tmp_path / "alpha"
    repo.mkdir()
    _add_repo_project(conn, "alpha", "Alpha", repo)
    return repo


@pytest.fixture
def cfg(tmp_path) -> Config:
    return Config(data_dir=tmp_path, git_authors=("dev@example.com",))


def test_collect_stores_exact_payloads_including_binary_and_is_idempotent(conn, alpha, cfg, now):
    fake = FakeGit(
        {
            alpha: [
                (
                    "abc123",
                    "Dev@Example.com",
                    "2026-12-03T23:30:00+02:00",
                    "Add feature",
                    [("12", "3", "src/app.py"), ("-", "-", "assets/logo.png")],
                ),
                ("def456", "dev@example.com", "2026-12-04T10:00:00Z", "Empty checkpoint", []),
            ]
        }
    )

    first = git_activity.collect(conn, cfg, now, run=fake)
    assert (first.rows_read, first.rows_changed, first.notes) == (2, 2, [])

    raw = conn.execute(
        "SELECT ext_key, payload FROM raw_events WHERE source = 'git' ORDER BY ext_key"
    ).fetchall()
    assert [r["ext_key"] for r in raw] == [f"{alpha}:abc123", f"{alpha}:def456"]
    assert json.loads(raw[0]["payload"]) == {
        "repo": str(alpha),
        "sha": "abc123",
        "author_email": "Dev@Example.com",
        "authored_at": "2026-12-03T21:30:00Z",
        "subject": "Add feature",
        "files": 2,
        "insertions": 12,
        "deletions": 3,
    }
    assert json.loads(raw[1]["payload"]) == {
        "repo": str(alpha),
        "sha": "def456",
        "author_email": "dev@example.com",
        "authored_at": "2026-12-04T10:00:00Z",
        "subject": "Empty checkpoint",
        "files": 0,
        "insertions": 0,
        "deletions": 0,
    }

    second = git_activity.collect(conn, cfg, now + timedelta(minutes=15), run=fake)
    assert (second.rows_read, second.rows_changed) == (2, 0)
    assert len(fake.detail_calls()) == 1, "stored commits are not read again"
    assert conn.execute("SELECT count(*) FROM git_commits").fetchone()[0] == 2


def test_each_run_lists_branches_remotes_and_tags_and_reads_new_commits_in_batches(
    conn, alpha, cfg, now, monkeypatch
):
    monkeypatch.setattr(git_activity, "_BATCH", 2)
    fake = FakeGit({alpha: [_mine(sha) for sha in ("e5", "c3", "a1", "d4", "b2")]})

    git_activity.collect(conn, cfg, now, run=fake)

    base = ["-C", str(alpha), "log"]
    detail = [*base, "--no-walk=unsorted", "--format=%x1e%H%x1f%ae%x1f%aI%x1f%s", "--numstat"]
    assert fake.calls == [
        [
            *base,
            "--branches",
            "--remotes",
            "--tags",
            "--no-merges",
            "-F",
            "--author=dev@example.com",
            "--format=%H%x1f%ae",
        ],
        [*detail, "a1", "b2", "--"],
        [*detail, "c3", "d4", "--"],
        [*detail, "e5", "--"],
    ]
    assert conn.execute("SELECT count(*) FROM git_commits").fetchone()[0] == 5


def test_substring_author_match_from_other_author_is_not_stored(conn, alpha, cfg, now):
    fake = FakeGit(
        {
            alpha: [
                ("aaa111", "other-dev@example.com", "2026-12-04T09:00:00Z", "Not mine", []),
                _mine("bbb222"),
            ]
        }
    )

    stats = git_activity.collect(conn, cfg, now, run=fake)
    assert (stats.rows_read, stats.rows_changed) == (1, 1)
    assert [call[-2] for call in fake.detail_calls()] == ["bbb222"]
    assert [r["sha"] for r in conn.execute("SELECT sha FROM git_commits")] == ["bbb222"]


def test_a_stored_commit_that_is_no_longer_reachable_is_removed(conn, alpha, cfg, now):
    kept, draft = _mine("a1"), _mine("b2", lines="5")
    amended = ("c3", "dev@example.com", draft[2], "Draft, amended", [("6", "0", "a.py")])
    fake = FakeGit({alpha: [kept, draft]})
    git_activity.collect(conn, cfg, now, run=fake)

    fake.commits[str(alpha)] = [kept, amended]
    stats = git_activity.collect(conn, cfg, now + timedelta(minutes=15), run=fake)

    assert (stats.rows_read, stats.rows_changed) == (2, 2)
    rows = conn.execute("SELECT sha, insertions FROM git_commits ORDER BY sha").fetchall()
    assert [tuple(r) for r in rows] == [("a1", 1), ("c3", 6)]


def test_numstat_lines_that_are_not_counts_are_skipped(conn, alpha, cfg, now):
    odd = [("4", "1", "a.py"), ("x", "1", "b.py"), ("²", "0", "c.py"), ("-", "-", "logo.png")]
    fake = FakeGit({alpha: [("a1", "dev@example.com", "2026-12-04T10:00:00Z", "Odd", odd)]})

    git_activity.collect(conn, cfg, now, run=fake)

    row = conn.execute("SELECT files, insertions, deletions FROM git_commits").fetchone()
    assert tuple(row) == (2, 4, 1)


def test_a_project_folder_that_is_not_a_repository_is_passed_over_quietly(conn, tmp_path, now):
    plain = tmp_path / "notes"
    plain.mkdir()
    projects.add_project(conn, slug="notes", name="Notes", area="personal", repo_path=plain)
    calls = []
    cfg = Config(data_dir=tmp_path, git_authors=("dev@example.com",))
    stats = git_activity.collect(conn, cfg, now, run=lambda args: calls.append(args) or "")
    assert (calls, stats.notes) == ([], [])


def test_a_git_failure_does_not_repeat_the_author_addresses(tmp_path):
    with pytest.raises(git_activity.GitError) as failure:
        git_activity.run_git(["-C", str(tmp_path), "log", "--author=dev@example.com"])
    assert "dev@example.com" not in str(failure.value)
    assert "git exited with" in str(failure.value)


def test_missing_or_failing_repo_is_noted_and_run_succeeds(conn, tmp_path, cfg, now):
    missing = tmp_path / "gone"
    broken = tmp_path / "broken"
    broken.mkdir()
    good = tmp_path / "good"
    good.mkdir()
    _add_repo_project(conn, "gone", "Gone", missing)
    _add_repo_project(conn, "broken", "Broken", broken)
    _add_repo_project(conn, "good", "Good", good)
    good_git = FakeGit({good: [_mine("ccc333")]})

    def fake_run(args):
        if str(broken) in args:
            raise git_activity.GitError("not a git repository")
        return good_git(args)

    stats = git_activity.collect(conn, cfg, now, run=fake_run)
    assert (stats.rows_read, stats.rows_changed) == (1, 1)
    assert len(stats.notes) == 2
    assert any(str(missing) in note for note in stats.notes)
    assert any(str(broken) in note for note in stats.notes)
    run_row = conn.execute("SELECT ok FROM collector_runs WHERE source = 'git'").fetchone()
    assert run_row["ok"] == 1


def test_a_repository_git_fails_on_changes_nothing(conn, alpha, cfg, now):
    fake = FakeGit({alpha: [_mine("a1")]})
    git_activity.collect(conn, cfg, now, run=fake)

    # a1 is gone and b2 is new, but reading b2 fails: a1 must stay until a run succeeds.
    fake.commits[str(alpha)] = [_mine("b2")]

    def fail_on_details(args):
        if "--no-walk=unsorted" in args:
            raise git_activity.GitError("git exited with 128: fatal: bad object")
        return fake(args)

    stats = git_activity.collect(conn, cfg, now + timedelta(minutes=15), run=fail_on_details)

    assert stats.notes == [f"{alpha}: git exited with 128: fatal: bad object"]
    assert (stats.rows_read, stats.rows_changed) == (0, 0)
    assert [r["sha"] for r in conn.execute("SELECT sha FROM git_commits")] == ["a1"]


def test_derive_maps_project_and_local_day_crossing_midnight(conn, tmp_path, cfg, now):
    repo = tmp_path / "alpha"
    repo.mkdir()
    pid = _add_repo_project(conn, "alpha", "Alpha", repo)
    fake = FakeGit({repo: [_mine("mid111", at="2026-12-03T23:30:00Z")]})
    git_activity.collect(conn, cfg, now, run=fake)

    plus_two = timezone(timedelta(hours=2))
    written = git_activity.derive(conn, to_local=lambda d: d.astimezone(plus_two))
    assert written == 1

    row = conn.execute("SELECT project_id, day, authored_at FROM git_commits").fetchone()
    assert (row["project_id"], row["day"], row["authored_at"]) == (
        pid,
        "2026-12-04",
        "2026-12-03T23:30:00Z",
    )


def test_no_author_anywhere_records_note_and_stores_nothing(conn, alpha, tmp_path, now):
    cfg = Config(data_dir=tmp_path)

    def no_global_email(args):
        assert args == ["config", "--global", "--get-all", "user.email"]
        raise git_activity.GitError("exit 1")

    stats = git_activity.collect(conn, cfg, now, run=no_global_email)
    assert (stats.rows_read, stats.rows_changed, stats.notes) == (
        0,
        0,
        ["no git author configured"],
    )
    assert conn.execute("SELECT count(*) FROM raw_events WHERE source = 'git'").fetchone()[0] == 0
    assert conn.execute("SELECT ok FROM collector_runs WHERE source = 'git'").fetchone()["ok"] == 1


def test_config_parses_git_authors_and_rejects_invalid_values(tmp_path):
    cfg = parse_config({"git_authors": ["dev@example.com", "work@example.com"]}, tmp_path)
    assert cfg.git_authors == ("dev@example.com", "work@example.com")

    for bad in ("dev@example.com", [""], ["  "], [123]):
        with pytest.raises(ConfigError, match="git_authors"):
            parse_config({"git_authors": bad}, tmp_path)


def test_reports_aggregate_commits_by_project_and_day(conn, tmp_path, cfg, now):
    alpha = tmp_path / "alpha"
    unmapped = tmp_path / "unmapped"
    alpha.mkdir()
    (unmapped / ".git").mkdir(parents=True)
    _add_repo_project(conn, "alpha", "Alpha", alpha)
    projects.add_project(conn, slug="unmapped", name="Unmapped", area="other", repo_path=unmapped)
    fake = FakeGit(
        {
            alpha: [
                ("a1", "dev@example.com", "2026-12-02T12:00:00Z", "Old", [("10", "2", "a.py")]),
                ("a2", "dev@example.com", "2026-12-04T12:00:00Z", "New", [("5", "1", "b.py")]),
            ],
            unmapped: [
                ("u1", "dev@example.com", "2026-12-04T13:00:00Z", "Solo", [("7", "4", "c.py")])
            ],
        }
    )

    git_activity.collect(conn, cfg, now, run=fake)
    git_activity.derive(conn, to_local=lambda d: d.astimezone(UTC))

    by_project = [dict(r) for r in reports.commits_by_project(conn, "2026-12-01")]
    assert [(r["label"], r["commits"], r["insertions"], r["deletions"]) for r in by_project] == [
        ("Alpha", 2, 15, 3),
        (str(unmapped), 1, 7, 4),
    ]

    by_day = [dict(r) for r in reports.commits_by_day(conn, "2026-12-01")]
    assert [(r["label"], r["commits"], r["insertions"], r["deletions"]) for r in by_day] == [
        ("2026-12-02", 1, 10, 2),
        ("2026-12-04", 2, 12, 5),
    ]


class Repo:
    """A real git repository whose commits get a fixed author and time."""

    def __init__(self, path: Path) -> None:
        path.mkdir()
        self.path = path
        self.git("init", "-q", "-b", "main")

    def git(
        self, *args: str, at: str = "2026-12-04T12:00:00+00:00", email: str = "dev@example.com"
    ) -> None:
        who = ["-c", f"user.email={email}", "-c", "user.name=Dev"]
        subprocess.run(
            ["git", "-C", str(self.path), *who, *args],
            check=True,
            capture_output=True,
            env={**os.environ, "GIT_AUTHOR_DATE": at, "GIT_COMMITTER_DATE": at},
        )

    def commit(self, text: str, subject: str, **who: str) -> None:
        (self.path / "notes.txt").write_text(text, encoding="utf-8")
        self.git("add", "notes.txt", **who)
        self.git("commit", "-q", "-m", subject, **who)


@pytest.fixture
def real_repo(conn, tmp_path, monkeypatch) -> tuple[Repo, int]:
    # The machine's git settings (signing, hooks, default branch) stay out of the tests.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = Repo(tmp_path / "real-repo")
    return repo, _add_repo_project(conn, "real-repo", "Real Repo", repo.path)


def test_end_to_end_on_real_git_repo(conn, real_repo, cfg, now):
    repo, pid = real_repo
    repo.commit("one\ntwo\n", "First", at="2026-12-03T10:00:00+00:00")
    repo.commit(
        "one\ntwo\nthree\n", "Ignored", at="2026-12-03T11:00:00+00:00", email="other@example.com"
    )
    repo.commit("one\nthree\n", "Second", at="2026-12-04T12:00:00+00:00")

    stats = git_activity.collect(conn, cfg, now)

    assert (stats.rows_read, stats.rows_changed, stats.notes) == (2, 2, [])
    rows = conn.execute(
        "SELECT project_id, files, insertions, deletions FROM git_commits ORDER BY authored_at"
    ).fetchall()
    assert [tuple(r) for r in rows] == [(pid, 1, 2, 0), (pid, 1, 0, 1)]


def test_end_to_end_an_amended_commit_counts_once(conn, real_repo, cfg, now):
    repo, _ = real_repo
    repo.commit("draft\n", "Draft", at="2026-12-04T10:00:00+00:00")
    git_activity.collect(conn, cfg, now)

    (repo.path / "notes.txt").write_text("draft\nfixed\n", encoding="utf-8")
    repo.git("commit", "-q", "-a", "--amend", "-m", "Draft, fixed", at="2026-12-04T14:00:00+00:00")
    stats = git_activity.collect(conn, cfg, now + timedelta(minutes=15))

    assert (stats.rows_read, stats.rows_changed) == (1, 2)
    assert [r[0] for r in conn.execute("SELECT insertions FROM git_commits")] == [2]


def test_end_to_end_an_old_commit_that_arrives_late_is_found(conn, real_repo, cfg, now):
    repo, _ = real_repo
    repo.commit("one\n", "Recent", at="2026-12-04T10:00:00+00:00")
    git_activity.collect(conn, cfg, now)

    # As if fetched today from a machine where it was written a month ago.
    repo.commit("one\ntwo\n", "Old work", at="2026-11-01T10:00:00+00:00")
    stats = git_activity.collect(conn, cfg, now + timedelta(minutes=15))

    assert (stats.rows_read, stats.rows_changed) == (2, 1)
    authored = [r[0] for r in conn.execute("SELECT authored_at FROM git_commits ORDER BY 1")]
    assert authored == ["2026-11-01T10:00:00Z", "2026-12-04T10:00:00Z"]


def test_end_to_end_a_stash_is_not_work(conn, real_repo, cfg, now):
    repo, _ = real_repo
    repo.commit("one\n", "Work")
    (repo.path / "notes.txt").write_text("one\nunsaved\n", encoding="utf-8")
    repo.git("stash", "-q")

    stats = git_activity.collect(conn, cfg, now)

    assert stats.rows_read == 1
    assert conn.execute("SELECT count(*) FROM git_commits").fetchone()[0] == 1


def test_end_to_end_a_subject_with_line_break_characters_is_kept(conn, real_repo, cfg, now):
    repo, _ = real_repo
    repo.commit("one\ntwo\n", "Fix\rparser edge")

    git_activity.collect(conn, cfg, now)

    payload = json.loads(
        conn.execute("SELECT payload FROM raw_events WHERE source = 'git'").fetchone()[0]
    )
    assert (payload["subject"], payload["files"], payload["insertions"]) == (
        "Fix\rparser edge",
        1,
        2,
    )
