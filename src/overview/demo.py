"""A demo: a config and a database of invented data, so the pages can be seen before any
source is set up. Every name, title and number here is made up, and the days follow the
clock, so the demo looks alive whenever it is made."""

from __future__ import annotations

import random
import sqlite3
from datetime import date, datetime, time, timedelta, tzinfo
from pathlib import Path

from overview import days, db, habits, projects, tasks
from overview.collectors import SPAN_STAMP, iso

CONFIG = """# Overview demo: invented data.
# Point OVERVIEW_CONFIG at your own config to start for real.

[[goals]]
name = "Olympiad finals"
date = "{finals}"

[[goals]]
name = "Atlas"
hours = 12
area = "work"

[[goals]]
name = "Practice"
hours = 5
area = "olympiad"
"""

PROJECTS = (
    # slug, name, area, share of project time, the window title's file
    ("atlas", "Atlas", "work", 0.36, "routes.py"),
    ("pocket-garden", "Pocket Garden", "personal", 0.22, "Garden.tsx"),
    ("chess-engine", "Chess engine", "personal", 0.14, "search.rs"),
    ("olympiad-prep", "Olympiad prep", "olympiad", 0.18, "dp_on_trees.cpp"),
    ("physics-lab", "Physics lab", "school", 0.10, "pendulum.ipynb"),
)
SITES = (
    # domain, group, minutes
    ("youtube.com", "entertainment", 25),
    ("docs.python.org", "learning", 15),
    ("mail.example.com", "communication", 12),
    ("news.example.org", "other", 8),
)
NEWS = (
    ("release", "uv", "uv 0.11.4"),
    ("release", "FastAPI", "0.170.2"),
    ("release", "Playwright", "v1.66.0"),
    ("release", "Agent CLI", "v2.3.1"),
    ("lab", "Model Lab Blog", "Smaller models that plan: what changed in our training mix"),
    ("lab", "Research Weekly", "Sparse attention at long context, measured on real tasks"),
    ("lab", "Research Weekly", "A year of open evaluation sets, and what broke them"),
    ("lab", "Paper Digest", "Teaching a model to say it does not know"),
    ("lab", "Model Lab Blog", "Tool use without a framework: three patterns that held up"),
    ("lab", "Paper Digest", "Distillation for code: when the student beats the teacher"),
    ("olympiad", "Olympiad News", "Registration for the national round opens in January"),
    ("olympiad", "Olympiad News", "Practice set 4: graphs and shortest paths"),
    ("tech", "Systems Digest", "SQLite as an application file format, ten years on"),
    ("tech", "Systems Digest", "Why your laptop fans spin up at idle"),
    ("tech", "Linux Notes", "A new scheduler lands for desktop latency"),
    ("tech", "Python Weekly", "Free-threaded Python in practice: a first report"),
    ("tech", "Linux Notes", "Wayland screen sharing finally just works"),
    ("world", "City Herald", "Tram line extension opens two months early"),
    ("world", "City Herald", "Library opens its makerspace to students on weekends"),
    ("world", "World Desk", "Climate summit ends with a deal on methane"),
    ("world", "World Desk", "Space agency picks the landing site for its lunar rover"),
    ("world", "City Herald", "Winter market returns to the old square"),
)
MAIL = (
    # account, sender, address, subject, hours ago, wants an answer, unread
    ("work", "Jana Kovářová", "jana@atlas.example", "Review of the routing change", 2, 1, 1),
    ("work", "Atlas CI", "ci@atlas.example", "Build passed on main", 3, 0, 1),
    ("personal", "Olympiad committee", "info@olympiad.example", "Your practice score", 5, 0, 1),
    ("personal", "Alex Novák", "alex@example.org", "Saturday climbing?", 9, 1, 0),
    ("work", "Petr Dvořák", "petr@atlas.example", "Standup notes", 20, 0, 0),
    ("personal", "Bookshop", "news@bookshop.example", "New in science fiction", 26, 0, 1),
)
LINKEDIN = (
    ("Your post was seen 214 times this week", 6),
    ("Eva Svobodová accepted your invitation", 30),
    ("3 new jobs for Python developer", 50),
)
SOURCES = ("activity", "ai_usage", "git", "plan_quota", "calendar", "mail", "news", "i4", "teams")


def _at(day: date, minute: int, tz: tzinfo | None) -> datetime:
    """A moment `minute` minutes after midnight of a day, in local time."""
    naive = datetime.combine(day, time()) + timedelta(minutes=minute)
    return naive.replace(tzinfo=tz) if tz is not None else naive.astimezone()


