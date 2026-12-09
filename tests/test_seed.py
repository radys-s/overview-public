from overview import projects
from overview.config import Config, ExtraProject, ProjectRoot
from overview.seed import clean_remote, find_repos, seed_projects, slugify


def repo(path):
    (path / ".git").mkdir(parents=True)
    return path


def no_remote(path):
    return None


def snapshot(conn):
    return (
        [tuple(r) for r in conn.execute("SELECT * FROM projects ORDER BY id")],
        [tuple(r) for r in conn.execute("SELECT * FROM project_rules ORDER BY id")],
    )


def slugs(conn):
    return {r["slug"]: r for r in conn.execute("SELECT * FROM projects")}


def test_slugify_and_clean_remote():
    assert slugify("AI Bridge_Studio") == "ai-bridge-studio"
    assert slugify("---") == "project"
    assert clean_remote("https://user:secret@github.com/a/b.git") == "https://github.com/a/b.git"
    assert clean_remote("https://token@github.com/a/b.git") == "https://github.com/a/b.git"
    assert clean_remote("git@github.com:a/b.git") == "git@github.com:a/b.git"
    assert clean_remote(None) is None


def test_find_repos_respects_depth_and_skips_what_is_not_a_project(tmp_path):
    repo(tmp_path / "one")
    repo(tmp_path / "group" / "two")
    repo(tmp_path / "a" / "b" / "three")
    repo(tmp_path / "a" / "b" / "c" / "too-deep")
    repo(tmp_path / "one" / "vendor" / "nested")
    repo(tmp_path / ".hidden" / "x")
    repo(tmp_path / "node_modules" / "pkg")
    repo(tmp_path / "one.worktrees" / "branch")
    (tmp_path / "worktree").mkdir()
    (tmp_path / "worktree" / ".git").write_text("gitdir: /elsewhere/.git/worktrees/w")

    found = [p.relative_to(tmp_path).as_posix() for p in find_repos(tmp_path, 3)]
    assert found == ["a/b/three", "group/two", "one"]
    assert [p.name for p in find_repos(tmp_path, 1)] == ["one"]


def test_repos_become_projects_with_area_remote_and_a_path_rule(conn, tmp_path):
    root = tmp_path / "Osobni"
    alpha = repo(root / "Alpha App")
    repo(root / "_Archiv" / "old-thing")
    cfg = Config(data_dir=tmp_path, project_roots=(ProjectRoot(root, "personal"),))

    result = seed_projects(conn, cfg, lambda p: "https://u:tok@example.com/x/alpha.git")

    rows = slugs(conn)
    assert (result.projects, result.rules) == (2, 2)
    assert rows["alpha-app"]["area"] == "personal"
    assert rows["alpha-app"]["status"] == "active"
    assert rows["alpha-app"]["remote_url"] == "https://example.com/x/alpha.git"
    assert rows["old-thing"]["status"] == "archived"
    assert projects.resolve_path(conn, alpha / "src" / "main.py") == rows["alpha-app"]["id"]


def test_an_archive_root_marks_everything_inside_archived(conn, tmp_path):
    repo(tmp_path / "_Archiv" / "old")
    cfg = Config(data_dir=tmp_path, project_roots=(ProjectRoot(tmp_path / "_Archiv", "other"),))
    seed_projects(conn, cfg, no_remote)
    assert slugs(conn)["old"]["status"] == "archived"


def test_self_mode_makes_one_project_of_a_plain_folder(conn, tmp_path):
    root = tmp_path / "IOAI"
    (root / "notebooks").mkdir(parents=True)
    cfg = Config(data_dir=tmp_path, project_roots=(ProjectRoot(root, "olympiad", mode="self"),))

    seed_projects(conn, cfg, no_remote)

    rows = slugs(conn)
    assert list(rows) == ["ioai"]
    assert rows["ioai"]["area"] == "olympiad"
    assert projects.resolve_path(conn, root / "notebooks" / "a.ipynb") == rows["ioai"]["id"]


