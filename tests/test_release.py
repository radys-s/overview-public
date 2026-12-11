import subprocess
import sys
from pathlib import Path

import pytest

from overview import release


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Dev", "-c", "user.email=dev@example.com", *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src/overview/migrations").mkdir(parents=True)
    (repo / "src/overview/__init__.py").write_text('WHERE = "committed"\n')
    (repo / "src/overview/migrations/0001_init.sql").write_text("CREATE TABLE a (x);\n")
    (repo / "README.md").write_text("not code\n")
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "first")
    return repo


def half_done_work(repo: Path) -> None:
    """What the services ran on 2026-12-05: a draft migration and a half-edited module."""
    (repo / "src/overview/migrations/0002_draft.sql").write_text("CREATE TABLE b (y);\n")
    (repo / "src/overview/__init__.py").write_text('WHERE = "half-edited"\n')


def test_a_deploy_copies_only_what_is_committed(repo, tmp_path):
    half_done_work(repo)
    data = tmp_path / "data"

    sha, dirty = release.deploy(repo, data)

    assert (sha, dirty) == (git(repo, "rev-parse", "HEAD"), True)
    src = release.current_src(data)
    assert [p.name for p in (src / "overview/migrations").iterdir()] == ["0001_init.sql"]
    assert (src / "overview/__init__.py").read_text() == 'WHERE = "committed"\n'
    assert not (src.parent / "README.md").exists()
    assert release.deployed(data) == sha


def test_a_service_imports_the_deployed_copy_and_never_the_checkout(repo, tmp_path):
    half_done_work(repo)
    data = tmp_path / "data"
    release.deploy(repo, data)
    env_line, exec_line = release.Launch(Path(sys.executable), data).service_lines("x").splitlines()
    pythonpath = env_line.removeprefix('Environment="PYTHONPATH=').removesuffix('"')
    assert " -P -m overview.cli x" in exec_line

    # Started inside the checkout's src/, as a service started there would be.
    done = subprocess.run(
        [sys.executable, "-P", "-c", "import overview; print(overview.WHERE)"],
        env={"PYTHONPATH": pythonpath},
        cwd=repo / "src",
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == "committed"


def test_a_clean_checkout_reports_nothing_left_out(repo, tmp_path):
    (repo / "notes.txt").write_text("outside src\n")
    assert release.deploy(repo, tmp_path / "data")[1] is False


def test_each_commit_becomes_current_and_only_the_newest_releases_are_kept(repo, tmp_path):
    data = tmp_path / "data"
    shas = []
    for i in range(5):
        (repo / "src/overview/__init__.py").write_text(f'WHERE = "v{i}"\n')
        git(repo, "commit", "-qam", f"v{i}")
        shas.append(release.deploy(repo, data)[0])

    assert release.deployed(data) == shas[-1]
    kept = {p.name for p in release.root(data).iterdir() if not (p.is_symlink() or p.is_junction())}
    assert kept == set(shas[-release.KEEP :])
    assert (release.current_src(data) / "overview/__init__.py").read_text() == 'WHERE = "v4"\n'


def test_deploying_the_same_commit_again_changes_nothing(repo, tmp_path):
    data = tmp_path / "data"
    first = release.deploy(repo, data)
    assert release.deploy(repo, data) == first
    assert [
        p.name for p in release.root(data).iterdir() if not (p.is_symlink() or p.is_junction())
    ] == [first[0]]


def test_deploying_an_older_commit_again_makes_it_current(repo, tmp_path):
    data = tmp_path / "data"
    old = release.deploy(repo, data)[0]
    (repo / "src/overview/__init__.py").write_text('WHERE = "new"\n')
    git(repo, "commit", "-qam", "new")
    release.deploy(repo, data)
    git(repo, "checkout", "-q", old)

    assert release.deploy(repo, data)[0] == old
    assert release.deployed(data) == old


@pytest.mark.parametrize("where", ["outside", "inside"])
def test_a_folder_that_is_not_the_top_of_a_checkout_is_refused(repo, tmp_path, where):
    folder = tmp_path / "plain" if where == "outside" else repo / "src"
    folder.mkdir(exist_ok=True)
    with pytest.raises(release.ReleaseError):
        release.deploy(folder, tmp_path / "data")
    assert not release.root(tmp_path / "data").exists()


@pytest.mark.posix_only
def test_service_lines_double_percent_signs_and_quote_paths():
    launch = release.Launch(Path("/opt/my app/python"), Path("/data/100%"))
    assert launch.service_lines("watcher run") == (
        'Environment="PYTHONPATH=/data/100%%/releases/current/src"\n'
        'ExecStart="/opt/my app/python" -P -m overview.cli watcher run\n'
    )


@pytest.mark.posix_only
def test_a_key_binding_runs_the_deployed_copy_with_its_paths_quoted(tmp_path):
    launch = release.Launch(Path("/opt/my python/bin/python3"), tmp_path / "data dir")
    src = tmp_path / "data dir" / "releases" / "current" / "src"
    assert launch.command("task quick") == (
        f"env PYTHONPATH='{src}' '/opt/my python/bin/python3' -P -m overview.cli task quick"
    )


def test_a_deploy_restarts_the_watcher_only_where_it_is_installed(tmp_path, monkeypatch):
    from overview import cli, services

    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("OVERVIEW_CONFIG", str(config))
    monkeypatch.setenv("OVERVIEW_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cli, "_deploy", lambda data_dir: None)
    monkeypatch.setattr(services, "unit_dir", lambda: tmp_path)
    calls = []
    monkeypatch.setattr(services, "systemctl", lambda args: calls.append(list(args)))

    assert cli.main(["deploy"]) == 0
    assert calls == []
    (tmp_path / services.WATCHER).write_text("[Unit]\n", encoding="utf-8")
    assert cli.main(["deploy"]) == 0
    assert calls == [["try-restart", services.WATCHER]]
