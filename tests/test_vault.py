from types import SimpleNamespace

import pytest

from overview import cli, projects, reports
from overview.collectors import NotSetUp, vault
from overview.config import Config


def write(base, folder, name, text):
    path = base / folder / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def notes(tmp_path):
    base = tmp_path / "Obsidian Vault"
    project, handoff = vault.FOLDERS["project"], vault.FOLDERS["handoff"]
    write(
        base,
        project,
        "Školní herbář",
        "---\ntype: project\nrepo: https://github.com/some-one/herbar\ntags:\n"
        "  - repo: not this\n---\nSecret text\n",
    )
    write(base, project, "Overview dashboard", "---\ntype: projekt\nstatus: plan\n---\n")
    write(base, project, "Copper Moth", "No frontmatter here.\n")
    write(base, project, "Copper Moth a Recorder - starší kontext", "Older notes.\n")
    write(base, project, "Tide Clock", "---\ntype: project\n---\n")
    write(base, project, "Projekty - přehled", "An overview, not a project.\n")
    write(
        base,
        handoff,
        "2026-10-09 codex → alex - herbar beta.3 fyzický test",
        "---\nstatus: open\n---\n",
    )
    write(
        base,
        handoff,
        "2026-10-10 claude → codex - Lantern review",
        "---\nstatus: open\n---\n",
    )
    write(base, handoff, "2026-10-12 claude → alex - old thing", "---\nstatus: done\n---\n")
    write(base, handoff, "2026-11-02 claude → Alex - try the hotkey", '---\nstatus: "Open"\n---\n')
    return base


@pytest.fixture
def cfg(tmp_path, notes):
    return Config(data_dir=tmp_path, vault=notes)


@pytest.fixture
def known(conn):
    herb = projects.add_project(
        conn,
        slug="herbar",
        name="herbar",
        area="personal",
        remote_url="git@github.com:some-one/herbar.git",
    )
    dash = projects.add_project(
        conn, slug="overview-dashboard", name="Overview dashboard", area="personal"
    )
    moth = projects.add_project(conn, slug="copper-moth", name="copper-moth", area="personal")
    tide = projects.add_project(conn, slug="tide-clock", name="tide-clock", area="personal")
    return herb, dash, moth, tide


def test_project_notes_find_their_project_by_repo_or_by_name(conn, cfg, now, known):
    stats = vault.collect(conn, cfg, now)
    assert (stats.rows_read, stats.rows_changed) == (10, 10)
    linked = dict(
        conn.execute("SELECT title, project_id FROM vault_notes WHERE kind = 'project'").fetchall()
    )
    herb, dash, moth, tide = known
    assert linked == {
        "Školní herbář": herb,
        "Overview dashboard": dash,
        "Copper Moth": moth,
        "Copper Moth a Recorder - starší kontext": moth,
        "Tide Clock": tide,
        "Projekty - přehled": None,
    }
    notes = {r["slug"]: r["note"] for r in reports.project_list(conn)}
    assert notes == {
        "herbar": "AI paměť/02 Projekty/Školní herbář.md",
        "overview-dashboard": "AI paměť/02 Projekty/Overview dashboard.md",
        "copper-moth": "AI paměť/02 Projekty/Copper Moth.md",
        "tide-clock": "AI paměť/02 Projekty/Tide Clock.md",
    }
    assert vault.collect(conn, cfg, now).rows_changed == 0


def test_only_titles_and_frontmatter_fields_are_kept(conn, cfg, now, known):
    vault.collect(conn, cfg, now)
    stored = " ".join(r[0] for r in conn.execute("SELECT payload FROM raw_events"))
    assert "Secret text" not in stored and "not this" not in stored


def test_open_handoffs_addressed_to_a_person_make_the_brief_line(conn, cfg, now, known):
    vault.collect(conn, cfg, now)
    assert vault.handoffs_line(conn) == (
        "Handoffs for you: try the hotkey (claude, 2 Nov);"
        " herbar beta.3 fyzický test (codex, 9 Oct)."
    )


def test_a_deleted_note_leaves_the_index(conn, cfg, notes, now, known):
    vault.collect(conn, cfg, now)
    (notes / vault.FOLDERS["handoff"] / "2026-11-02 claude → Alex - try the hotkey.md").unlink()
    vault.collect(conn, cfg, now)
    assert vault.handoffs_line(conn) == (
        "Handoffs for you: herbar beta.3 fyzický test (codex, 9 Oct)."
    )


def test_without_a_vault_folder_it_is_not_set_up(conn, tmp_path, now):
    with pytest.raises(NotSetUp):
        vault.collect(conn, Config(data_dir=tmp_path), now)
    with pytest.raises(NotSetUp):
        vault.collect(conn, Config(data_dir=tmp_path, vault=tmp_path / "missing"), now)


def test_repository_addresses_compare_in_any_form():
    forms = [
        "https://github.com/Some-One/herbar",
        "https://github.com/some-one/herbar.git",
        "git@github.com:some-one/herbar.git",
        "ssh://git@github.com/some-one/herbar/",
    ]
    assert {vault._repo(form) for form in forms} == {"github.com/some-one/herbar"}


def test_note_links_open_obsidian(tmp_path):
    link = vault.note_uri(tmp_path / "Obsidian Vault", "AI paměť/02 Projekty/Školní herbář.md")
    assert link == (
        "obsidian://open?vault=Obsidian%20Vault"
        "&file=AI%20pam%C4%9B%C5%A5/02%20Projekty/%C5%A0koln%C3%AD%20herb%C3%A1%C5%99"
    )


def test_projects_seed_links_the_notes_of_new_projects_at_once(conn, cfg, now, monkeypatch):
    vault.collect(conn, cfg, now)
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr(cli.db, "open", lambda path: conn)

    def seed(conn_, cfg_):
        projects.add_project(conn_, slug="tide-clock", name="tide-clock", area="personal")
        return SimpleNamespace(projects=1, rules=0)

    monkeypatch.setattr(cli, "seed_projects", seed)
    assert cli.main(["projects", "seed"]) == 0
    notes = {r["slug"]: r["note"] for r in reports.project_list(conn)}
    assert notes == {"tide-clock": "AI paměť/02 Projekty/Tide Clock.md"}
