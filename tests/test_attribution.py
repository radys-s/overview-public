from pathlib import Path

import pytest

from overview import projects
from overview.attribution import Attribution, Match

T3 = "com.t3tools.T3Code"
HOME = Path("/home/dev")


@pytest.fixture
def alpha(conn):
    project = projects.add_project(
        conn,
        slug="alpha",
        name="Alpha App",
        area="personal",
        repo_path="/home/dev/code/alpha-repo",
        remote_url="git@github.com:dev/alpha.git",
    )
    projects.add_path_rule(conn, project, "/home/dev/code/alpha-repo")
    return project


@pytest.fixture
def beta(conn):
    project = projects.add_project(
        conn,
        slug="beta",
        name="Beta",
        area="work",
        repo_path="/home/dev/code/beta",
        remote_url="https://github.com/dev/beta.git",
    )
    projects.add_path_rule(conn, project, "/home/dev/code/beta")
    return project


def rule(conn, project, kind, pattern):
    return conn.execute(
        "INSERT INTO project_rules (project_id, kind, pattern) VALUES (?, ?, ?)",
        (project, kind, pattern),
    ).lastrowid


@pytest.mark.parametrize("first", ["Alpha App", "alpha", "ALPHA-REPO"])
def test_a_t3_window_belongs_to_the_project_its_title_starts_with(conn, alpha, first):
    match = Attribution(conn, HOME).match(T3, f"{first} / Fix the login", None)
    assert match == Match(alpha, "t3")


def test_a_t3_title_without_a_project_part_or_with_an_unknown_one_is_unassigned(conn, alpha):
    attribution = Attribution(conn, HOME)
    assert attribution.match(T3, "Alpha App", None) == Match(None, None)
    assert attribution.match(T3, "Gamma / Fix the login", None) == Match(None, None)
    assert attribution.match("other-app", "Alpha App / Fix", None) == Match(None, None)


def test_a_name_two_projects_share_is_not_guessed(conn, alpha):
    projects.add_project(
        conn, slug="alpha-app", name="Alpha", area="work", repo_path="/home/dev/other/alpha"
    )
    # "alpha" is the slug of one project and the name and folder of the other.
    assert Attribution(conn, HOME).match(T3, "alpha / Thread", None) == Match(None, None)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/dev/alpha",
        "https://github.com/dev/alpha/pull/12?diff=split#files",
        "https://GitHub.com/dev/alpha/",
    ],
)
def test_a_page_of_the_projects_repository_belongs_to_it(conn, alpha, beta, url):
    match = Attribution(conn, HOME).match("google-chrome", "Pull request", url)
    assert match == Match(alpha, "remote")


@pytest.mark.parametrize(
    "url", ["https://github.com/dev/alphabet", "https://github.com/dev", "https://example.com/"]
)
def test_another_repository_or_site_is_unassigned(conn, alpha, url):
    assert Attribution(conn, HOME).match("google-chrome", "Page", url) == Match(None, None)


@pytest.mark.parametrize(
    "title",
    [
        "nvim ~/code/alpha-repo/src/app.py",
        "/home/dev/code/alpha-repo",
        "fish: /home/dev/code/alpha-repo/docs (main)",
    ],
)
def test_a_project_folder_in_the_title_assigns_the_window(conn, alpha, beta, title):
    assert Attribution(conn, HOME).match("kitty", title, None) == Match(alpha, "path")


def test_a_folder_outside_every_project_is_unassigned(conn, alpha):
    match = Attribution(conn, HOME).match("kitty", "~/code/alpha-repository/x", None)
    assert match == Match(None, None)


def test_a_title_rule_wins_over_the_built_in_matches(conn, alpha, beta):
    rule_id = rule(conn, beta, "window_title", "Fix the Login")
    match = Attribution(conn, HOME).match(T3, "Alpha App / fix the login", None)
    assert match == Match(beta, f"rule:{rule_id}")


def test_a_domain_rule_covers_the_site_and_its_subdomains_only(conn, alpha):
    rule_id = rule(conn, alpha, "domain", "example.com")
    attribution = Attribution(conn, HOME)
    for url in ("https://example.com/a", "https://docs.example.com/"):
        assert attribution.match("google-chrome", "Page", url) == Match(alpha, f"rule:{rule_id}")
    assert attribution.match("google-chrome", "Page", "https://notexample.com/") == Match(
        None, None
    )


def test_a_class_rule_assigns_every_window_of_an_app(conn, beta):
    rule_id = rule(conn, beta, "window_class", "figma-linux")
    match = Attribution(conn, HOME).match("Figma-Linux", "Untitled", None)
    assert match == Match(beta, f"rule:{rule_id}")


def test_the_longer_of_two_matching_title_rules_wins(conn, alpha, beta):
    rule(conn, alpha, "window_title", "report")
    longer = rule(conn, beta, "window_title", "quarterly report")
    match = Attribution(conn, HOME).match("writer", "Quarterly report.odt", None)
    assert match == Match(beta, f"rule:{longer}")


def test_a_local_page_inside_a_project_folder_belongs_to_it(conn, alpha):
    attribution = Attribution(conn, HOME)
    inside = "file:///home/dev/code/alpha-repo/out/my%20report.html"
    assert attribution.match("google-chrome", "Report", inside) == Match(alpha, "path")
    outside = "file:///home/dev/Downloads/report.html"
    assert attribution.match("google-chrome", "Report", outside) == Match(None, None)