def test_same_folder_name_twice_gets_stable_numbered_slugs(conn, tmp_path):
    first = repo(tmp_path / "a" / "app")
    second = repo(tmp_path / "b" / "app")
    cfg = Config(data_dir=tmp_path, project_roots=(ProjectRoot(tmp_path, "personal"),))

    seed_projects(conn, cfg, no_remote)
    before = snapshot(conn)
    seed_projects(conn, cfg, no_remote)

    rows = slugs(conn)
    assert rows["app"]["repo_path"] == str(first)
    assert rows["app-2"]["repo_path"] == str(second)
    assert snapshot(conn) == before


def test_sibling_worktrees_folder_belongs_to_its_repo(conn, tmp_path):
    repo(tmp_path / "app")
    (tmp_path / "app.worktrees" / "feature").mkdir(parents=True)
    cfg = Config(data_dir=tmp_path, project_roots=(ProjectRoot(tmp_path, "personal"),))

    seed_projects(conn, cfg, no_remote)

    path = tmp_path / "app.worktrees" / "feature" / "x.py"
    assert projects.resolve_path(conn, path) == slugs(conn)["app"]["id"]


def test_worktree_root_is_resolved_through_the_git_file(conn, tmp_path):
    main = repo(tmp_path / "code" / "gym-app")
    checkout = tmp_path / "worktrees" / "SomeOtherName" / "t3-1"
    checkout.mkdir(parents=True)
    (checkout / ".git").write_text(f"gitdir: {main}/.git/worktrees/t3-1\n")
    cfg = Config(
        data_dir=tmp_path,
        project_roots=(ProjectRoot(tmp_path / "code", "personal"),),
        worktree_roots=(tmp_path / "worktrees", tmp_path / "missing"),
    )

    seed_projects(conn, cfg, no_remote)

    assert projects.resolve_path(conn, checkout / "lib") == slugs(conn)["gym-app"]["id"]


def test_worktree_root_falls_back_to_a_unique_name_match(conn, tmp_path):
    repo(tmp_path / "code" / "acme")
    repo(tmp_path / "code" / "a" / "twin")
    repo(tmp_path / "code" / "b" / "twin")
    for name in ("Acme", "twin", "unknown"):
        (tmp_path / "worktrees" / name / "gone").mkdir(parents=True)
    cfg = Config(
        data_dir=tmp_path,
        project_roots=(ProjectRoot(tmp_path / "code", "work"),),
        worktree_roots=(tmp_path / "worktrees",),
    )

    seed_projects(conn, cfg, no_remote)

    worktrees = tmp_path / "worktrees"
    assert (
        projects.resolve_path(conn, worktrees / "Acme" / "gone")
        == (slugs(conn)["acme"]["id"])
    )
    assert projects.resolve_path(conn, worktrees / "twin" / "gone") is None
    assert projects.resolve_path(conn, worktrees / "unknown" / "gone") is None


def test_extra_project_owns_all_its_paths_and_seeding_is_repeatable(conn, tmp_path):
    repo(tmp_path / "code" / "app")
    cfg = Config(
        data_dir=tmp_path,
        project_roots=(ProjectRoot(tmp_path / "code", "personal"),),
        extra_projects=(
            ExtraProject("scratch", "Scratch threads", "other", (tmp_path / "s1", tmp_path / "s2")),
        ),
    )

    first = seed_projects(conn, cfg, no_remote)
    before = snapshot(conn)
    second = seed_projects(conn, cfg, no_remote)

    scratch = slugs(conn)["scratch"]
    assert (scratch["name"], scratch["area"], scratch["repo_path"]) == (
        "Scratch threads",
        "other",
        None,
    )
    assert projects.resolve_path(conn, tmp_path / "s2" / "thread-1") == scratch["id"]
    assert first == second
    assert snapshot(conn) == before