def _spans(conn, rng, ids, day: date, until: datetime, tz, scale: float) -> None:
    """A day at the computer: stretches on projects with a few sites in between."""
    minute = 8 * 60 + rng.randint(0, 90)
    weights = [share for *_, share, _ in PROJECTS]
    while minute < 23 * 60:
        start = _at(day, minute, tz)
        length = rng.randint(12, 55)
        end = start + timedelta(minutes=length)
        if end > until:
            break
        if rng.random() < 0.72:
            slug, name, _, _, file = rng.choices(PROJECTS, weights)[0]
            app, title, domain, group, project = "code", f"{name}: {file}", None, None, ids[slug]
        else:
            domain, group, cap = rng.choice(SITES)
            length = min(length, cap)
            end = start + timedelta(minutes=length)
            app, title, project = "chromium", domain, None
        conn.execute(
            "INSERT INTO activity_spans (start_at, end_at, day, seconds, app, title, url, domain,"
            " project_id, matched_by, time_group) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                start.strftime(SPAN_STAMP),
                end.strftime(SPAN_STAMP),
                start.astimezone(tz).date().isoformat(),
                60.0 * length,
                app,
                title,
                f"https://{domain}/" if domain else None,
                domain,
                project,
                "demo" if project else None,
                group,
            ),
        )
        minute += length + int(rng.randint(2, 40) / scale)


