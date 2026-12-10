"""The pages over HTTP: every route renders fresh, and text from outside stays text."""

import re
from contextlib import closing
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from overview import db, tasks
from overview.api import create_app
from overview.config import Config

NOW = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
PAGES = ("/", "/plan", "/time", "/ai", "/projects", "/news", "/me")


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path)


@pytest.fixture
def client(cfg):
    return TestClient(create_app(cfg, now=lambda: NOW), base_url="http://127.0.0.1")


@pytest.fixture
def conn(cfg, client):
    with closing(db.connect(cfg.db_path)) as connection:
        yield connection


@pytest.mark.parametrize("path", PAGES)
def test_every_page_renders_fresh_and_marks_itself_in_the_menu(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert f'<a href="{path}" aria-current="page">' in response.text
    assert response.text.count('aria-current="page"') == 1


def test_text_from_feeds_and_tasks_is_escaped(client, conn):
    conn.execute(
        "INSERT INTO news_items (item_key, feed, kind, title, link, published_at, first_seen_at)"
        " VALUES ('x', 'Feed', 'tech', '<script>alert(1)</script>', 'javascript:alert(2)',"
        " '2026-12-04T12:00:00Z', '2026-12-04T12:00:00Z')"
    )
    tasks.add(conn, "<img src=x onerror=alert(3)>", NOW)
    page = client.get("/").text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&lt;img src=x onerror=alert(3)&gt;" in page
    assert "<script>alert(1)" not in page and "<img src=x" not in page
    assert "javascript:" not in page
    news = client.get("/news").text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in news
    assert "<script>alert(1)" not in news and "javascript:" not in news


def test_the_stylesheet_and_script_are_served_under_a_version(client):
    page = client.get("/").text
    assert "/static/app.css?v=" in page and "/static/app.js?v=" in page
    css = client.get("/static/app.css")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    assert client.get("/static/app.js").status_code == 200


def test_a_page_under_another_host_name_is_refused(cfg):
    outside = TestClient(create_app(cfg, now=lambda: NOW), base_url="http://evil.example")
    assert outside.get("/").status_code == 400


def test_an_empty_projects_page_says_how_to_fill_it(client):
    assert "No projects yet" in client.get("/projects").text


def test_the_ai_page_sums_the_models_it_leaves_out(client, conn):
    conn.executemany(
        "INSERT INTO ai_usage_daily VALUES ('2026-12-03', 'claude', 'A', 'k', NULL, NULL,"
        " ?, 10, 10, 0, 0, ?, 1)",
        [(f"m{n:02d}", 12.0 - n) for n in range(12)],
    )
    assert "2 more models, $3.00 together." in client.get("/ai").text


def test_every_live_region_on_today_has_its_own_name(client):
    # The page refreshes by swapping each region for the one with the same name.
    names = re.findall(r'data-region="([^"]+)"', client.get("/").text)
    assert len(names) == len(set(names))
    panels = {"news", "tokens", "line", "needs-n", "tasks-n", "mail", "linkedin", "week", "ai30"}
    assert panels <= set(names)


def test_the_ticker_copy_is_hidden_from_screen_readers_and_the_tab_key(client, conn):
    conn.execute(
        "INSERT INTO news_items (item_key, feed, kind, title, link, published_at, first_seen_at)"
        " VALUES ('x', 'Feed', 'tech', 'Headline', 'https://example.com/a',"
        " '2026-12-04T12:00:00Z', '2026-12-04T12:00:00Z')"
    )
    page = client.get("/").text
    assert page.count('<ul class="d-run">') == 1
    assert page.count('<ul class="d-run" aria-hidden="true">') == 1
    links = re.findall(r'<a href="https://example.com/a"[^>]*>', page)
    assert len(links) == 2
    assert ['tabindex="-1"' in a for a in links] == [False, True]


def test_today_draws_a_year_of_commits_with_one_square_for_today(client):
    html = client.get("/").text
    assert html.count('<div class="cg-week') == 53
    assert html.count('class="cg-d today"') == 1
    assert 'data-cg="Today: no commits"' in html
    assert "<span data-cg-read>No commits yet today.</span>" in html


def test_the_account_keeps_its_total_on_top_and_gives_every_row_what_to_sort_by(client, conn):
    conn.execute(
        "INSERT INTO ai_usage_daily VALUES ('2026-12-04', 'claude', 'A', 'k', '/code/foo', NULL,"
        " 'm', 1000, 500, 0, 0, 2.5, 1)"
    )
    page = client.get("/").text
    table = page[page.index('<table class="s-ledger">') : page.index("</table>")]
    head, body = table.split("<tbody", 1)
    assert "<td>Total</td>" in head and "Total" not in body and "<tfoot" not in table
    assert re.findall(r'data-sort="(\w+)"', head) == ["name", "active", "tokens", "cost", "week"]
    # The server's order is by API price, most first, and the head says so.
    assert head.count("aria-sort") == 1
    assert '<th class="r" aria-sort="descending"><button type="button" class="s-sort"' in head
    assert 'data-n="0" data-s-name="foo" data-s-tokens="1500" data-s-cost="2.5"' in body


def test_a_mail_opens_its_conversation_in_gmail_from_the_panel_and_from_needs_you(client, conn):
    link = "https://mail.google.com/mail/u/?authuser=me%40example.org#all/ff"
    conn.execute(
        "INSERT INTO mail_messages (message_key, account, received_at, sender, sender_address,"
        " subject, to_me, from_me, bulk, unread, answered, flagged, primary_tab, tab, link)"
        " VALUES ('k', 'gmail', '2026-12-04T10:00:00Z', 'Jana', 'jana@example.org', 'Lunch?',"
        " 1, 0, 0, 1, 0, 0, 1, 'primary', ?), ('n', 'gmail', '2026-12-04T09:00:00Z', 'Old server',"
        " 'old@example.org', 'No link', 0, 0, 1, 0, 0, 0, NULL, NULL, NULL)",
        (link,),
    )
    page = client.get("/").text
    opens = f'href="{link}" target="_blank" rel="noopener noreferrer"'
    assert f'<a class="d-mt" {opens}><b>Jana</b><span>Lunch?</span></a>' in page
    assert f'<a class="p-note" {opens}>Jana: Lunch?</a>' in page
    assert '<span class="d-mt"><b>Old server</b><span>No link</span></span>' in page


def test_today_places_its_panels_from_the_stored_layout(client):
    lay = client.get("/api/layout").json()["layout"]
    lay["areas"]["strip"].insert(0, lay["areas"]["l"].pop())  # needs into the bottom row
    lay["areas"]["strip"][0]["size"] = "s"
    lay["hidden"].append(lay["areas"]["r"].pop()["name"])  # linkedin
    assert client.put("/api/layout", json=lay).status_code == 200
    page = client.get("/").text
    strip = page.split('data-area="strip"')[1].split('data-area="xl"')[0]
    assert strip.index('data-o="needs" data-size="s"') < strip.index('data-o="quota"')
    # A hidden panel waits out of sight, so arranging can bring it back before a save.
    placed, tucked = page.split('data-area="hidden" hidden>')
    assert 'data-o="linkedin"' not in placed and 'data-o="linkedin"' in tucked
    assert client.put("/api/layout", json={"areas": {"l": "x"}}).status_code == 422
    client.delete("/api/layout")
    assert 'data-o="linkedin" data-size="m"' in client.get("/").text


def test_today_groups_tasks_by_status_and_keeps_what_was_done_today(client, conn):
    first = client.post("/api/tasks", json={"text": "Essay @today"}).json()["id"]
    assert 'class="s-group"' not in client.get("/").text  # one group needs no headings

    second = client.post("/api/tasks", json={"text": "Lab report"}).json()["id"]
    third = client.post("/api/tasks", json={"text": "Call grandma"}).json()["id"]
    client.put(f"/api/tasks/{second}/status", json={"status": "working"})
    client.put(f"/api/tasks/{third}/status", json={"status": "done"})

    page = client.get("/").text
    groups = re.findall(r'data-group="(\w+)"', page)
    rows = re.findall(r'data-id="(\d+)" data-status="(\w+)"', page)
    assert groups == ["working", "todo", "done"]
    assert rows == [(str(second), "working"), (str(first), "todo"), (str(third), "done")]
    assert 'aria-label="Working on it: change the status of Lab report"' in page
