from dataclasses import replace
from datetime import timedelta

import pytest

from overview.collectors import NotSetUp, iso, news, web
from overview.config import Config, ConfigError, Feed, parse_config

RELEASES = "https://example.org/releases.atom"
LAB = "https://example.org/lab.rss"


def atom(*entries: tuple[str, str, str]) -> bytes:
    """An Atom feed of (id, title, updated) entries."""
    body = "".join(
        f"<entry><id>{i}</id><title>{t}</title><updated>{u}</updated>"
        f'<link href="https://example.org/{i}"/></entry>'
        for i, t, u in entries
    )
    return (
        '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">'
        f"<title>Releases</title>{body}</feed>"
    ).encode()


def rss(*items: tuple[str, str | None]) -> bytes:
    """An RSS feed of (title, pubDate or None) items."""
    body = "".join(
        f"<item><title>{t}</title><link>https://example.org/{n}</link>"
        + (f"<pubDate>{d}</pubDate>" if d else "")
        + "</item>"
        for n, (t, d) in enumerate(items)
    )
    channel = f"<channel><title>Lab</title>{body}</channel>"
    return f'<?xml version="1.0"?><rss version="2.0">{channel}</rss>'.encode()


@pytest.fixture
def cfg(tmp_path):
    return Config(
        data_dir=tmp_path,
        feeds=(Feed("Tool", RELEASES, "release"), Feed("Lab", LAB, "lab")),
    )


@pytest.fixture
def pages(now):
    two_hours = iso(now - timedelta(hours=2))
    return {
        RELEASES: atom(
            ("r1", "v2.1.337", two_hours),
            ("r2", "rust-v0.176.0-alpha.17", two_hours),
            ("r4", "mobile-ios-build/testflight/3.0.0/7197604e", two_hours),
            ("r5", "Release notes", two_hours),
            ("r3", "v2.0.0", iso(now - timedelta(days=20))),
        ),
        LAB: rss(("A new model", "Fri, 04 Dec 2026 09:00:00 GMT"), ("Undated post", None)),
    }


def fetcher(pages):
    def fetch(url):
        if url not in pages:
            raise web.FetchError("example.org: HTTP 404")
        return pages[url]

    return fetch


def items(conn):
    return [
        tuple(row)
        for row in conn.execute(
            "SELECT feed, kind, title, published_at FROM news_items ORDER BY feed, title"
        )
    ]


def test_collect_keeps_recent_items_without_pre_releases_and_is_idempotent(conn, cfg, pages, now):
    stats = news.collect(conn, cfg, now, fetch=fetcher(pages))
    assert items(conn) == [
        ("Lab", "lab", "A new model", "2026-12-04T09:00:00Z"),
        ("Lab", "lab", "Undated post", None),
        ("Tool", "release", "v2.1.337", iso(now - timedelta(hours=2))),
    ]
    assert (stats.rows_read, stats.rows_changed) == (3, 3)
    again = news.collect(conn, cfg, now, fetch=fetcher(pages))
    assert (again.rows_read, again.rows_changed) == (3, 0)


def test_one_failing_feed_is_noted_and_all_failing_fails_the_run(conn, cfg, pages, now):
    stats = news.collect(conn, cfg, now, fetch=fetcher({LAB: pages[LAB]}))
    assert stats.notes == ["Tool: example.org: HTTP 404"]
    assert len(items(conn)) == 2
    with pytest.raises(news.NewsError, match="no feed could be read"):
        news.collect(conn, cfg, now, fetch=fetcher({}))
    ok = [row[0] for row in conn.execute("SELECT ok FROM collector_runs ORDER BY id")]
    assert ok == [1, 0]


def test_a_feed_dropped_from_the_config_takes_its_items_along(conn, cfg, pages, now):
    news.collect(conn, cfg, now, fetch=fetcher(pages))
    news.collect(conn, replace(cfg, feeds=cfg.feeds[1:]), now, fetch=fetcher(pages))
    assert {row[0] for row in items(conn)} == {"Lab"}


def test_a_feed_dropped_while_every_feed_fails_leaves_the_table_too(conn, cfg, pages, now):
    news.collect(conn, cfg, now, fetch=fetcher(pages))
    with pytest.raises(news.NewsError):
        news.collect(conn, replace(cfg, feeds=cfg.feeds[1:]), now, fetch=fetcher({}))
    assert {row[0] for row in items(conn)} == {"Lab"}


def test_items_older_than_two_weeks_leave(conn, cfg, pages, now):
    news.collect(conn, cfg, now, fetch=fetcher(pages))
    later = now + timedelta(days=15)
    # Dated items leave by their date; an undated one stays while its feed lists it.
    news.collect(conn, cfg, later, fetch=fetcher(pages))
    assert items(conn) == [("Lab", "lab", "Undated post", None)]
    moved_on = {**pages, LAB: rss(("A new model", "Fri, 04 Dec 2026 09:00:00 GMT"))}
    news.collect(conn, cfg, later, fetch=fetcher(moved_on))
    assert items(conn) == []
    assert conn.execute("SELECT count(*) FROM raw_events WHERE source = 'news'").fetchone()[0] == 0