def fill(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None, seed: int = 7) -> None:
    """Fill an empty, migrated database with invented data around `now`."""
    rng = random.Random(seed)
    today = days.lived_day(now, tz)
    ids = {
        slug: projects.add_project(conn, slug=slug, name=name, area=area)
        for slug, name, area, _, _ in PROJECTS
    }

    for back in range(20, -1, -1):
        day = today - timedelta(days=back)
        until = now if back == 0 else _at(day + timedelta(days=1), 2 * 60, tz)
        _spans(conn, rng, ids, day, until, tz, 0.6 if day.weekday() >= 5 else 1.0)

    for back in range(60, -1, -1):
        day = today - timedelta(days=back)
        for agent, account, model, base in (
            ("claude", "A", "claude-sonnet", 9.0),
            ("codex", "default", "gpt-codex", 4.0),
            ("opencode", "default", "open-model", 0.4),
        ):
            if rng.random() < 0.15:
                continue
            slug = rng.choice(PROJECTS)[0]
            scale = rng.uniform(0.3, 1.6) * (0.4 if back == 0 else 1)
            fresh = int(1_200_000 * base * scale)
            conn.execute(
                "INSERT INTO ai_usage_daily (day, agent, account, project_key, project_id, model,"
                " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    day.isoformat(),
                    agent,
                    account,
                    slug,
                    ids[slug],
                    model,
                    fresh // 3,
                    fresh // 12,
                    fresh * 9,
                    fresh // 2,
                    round(base * scale, 2),
                ),
            )

    for back in range(364, -1, -1):
        day = today - timedelta(days=back)
        busy = 0.25 + 0.6 * (1 - back / 365)
        if rng.random() > busy:
            continue
        for _ in range(rng.randint(1, 3 + int(6 * busy))):
            slug = rng.choice(PROJECTS)[0]
            moment = _at(day, rng.randint(9 * 60, 22 * 60), tz)
            if moment > now:
                continue
            conn.execute(
                "INSERT INTO git_commits (repo, sha, project_id, day, authored_at, files,"
                " insertions, deletions) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    f"/demo/{slug}",
                    f"{rng.getrandbits(160):040x}",
                    ids[slug],
                    moment.astimezone(tz).date().isoformat(),
                    iso(moment),
                    rng.randint(1, 6),
                    rng.randint(3, 120),
                    rng.randint(0, 60),
                ),
            )

    read = iso(now - timedelta(minutes=4))
    for provider, account, window, minutes, used, resets in (
        ("claude", "A", "session", 300, 34.0, timedelta(hours=2, minutes=10)),
        ("claude", "A", "weekly", 10080, 58.0, timedelta(days=3, hours=5)),
        ("codex", "default", "session", 300, 12.0, timedelta(hours=4)),
        ("codex", "default", "weekly", 10080, 41.0, timedelta(days=5)),
    ):
        conn.execute(
            "INSERT INTO quota_periods VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (provider, account, window, iso(now + resets), minutes, used, read, read),
        )

    for title, due, project in (
        ("Answer Jana about the routing change", today, "atlas"),
        ("Write the lab report", today + timedelta(days=2), "physics-lab"),
        ("Solve two tree DP problems", today, "olympiad-prep"),
        ("Plant list sync between devices", None, "pocket-garden"),
        ("Opening book for the engine", None, "chess-engine"),
    ):
        tasks.add(conn, title, now - timedelta(days=2), due=due, project=project)
    tasks.add(conn, "Stretch for ten minutes", now - timedelta(hours=1), repeat="daily")

    start = today - timedelta(days=23)
    habits.start_challenge(conn, "90-day challenge", start)
    habits.add(
        conn,
        "No scrolling",
        kind="avoid",
        challenge="90-day challenge",
        watches=("youtube.com",),
        limit_minutes=60,
    )
    habits.add(conn, "Read 20 pages", challenge="90-day challenge")
    for habit in habits.habits(conn):
        for back in range(23, 0, -1):
            kept = not (habit.name == "No scrolling" and back in (9, 15))
            habits.answer(conn, habit, today - timedelta(days=back), kept, now, today)

    for key, (start_min, length, title, place) in enumerate(
        ((10 * 60, 60, "Atlas planning", "Room 2"), (17 * 60 + 30, 90, "Climbing", None))
    ):
        begin = _at(today, start_min, tz)
        conn.execute(
            "INSERT INTO calendar_events VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (
                f"demo{key}",
                f"demo{key}",
                today.isoformat(),
                today.isoformat(),
                iso(begin),
                iso(begin + timedelta(minutes=length)),
                title,
                place,
            ),
        )

    for key, (kind, source, subject, topic, offset, value) in enumerate(
        (
            ("test", "i4", "Mathematics", "Sequences and series", 6, None),
            ("test", "i4", "Physics", "Oscillations", 11, None),
            ("grade", "i4", "Chemistry", "Redox reactions", -1, "1"),
            ("assignment", "teams", "Physics", "Lab report: the pendulum", 2, None),
        )
    ):
        conn.execute(
            "INSERT INTO school_items VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"demo{key}",
                source,
                kind,
                subject,
                topic,
                (today + timedelta(days=offset)).isoformat(),
                value,
                iso(now - timedelta(hours=3)),
            ),
        )

    rows = [
        (account, sender, address, subject, hours, answer, unread, 0)
        for account, sender, address, subject, hours, answer, unread in MAIL
    ] + [
        ("personal", "LinkedIn", "notifications@linkedin.com", subject, hours, 0, 1, 1)
        for subject, hours in LINKEDIN
    ]
    for key, (account, sender, address, subject, hours, answer, unread, bulk) in enumerate(rows):
        conn.execute(
            "INSERT INTO mail_messages (message_key, account, received_at, sender,"
            " sender_address, subject, to_me, from_me, bulk, unread, answered, flagged, tab)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 0, 0, ?)",
            (
                f"demo{key}",
                account,
                iso(now - timedelta(hours=hours)),
                sender,
                address,
                subject,
                answer,
                bulk,
                unread,
                "updates" if bulk else "primary",
            ),
        )

    for key, (kind, feed, title) in enumerate(NEWS):
        published = now - timedelta(hours=1 + key * 3 + rng.randint(0, 2))
        conn.execute(
            "INSERT INTO news_items VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                f"demo{key}",
                feed,
                kind,
                title,
                "https://example.org/",
                iso(published),
                iso(published + timedelta(minutes=20)),
            ),
        )

    for source in SOURCES:
        conn.execute(
            "INSERT INTO collector_runs (source, started_at, finished_at, ok, rows_read)"
            " VALUES (?, ?, ?, 1, 1)",
            (source, iso(now - timedelta(minutes=3)), iso(now - timedelta(minutes=2))),
        )


def make(folder: Path, now: datetime, tz: tzinfo | None = None) -> tuple[Path, Path]:
    """Write a demo config and database into an empty or new folder.

    Returns (config path, data folder)."""
    if folder.exists() and any(folder.iterdir()):
        raise FileExistsError(f"{folder} is not empty; the demo goes into a new folder")
    data = folder / "data"
    data.mkdir(parents=True)
    config = folder / "config.toml"
    finals = days.lived_day(now, tz) + timedelta(days=150)
    config.write_text(CONFIG.format(finals=finals.isoformat()), encoding="utf-8")
    conn = db.connect(data / "overview.sqlite")
    try:
        db.migrate(conn)
        fill(conn, now, tz)
    finally:
        conn.close()
    return config, data