def test_no_feeds_means_not_set_up_and_no_run_is_recorded(conn, tmp_path, now):
    with pytest.raises(NotSetUp):
        news.collect(conn, Config(data_dir=tmp_path), now, fetch=fetcher({}))
    assert conn.execute("SELECT count(*) FROM collector_runs").fetchone()[0] == 0


def test_a_page_that_is_not_a_feed_is_an_error():
    with pytest.raises(news.NewsError, match="not a feed"):
        news.parse(b"<html><body>Sign in</body></html>")


def test_headlines_put_releases_on_one_line_then_the_rarest_kinds(conn, tmp_path, now):
    fresh = iso(now - timedelta(hours=3))
    feeds = {
        "Hyprland": (RELEASES + "1", "release", [("h1", "v0.57.2", fresh)]),
        "T3 Code": (RELEASES + "2", "release", [("t1", "T3 Code v0.2.0", fresh)]),
        "HN": (LAB + "1", "tech", [("n1", "A tech story", fresh)]),
        "OpenAI": (
            LAB + "2",
            "lab",
            [
                ("o1", "Older lab post", iso(now - timedelta(hours=5))),
                ("o2", "Newest lab post", fresh),
            ],
        ),
        "IOAI": (LAB + "3", "olympiad", [("i1", "IOAI 2027 dates " + "x" * 100, fresh)]),
        "Stale": (LAB + "4", "lab", [("s1", "Two days old", iso(now - timedelta(days=2)))]),
        "DeepMind": (LAB + "5", "lab", [("d1", "Second lab", iso(now - timedelta(hours=4)))]),
    }
    cfg = Config(
        data_dir=tmp_path,
        feeds=tuple(Feed(name, url, kind) for name, (url, kind, _) in feeds.items()),
    )
    pages = {url: atom(*entries) for url, _, entries in feeds.values()}
    news.collect(conn, cfg, now, fetch=fetcher(pages))
    lines = news.headlines(conn, now)
    assert lines[0] in (
        "Releases: Hyprland v0.57.2, T3 Code v0.2.0",
        "Releases: T3 Code v0.2.0, Hyprland v0.57.2",
    )
    assert lines[1].startswith("IOAI: IOAI 2027 dates xx") and lines[1].endswith("…")
    assert len(lines[1]) == len("IOAI: ") + news.TITLE_MAX
    # The kinds take turns: the second lab item waits until every kind had one.
    assert lines[2:] == ["OpenAI: Newest lab post", "HN: A tech story", "DeepMind: Second lab"]
    assert news.headlines(conn, now, limit=2) == lines[:2]
    assert news.headlines(conn, now + timedelta(days=3)) == []


def test_config_reads_feeds_and_names_a_bad_one(tmp_path):
    good = {"feeds": [{"name": "Lab", "url": LAB, "kind": "lab"}]}
    assert parse_config(good, tmp_path).feeds == (Feed("Lab", LAB, "lab"),)
    with pytest.raises(ConfigError, match=r"feeds\[0\]\.kind"):
        parse_config({"feeds": [{"name": "Lab", "url": LAB, "kind": "blog"}]}, tmp_path)
    with pytest.raises(ConfigError, match=r"feeds\[0\]\.url"):
        parse_config(
            {"feeds": [{"name": "Lab", "url": "file:///etc/passwd", "kind": "lab"}]}, tmp_path
        )
    with pytest.raises(ConfigError, match="unique"):
        parse_config({"feeds": [good["feeds"][0], good["feeds"][0]]}, tmp_path)
    with pytest.raises(ConfigError, match="feeds must be a list of tables"):
        parse_config({"feeds": [LAB]}, tmp_path)


def test_a_gzip_body_is_unpacked_with_the_same_size_cap():
    import gzip

    feed = rss(("A new model", None))
    assert web.unpack(gzip.compress(feed), "gzip", "example.org") == feed
    assert web.unpack(gzip.compress(feed), "", "example.org") == feed
    assert web.unpack(feed, "", "example.org") == feed
    bomb = gzip.compress(b" " * (web.MAX_BYTES + 10))
    with pytest.raises(web.FetchError, match="larger than"):
        web.unpack(bomb, "gzip", "example.org")
    with pytest.raises(web.FetchError, match="broken gzip"):
        web.unpack(b"\x1f\x8bnot gzip", "gzip", "calendar")


def test_recent_takes_the_newest_of_a_kind_a_few_per_feed(conn, now):
    def item(key, feed, kind, hours):
        conn.execute(
            "INSERT INTO news_items (item_key, feed, kind, title, link, published_at,"
            " first_seen_at) VALUES (?, ?, ?, ?, NULL, ?, ?)",
            (key, feed, kind, key, iso(now - timedelta(hours=hours)), iso(now)),
        )

    for n in range(5):
        item(f"busy{n}", "Busy", "world", n)
    item("quiet", "Quiet", "world", 30)
    item("other", "Lab", "lab", 0)
    got = [r["title"] for r in news.recent(conn, "world", limit=10, per_feed=2)]
    assert got == ["busy0", "busy1", "quiet"]
    assert [r["title"] for r in news.recent(conn, "world", limit=1, per_feed=2)] == ["busy0"]
