"""What each Overview page shows, as plain data: the templates only lay it out.

Every builder takes a database connection, the moment to show ("now") and a time zone
(None: the system's), so a page can be built for any moment in tests. Positions on a day
line are minutes after the lived day's start at 04:00. Text from outside (news titles,
mail subjects, window data) stays plain text here; the templates escape it.
"""

from __future__ import annotations

import shlex
import sqlite3
import statistics
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path, PurePosixPath

from overview import daily, days, habits, layout, me, plan, reports, rules, school, tasks
from overview.collectors import SPAN_STAMP, ical, iso, mail, news, vault
from overview.config import Goal
from overview.daily import duration

AREAS = ("work", "school", "personal", "olympiad", "other")
AREA_NAMES = {
    "work": "Work",
    "school": "School",
    "personal": "Personal",
    "olympiad": "Olympiad",
    "other": "Other projects",
    "outside": "Outside projects",
}
DAY_MINUTES = 24 * 60
# Closing the day opens at 18:00, this many minutes into a lived day.
CLOSE_AT = (18 - days.ROLLOVER_HOUR) * 60
# Pieces of time on one project this close together draw as one stretch.
JOIN_MINUTES = 2.0
WEEK = 7
MONTH = 30
# A plan window this full is worth a look; a week that resets within a day below the
# second number leaves quota unused.
QUOTA_FULL = 90.0
QUOTA_HOT = 85.0
QUOTA_UNUSED = 95.0
SOON = timedelta(days=1)
SCHOOL_AHEAD = timedelta(days=14)
ASSIGNMENT_BEHIND = timedelta(days=7)
LINK_SCHEMES = ("https://", "http://")
TASKS_SHOWN = 12
DONE_SHOWN = 5
NEWS_SHOWN = 5
NEWS_BAND = 14
MAIL_SHOWN = 40
LINKEDIN_SHOWN = 30
PANEL_ROWS = 8
ROWS_SHOWN = 10
NOT_COUNTED = "Not counted: Antigravity keeps no token figures."
# A LinkedIn mail's kind, by the start of the address it came from.
LINKEDIN_KINDS = (
    ("invitations", "Invitation"),
    ("messages", "Message"),
    ("messaging", "Message"),
    ("inmail", "Message"),
    ("jobs", "Jobs"),
    ("jobalerts", "Jobs"),
)
LINKEDIN = (
    "(lower(sender_address) LIKE '%@linkedin.com' OR lower(sender_address) LIKE '%.linkedin.com')"
)
# Projects that moved are ordered by time at the keyboard plus the agents' work, a dollar
# of API-price tokens counting like this many seconds.
DOLLAR_SECONDS = 60
# The commit grid draws a year of weeks as GitHub does, a phone the last half of it; a usual
# day is read from the four weeks before today.
GRID_WEEKS = 53
PHONE_WEEKS = 26
USUAL_DAYS = 28


# --- Small formats -------------------------------------------------------------------------


def area_of(value: str | None) -> str:
    """A project area that has a colour; anything else draws as time outside projects."""
    return value if value in AREAS else "outside"


def money(usd: float) -> str:
    return f"${usd:,.2f}"


def tokens(count: float) -> str:
    return f"{count / 1_000_000:.2f}M"


def percent(value: float) -> str:
    return f"{value:.0f}%"


def day_word(day: date, today: date) -> str:
    """ "today", "tomorrow", "yesterday", "Thu" within the coming week, else "Thu 10 Dec"."""
    gap = (day - today).days
    if -1 <= gap <= 1:
        return ("yesterday", "today", "tomorrow")[gap + 1]
    if 1 < gap < WEEK:
        return day.strftime("%a")
    return days.fmt(day, "%a %-d %b")


def long_day(day: date) -> str:
    return f"{day:%A} {day.day} {day:%B}"


def safe_link(url: str | None) -> str | None:
    """A feed's link only when it is a web address: a feed can say `javascript:`."""
    return url if url and url.lower().startswith(LINK_SCHEMES) else None


def words(text: str, names: Iterable[str] = ()) -> list[dict]:
    """A sentence as words; the ones with digits roll like counters on the page.

    A counter's trailing punctuation stays outside it, and the words of `names`
    (a goal called "IOAI 2027") are plain text, not figures.
    """
    plain = {w for name in names for w in name.split()}
    out = []
    for w in text.split():
        core = w.rstrip(",.;:")
        if core.rstrip("%") and any(c.isdigit() for c in core) and core not in plain:
            out.append({"text": core, "num": True, "tail": w[len(core) :]})
        else:
            out.append({"text": w, "num": False, "tail": ""})
    return out


def _stamp(text: str) -> datetime:
    return datetime.strptime(text, SPAN_STAMP).replace(tzinfo=UTC)


def _local(moment: datetime, tz: tzinfo | None, fmt: str) -> str:
    return days.fmt(moment.astimezone(tz), fmt)


def _span_range(first: date, after: date, tz: tzinfo | None) -> tuple[str, str]:
    """The activity_spans start times from `first` 04:00 up to `after` 04:00."""
    return (
        days.day_start(first, tz).strftime(SPAN_STAMP),
        days.day_start(after, tz).strftime(SPAN_STAMP),
    )


def _project_areas(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """Project slug to (name, area)."""
    return {
        r["slug"]: (r["name"], r["area"])
        for r in conn.execute("SELECT slug, name, area FROM projects")
    }


# --- The day line --------------------------------------------------------------------------


def day_line(conn: sqlite3.Connection, day: date, now: datetime, tz: tzinfo | None = None) -> dict:
    """The lived day as stretches of time per project, with the legend's totals per area.

    `now` and the evening close are only on the line while the day is running.
    """
    start = days.day_start(day, tz)
    stretches: list[dict] = []
    by_area: dict[str, float] = defaultdict(float)
    for row in conn.execute(
        "SELECT s.start_at, s.end_at, s.seconds, p.slug, p.name, p.area FROM activity_spans s"
        " LEFT JOIN projects p ON p.id = s.project_id"
        " WHERE s.start_at >= ? AND s.start_at < ? ORDER BY s.start_at",
        _span_range(day, day + timedelta(days=1), tz),
    ):
        key = row["slug"] or "outside"
        area = area_of(row["area"]) if row["slug"] else "outside"
        by_area[area] += row["seconds"]
        begin = (_stamp(row["start_at"]) - start).total_seconds() / 60
        finish = min(DAY_MINUTES, (_stamp(row["end_at"]) - start).total_seconds() / 60)
        last = stretches[-1] if stretches else None
        if last and last["key"] == key and begin - last["end"] <= JOIN_MINUTES:
            last["end"] = max(last["end"], finish)
            continue
        label = row["name"] or "outside projects"
        stretches.append({"key": key, "label": label, "area": area, "start": begin, "end": finish})
    for s in stretches:
        s["from"] = _local(start + timedelta(minutes=s["start"]), tz, "%H:%M")
        s["to"] = _local(start + timedelta(minutes=s["end"]), tz, "%H:%M")
        s["minutes"] = max(1, round(s["end"] - s["start"]))
        s["length"] = duration(60 * s["minutes"])
        s["start"], s["end"] = round(s["start"], 1), round(s["end"], 1)
    elapsed = (now - start).total_seconds() / 60
    running = 0 <= elapsed < DAY_MINUTES
    order = (*AREAS, "outside")
    return {
        "segments": stretches,
        "now": round(elapsed, 1) if running else None,
        "now_label": _local(now, tz, "%H:%M"),
        "close_at": CLOSE_AT if running else None,
        "legend": [
            {"area": a, "label": AREA_NAMES[a], "time": duration(by_area[a])}
            for a in order
            if by_area.get(a)
        ],
        "latest": stretches[-1] if stretches else None,
    }


# --- Today ---------------------------------------------------------------------------------


def _headline(conn: sqlite3.Connection, day: date, tz: tzinfo | None) -> dict:
    now_n = daily.numbers(conn, day, tz)
    before = daily.numbers(conn, day - timedelta(days=1), tz).ai_cost_usd
    cost = now_n.ai_cost_usd
    if cost:
        sentence = f"{money(cost)} of AI at API prices so far today"
    else:
        sentence = "No AI used yet today"
    sentence += f", yesterday came to {money(before)}." if before else "."
    sub = [
        {"text": duration(now_n.active_seconds), "num": True},
        {"text": " at the computer, ", "num": False},
        {"text": duration(now_n.project_seconds), "num": True},
        {"text": " of it on projects. ", "num": False},
        {"text": str(now_n.commits), "num": True},
        {"text": " commit." if now_n.commits == 1 else " commits.", "num": False},
    ]
    if not now_n.active_seconds:
        sub = [{"text": "Nothing at the computer yet today. ", "num": False}, *sub[4:]]
    return {"words": words(sentence), "sub": sub, "cost": cost}


def _plan_name(provider: str, account: str) -> str:
    name = provider.capitalize()
    return name if account == "default" else f"{name} {account}"


def _window_word(window: str) -> str:
    if window == "weekly":
        return "week"
    if window.startswith("weekly "):
        return f"{window.removeprefix('weekly ')} week"
    return window


def _resets(row: dict) -> datetime | None:
    if not row["resets_at"]:
        return None
    return datetime.strptime(row["resets_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def quota_alerts(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> list[dict]:
    """Plans that want a look: nearly full, or a week about to end with quota left.

    Each: key (one per account, window, reset and state), name, state ("full" or "unused"),
    used percent, and when it resets in words.
    """
    alerts = []
    for row in reports.quota_status(conn, iso(now)):
        resets = _resets(row)
        if resets is None:
            continue
        used = row["used_percent"]
        ending = row["window_name"] != "session" and resets - now <= SOON
        if ending and used < QUOTA_UNUSED:
            state = "unused"
        elif used >= QUOTA_FULL:
            state = "full"
        else:
            continue
        where = (row["provider"], row["account"], row["window_name"], row["resets_at"], state)
        name = f"{_plan_name(row['provider'], row['account'])} {_window_word(row['window_name'])}"
        alerts.append(
            {
                "key": "|".join(where),
                "name": name,
                "window": row["window_name"],
                "state": state,
                "used": used,
                "when": f"resets {_local(resets, tz, '%a %H:%M')}",
            }
        )
    return alerts


def needs(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> list[dict]:
    """What wants an action: school dates, mail to answer, new grades, handoffs, plan quota.

    Each item: kind, area (its colour), title, when, whether `when` is pressing (marked),
    and an order: days until it is due, overdue first.
    """
    today = days.lived_day(now, tz)
    items: list[dict] = []
    for kind, label, behind in (
        ("test", "Test", timedelta(0)),
        ("assignment", "Assignment", ASSIGNMENT_BEHIND),
    ):
        for r in conn.execute(
            "SELECT subject, topic, day FROM school_items WHERE kind = ? AND day >= ?"
            " AND day <= ? ORDER BY day, subject",
            (kind, (today - behind).isoformat(), (today + SCHOOL_AHEAD).isoformat()),
        ):
            due = date.fromisoformat(r["day"])
            gap = (due - today).days
            title = f"{r['subject']}: {r['topic']}" if r["topic"] else r["subject"]
            items.append(
                {
                    "kind": label,
                    "area": "school",
                    "title": title,
                    "when": school.when(due, today),
                    "marked": gap <= 3,
                    "order": gap,
                }
            )
    for r in mail.waiting(conn, now):
        got = datetime.fromisoformat(r["received_at"].replace("Z", "+00:00"))
        items.append(
            {
                "kind": f"Mail · {r['account']}",
                "area": area_of(r["account"]),
                "title": f"{r['sender']}: {r['subject']}",
                "link": r["link"],
                "when": f"since {day_word(days.lived_day(got, tz), today)}",
                "marked": bool(r["flagged"]),
                "order": 0.5,
            }
        )
    for r in school.new_grades(conn, now):
        title = f"{r['subject']} {r['value']}" + (f": {r['topic']}" if r["topic"] else "")
        items.append(
            {
                "kind": "Grade",
                "area": "school",
                "title": title,
                "when": "new",
                "marked": False,
                "order": 0.2,
            }
        )
    for h in vault.handoffs(conn):
        items.append(
            {
                "kind": f"Handoff · {h['by']}",
                "area": "outside",
                "title": h["what"],
                "when": days.fmt(h["day"], "%-d %b"),
                "marked": False,
                "order": 1,
            }
        )
    for a in quota_alerts(conn, now, tz):
        full = a["state"] == "full"
        items.append(
            {
                "kind": "Plan quota",
                "area": "outside",
                "title": f"{a['name']} at" if full else f"{a['name']}:",
                "value": percent(a["used"]) if full else f"{percent(100 - a['used'])} unused",
                "when": a["when"],
                "marked": True,
                "order": 0,
            }
        )
    items.sort(key=lambda i: i["order"])
    return items


def _time_by_project(
    conn: sqlite3.Connection, first: date, after: date, tz: tzinfo | None
) -> dict[str, float]:
    """Active seconds per project slug ("outside" for none) in lived days [first, after)."""
    return {
        (r["slug"] or "outside"): r["seconds"]
        for r in reports.time_by_project(conn, _span_range(first, after, tz))
    }


def _usage_key(row: sqlite3.Row) -> str:
    return row["slug"] or row["label"]


def _price_note(row: sqlite3.Row) -> str | None:
    """Whether a usage row's price is whole: a model without a list price adds nothing."""
    if row["priced"]:
        return None
    return "partly priced" if row["cost_usd"] else "no price"


def _usage_label(row: sqlite3.Row) -> tuple[str, str | None]:
    """A usage row's name and remark: a folder with no project is named by its last part."""
    label = row["label"]
    if row["slug"]:
        return label, None
    if label.startswith("? "):
        return PurePosixPath(label[2:]).name or label, "no project yet"
    return label, None


def ledger(conn: sqlite3.Connection, day: date, tz: tzinfo | None = None) -> dict:
    """Today's account per project: active time, fresh tokens, API price, and the week."""
    after = day + timedelta(days=1)
    week_start = day - timedelta(days=WEEK - 1)
    first, last = week_start.isoformat(), day.isoformat()
    today_ai = {_usage_key(r): r for r in reports.usage_by_project(conn, last, last)}
    week_ai = {_usage_key(r): r for r in reports.usage_by_project(conn, first, last)}
    today_time = _time_by_project(conn, day, after, tz)
    week_time = _time_by_project(conn, week_start, after, tz)
    projects = _project_areas(conn)
    week_total = sum(r["cost_usd"] or 0 for r in week_ai.values())
    top = max(week_ai, key=lambda k: week_ai[k]["cost_usd"] or 0, default=None)

    def cost_of(key: str) -> float:
        return (today_ai[key]["cost_usd"] or 0) if key in today_ai else 0.0

    keys = [k for k in today_ai if cost_of(k) > 0 or (today_ai[k]["fresh_tokens"] or 0) > 0]
    keys += [k for k in today_time if k not in keys and k != "outside"]
    keys.sort(key=lambda k: (-cost_of(k), -today_time.get(k, 0)))
    if today_time.get("outside"):
        keys.append("outside")

    rows = []
    for key in keys:
        ai, week = today_ai.get(key), week_ai.get(key)
        if key == "outside":
            label, area, remark = "Outside projects", "outside", None
        elif ai is not None:
            label, remark = _usage_label(ai)
            area = area_of(ai["area"]) if ai["slug"] else "outside"
        else:
            name, area_value = projects.get(key, (key, None))
            label, area, remark = name, area_of(area_value), None
        if key == top and week is not None and len(week_ai) > 1 and remark is None:
            remark = "most this week"
        seconds, week_seconds = today_time.get(key, 0.0), week_time.get(key, 0.0)
        cost = (ai["cost_usd"] or 0) if ai else 0.0
        week_cost = (week["cost_usd"] or 0) if week else 0.0
        rows.append(
            {
                "key": key if (ai is None or ai["slug"] or key == "outside") else "unassigned",
                "label": label,
                "area": area,
                "plain": key == "outside",
                "active": duration(seconds) if seconds else None,
                "active_week": duration(week_seconds) if week_seconds else None,
                "tokens": tokens(ai["fresh_tokens"]) if ai and ai["fresh_tokens"] else None,
                "cost": money(cost) if ai else None,
                "cost_day": money(week_cost / WEEK) if week else None,
                "week": money(week_cost) if week else None,
                "share": round(100 * week_cost / week_total, 1) if week and week_total else 0,
                "remark": remark,
                # What the table's sort arrows order by; None sorts last either way.
                "sort": {
                    "active": round(seconds) or None,
                    "tokens": (ai["fresh_tokens"] or None) if ai else None,
                    "cost": round(cost, 4) or None,
                    "week": round(week_cost, 4) or None,
                },
            }
        )
    by_day = reports.usage_by_day(conn, first, last)
    peak = max(by_day, key=lambda r: r["cost_usd"] or 0, default=None)
    if peak is None or not peak["cost_usd"]:
        foot = None
    elif peak["label"] == day.isoformat():
        foot = f"Today is the most of the last {WEEK} days so far."
    else:
        weekday = date.fromisoformat(peak["label"]).strftime("%A")
        foot = f"The last {WEEK} days peaked on {weekday} at {money(peak['cost_usd'])}."
    all_seconds = sum(today_time.values())
    return {
        "rows": rows,
        "total": {
            "active": duration(all_seconds) if all_seconds else None,
            "tokens": tokens(sum(r["fresh_tokens"] or 0 for r in today_ai.values())),
            "cost": money(sum(r["cost_usd"] or 0 for r in today_ai.values())),
            "week": money(week_total),
        },
        "foot": foot,
    }


def _due_word(due: date | None, today: date) -> str:
    """When a task is due; one more than a day late says since when, not only in red."""
    if due is None:
        return "someday"
    if (today - due).days > 1:
        return f"since {days.fmt(due, '%a %-d %b')}"
    return day_word(due, today)


def task_rows(conn: sqlite3.Connection, today: date) -> dict:
    """Open tasks, most urgent first, as many as fit, how many more there are, and the
    last ones done today."""
    projects = _project_areas(conn)

    def row(t: dict) -> dict:
        due = date.fromisoformat(t["due_day"]) if t["due_day"] else None
        project = t["project"]
        return {
            "id": t["id"],
            "title": t["title"],
            "project": project,
            "area": area_of(projects[project][1]) if project in projects else None,
            "when": t.get("when"),
            "due": "" if t["status"] == "done" else _due_word(due, today),
            "repeat": t["repeat"],
            "status": t["status"],
        }

    rows = [row(t) for t in tasks.open_tasks(conn, today)]
    done = [row(t) for t in tasks.done_on(conn, today)][-DONE_SHOWN:]
    return {"rows": rows[:TASKS_SHOWN], "more": max(0, len(rows) - TASKS_SHOWN), "done": done}


def habit_rows(conn: sqlite3.Connection, today: date, tz: tzinfo | None = None) -> list[dict]:
    """Today's habits with the challenge's days as a ruler: kept, broken, missed, open or
    still to come."""
    out = []
    for item in habits.report(conn, today, tz):
        state = item.state(today)
        if state is None:
            continue
        first = item.habit.first_day
        length = item.total_days or len(item.states)
        states = {s.day: s for s in item.states}
        ticks = [
            states[d].status if (d := first + timedelta(days=i)) in states else "future"
            for i in range(length)
        ]
        yesterday = item.state(today - timedelta(days=1))
        out.append(
            {
                "id": item.habit.id,
                "name": item.habit.name,
                "challenge": item.habit.challenge,
                "day_number": item.day_number,
                "total": item.total_days,
                "today": today.isoformat(),
                "yesterday": (today - timedelta(days=1)).isoformat(),
                "status": state.status,
                "by": state.by,
                "minutes": round(state.minutes),
                "watches": bool(item.habit.watches),
                "yesterday_missed": yesterday is not None and yesterday.status == "missed",
                "streak": item.streak,
                "best": item.best,
                "ticks": ticks,
                "today_index": (today - first).days,
                "first": first.isoformat(),
                "first_label": days.fmt(first, "%a %-d %b"),
                "last_label": days.fmt(first + timedelta(days=length - 1), "%a %-d %b"),
            }
        )
    return out


def quota_rows(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> list[dict]:
    """Each plan's week: used share, when it resets, and the other windows as a note."""
    plans: dict[tuple[str, str], dict] = {}
    for row in reports.quota_status(conn, iso(now)):
        plan = plans.setdefault(
            (row["provider"], row["account"]),
            {
                "name": _plan_name(row["provider"], row["account"]),
                "week": None,
                "session": None,
                "notes": [],
            },
        )
        resets = _resets(row)
        used = row["used_percent"] if resets else 0.0
        if row["window_name"] == "weekly":
            plan["week"] = {
                "used": round(used, 1),
                "label": percent(used),
                "left": f"{percent(100 - used)} left",
                "hot": used >= QUOTA_HOT,
                "resets": f"resets {_local(resets, tz, '%a %H:%M')}"
                if resets
                else "no reading since it reset",
            }
        else:
            until = f" until {_local(resets, tz, '%H:%M')}" if resets and used else ""
            if row["window_name"] == "session":
                plan["session"] = {
                    "used": round(used, 1),
                    "hot": used >= QUOTA_HOT,
                    "title": f"5-hour window {percent(used)}{until}",
                }
            plan["notes"].append(
                f"{_window_word(row['window_name']).capitalize()} {percent(used)}{until}"
            )
    return [p for p in plans.values() if p["week"] is not None]


def source_state(conn: sqlite3.Connection) -> dict:
    rows = reports.source_health(conn)
    names = [r["source"].replace("_", " ") for r in rows]
    failing = [n for n, r in zip(names, rows, strict=True) if not r["ok"]]
    if not rows:
        text = "No source has run yet."
    elif failing:
        answered = len(rows) - len(failing)
        text = f"{answered} of {len(rows)} sources answered; {', '.join(failing)} failed."
    else:
        text = f"All {len(rows)} sources answered."
    return {"text": text, "names": names, "failing": failing}


BAR_LINES = 6


def bar(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> dict:
    """Needs you, for a desktop bar: the count, the first lines, and whether something
    presses: mail to answer, or school work due by tomorrow."""
    items = needs(conn, now, tz)
    lines = [
        " ".join(filter(None, (f"{i['kind']}:", i["title"], i.get("value"), f"({i['when']})")))
        for i in items[:BAR_LINES]
    ]
    if len(items) > BAR_LINES:
        lines.append(f"and {len(items) - BAR_LINES} more")
    pressing = any(
        i["kind"].startswith("Mail") or (i["kind"] in ("Test", "Assignment") and i["order"] <= 1)
        for i in items
    )
    return {"count": len(items), "pressing": pressing, "lines": lines}


def news_items(conn: sqlite3.Connection, now: datetime, limit: int = NEWS_SHOWN) -> dict:
    latest = news.newest(conn, now)
    return {
        "headlines": [
            {"feed": r["feed"], "title": r["title"], "link": safe_link(r["link"])}
            for r in news.in_turns(latest)[:limit]
        ],
        "releases": ", ".join(news.releases(latest)),
    }


NEWS_GROUPS = (
    ("lab", "AI labs and research"),
    ("olympiad", "Competitions"),
    ("release", "Releases"),
    ("tech", "Tech"),
    ("world", "Czech and world"),
)
NEWS_PER_GROUP = 10
NEWS_PER_FEED = 3


def news_page(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> dict:
    """Every kind of feed with its newest headlines. `seen` is when Overview first read an
    item, which the page compares with the last look to mark what is new."""
    groups = []
    for kind, name in NEWS_GROUPS:
        rows = news.recent(conn, kind, NEWS_PER_GROUP, NEWS_PER_FEED)
        if not rows:
            continue
        groups.append(
            {
                "kind": kind,
                "name": name,
                "items": [
                    {
                        "feed": r["feed"],
                        "title": r["title"],
                        "link": safe_link(r["link"]),
                        "when": _received(r["at"], now, tz),
                        "seen": r["first_seen_at"],
                    }
                    for r in rows
                ],
            }
        )
    day, feeds = conn.execute(
        "SELECT count(*), count(DISTINCT feed) FROM news_items"
        " WHERE coalesce(published_at, first_seen_at) >= ?",
        (iso(now - news.FRESH),),
    ).fetchone()
    if day:
        sentence = (
            f"{day} headline{'' if day == 1 else 's'} from {feeds}"
            f" feed{'' if feeds == 1 else 's'} in the last 24 hours."
        )
    else:
        sentence = "No headlines in the last 24 hours."
    return {
        "page": "news",
        "read_at": _local(now, tz, "%H:%M"),
        "sources": source_state(conn),
        "headline": {"words": words(sentence)},
        "groups": groups,
    }


# --- Tokens, mail and LinkedIn on Today ----------------------------------------------------


def short_tokens(count: float) -> str:
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if count >= size:
            return f"{count / size:.1f}{unit}"
    return f"{count:.0f}"


def provider_name(agent: str, account: str, model: str) -> str:
    """Who burned the tokens: a plan, or OpenCode's free models split from OpenRouter's,
    whose model names carry the maker ("nvidia/...")."""
    if agent == "opencode":
        return "OpenRouter" if "/" in model else "OpenCode Zen"
    if agent == "openrouter":
        return "OpenRouter"
    return _plan_name(agent, account)


def odometer(total: int) -> list[dict]:
    """Wheels for a count: `p` is where the wheel stops on its strip of 0-9 repeated three
    times, so the right-hand wheels turn the most; the last three are lit."""
    text = f"{total:,}"
    k = sum(c.isdigit() for c in text)
    wheels = []
    for c in text:
        if not c.isdigit():
            wheels.append({"sep": True})
            continue
        k -= 1
        turns = 2 if k == 0 else 1 if k < 3 else 0
        wheels.append({"digit": c, "p": int(c) + 10 * turns, "k": k, "hot": k < 3})
    return wheels


def token_board(conn: sqlite3.Connection, day: date) -> dict:
    """Every token on record, today's per provider, for the odometer and its bars."""
    rows = conn.execute(
        "SELECT agent, account, model, day = ? AS today, min(day) AS first,"
        " sum(input_tokens + output_tokens + cache_write_tokens) AS fresh,"
        " sum(cache_read_tokens) AS cached FROM ai_usage_daily"
        " GROUP BY agent, account, model, day = ?",
        (day.isoformat(), day.isoformat()),
    ).fetchall()
    providers: dict[str, dict] = {}
    total = cached = today = fresh = 0
    for r in rows:
        both = r["fresh"] + r["cached"]
        p = providers.setdefault(
            provider_name(r["agent"], r["account"], r["model"]), {"all": 0, "today": 0, "cached": 0}
        )
        p["all"] += both
        total += both
        cached += r["cached"]
        if r["today"]:
            p["today"] += both
            p["cached"] += r["cached"]
            today += both
            fresh += r["fresh"]
    top = max((p["today"] for p in providers.values()), default=0)
    first = min((r["first"] for r in rows), default=None)
    out, idle = [], []
    for name, p in sorted(providers.items(), key=lambda kv: (-kv[1]["today"], -kv[1]["all"])):
        if not p["today"]:
            idle.append(name)
            continue
        share = round(100 * p["cached"] / p["today"])
        tokens = short_tokens(p["today"])
        out.append(
            {
                "name": name,
                "tokens": tokens,
                "width": round(100 * p["today"] / top, 1),
                "read": f"{name} today: {tokens} tokens, {share}% read from cache.",
            }
        )
    since = days.fmt(date.fromisoformat(first), "%-d %b") if first else ""
    share = f", {round(100 * cached / total)}% of them read from cache" if total else ""
    return {
        "odo": odometer(total),
        "total": f"{total:,}",
        "since": since,
        "title": f"{short_tokens(total)} tokens{f' since {since}' if since else ''}{share}",
        "today": short_tokens(today),
        "fresh": short_tokens(fresh),
        "providers": out,
        "idle": f"Nothing today: {', '.join(idle)}." if idle else "",
        "missing": NOT_COUNTED,
    }


def _received(text: str, now: datetime, tz: tzinfo | None) -> str:
    """When a mail came: the time today, the weekday this week, else the date."""
    local = datetime.fromisoformat(text).astimezone(tz)
    gap = (now.astimezone(tz).date() - local.date()).days
    if gap == 0:
        return local.strftime("%H:%M")
    return local.strftime("%a") if gap < WEEK else days.fmt(local, "%-d %b")


def mail_panel(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> dict:
    """Both inboxes, newest first, without what Gmail files under Promotions or Social.
    LinkedIn's mail has its own panel."""
    where = f"from_me = 0 AND coalesce(tab, '') NOT IN ('promotions', 'social') AND NOT {LINKEDIN}"
    rows = conn.execute(
        f"SELECT account, received_at, sender, subject, unread, link FROM mail_messages"
        f" WHERE {where}"
        " ORDER BY received_at DESC LIMIT ?",
        (MAIL_SHOWN,),
    ).fetchall()
    unread = conn.execute(
        f"SELECT count(*) FROM mail_messages WHERE {where} AND unread = 1"
    ).fetchone()[0]
    return {
        "unread": unread,
        "rows": [
            {
                "who": r["sender"] or "Unknown sender",
                "subject": r["subject"] or "(no subject)",
                "when": _received(r["received_at"], now, tz),
                "account": r["account"],
                "unread": bool(r["unread"]),
                "link": r["link"],
            }
            for r in rows
        ],
    }


def linkedin_kind(address: str) -> str:
    local = address.split("@", 1)[0].lower()
    return next((label for start, label in LINKEDIN_KINDS if local.startswith(start)), "Notice")


def linkedin_panel(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> dict:
    """LinkedIn as its mail tells it: invitations, messages, notices. No API, no scraping."""
    rows = conn.execute(
        f"SELECT received_at, sender_address, subject, unread, link FROM mail_messages"
        f" WHERE {LINKEDIN}"
        " ORDER BY received_at DESC LIMIT ?",
        (LINKEDIN_SHOWN,),
    ).fetchall()
    new = conn.execute(f"SELECT count(*) FROM mail_messages WHERE {LINKEDIN} AND unread = 1")
    return {
        "new": new.fetchone()[0],
        "rows": [
            {
                "kind": linkedin_kind(r["sender_address"]),
                "text": r["subject"] or "(no subject)",
                "when": _received(r["received_at"], now, tz),
                "unread": bool(r["unread"]),
                "link": r["link"],
            }
            for r in rows
        ],
    }


def models_today(conn: sqlite3.Connection, day: date) -> list[dict]:
    """Today's tokens per model, with who ran it."""
    rows = conn.execute(
        "SELECT agent, account, model, sum(input_tokens + output_tokens + cache_read_tokens"
        " + cache_write_tokens) AS n FROM ai_usage_daily WHERE day = ?"
        " GROUP BY agent, account, model",
        (day.isoformat(),),
    ).fetchall()
    models: dict[str, dict] = {}
    for r in rows:
        m = models.setdefault(r["model"], {"n": 0, "via": Counter()})
        m["n"] += r["n"]
        m["via"][provider_name(r["agent"], r["account"], r["model"])] += r["n"]
    top = max((m["n"] for m in models.values()), default=0)
    ranked = sorted(models.items(), key=lambda kv: -kv[1]["n"])[:PANEL_ROWS]
    return [
        {
            "model": name,
            "via": ", ".join(v for v, _ in m["via"].most_common(2)),
            "tokens": short_tokens(m["n"]),
            "width": round(100 * m["n"] / top, 1) if top else 0,
        }
        for name, m in ranked
        if m["n"]
    ]


def wide_panels(
    conn: sqlite3.Connection, now: datetime, day: date, tz: tzinfo | None = None
) -> dict:
    """What a wide screen adds around Today: the week, today's apps and sites, a month of
    AI, today's models and the projects that moved."""
    window = _span_range(day, day + timedelta(days=1), tz)
    total = sum(r["seconds"] for r in reports.time_by_project(conn, window))
    moved = [item for area in projects_page(conn, now, tz)["areas"] for item in area["moved"]]
    moved.sort(key=lambda i: -i["weight"])
    costs = _month_costs(conn, day)
    bars = _month_bars(day, costs)
    week_start = (day - timedelta(days=WEEK - 1)).isoformat()
    week_cost = sum(r["cost_usd"] or 0 for k, r in costs.items() if k >= week_start)
    peak = max(bars, key=lambda b: b["value"], default=None)
    return {
        "week": _week_lines(conn, day, now, tz),
        "apps": _shares(reports.time_by_app(conn, window), total, PANEL_ROWS),
        "sites": _shares(reports.time_by_site(conn, window), total, PANEL_ROWS),
        "bars": bars,
        "week_cost": money(week_cost),
        "peak": f"The most: {peak['date']}, {peak['cost']}."
        if peak and peak["value"]
        else "No AI used in the last 30 days.",
        "models": models_today(conn, day),
        "moved": moved[:PANEL_ROWS],
    }


def _commits(count: int) -> str:
    return f"{count:,} commit{'' if count == 1 else 's'}" if count else "no commits"


def _grid_day(day: date, today: date) -> str:
    word = day_word(day, today)
    word = word[0].upper() + word[1:]
    return word if day.year == today.year else f"{word} {day.year}"


def commit_grid(conn: sqlite3.Connection, today: date, tz: tzinfo | None = None) -> dict:
    """Own commits per lived day for a year of weeks, Monday on top and today last.

    Levels 1 to 4 split the days with commits into quartiles, as GitHub's graph does. A usual
    day is the median of the days with commits in the four weeks before today.
    """
    first = today - timedelta(days=today.weekday() + (GRID_WEEKS - 1) * WEEK)
    start, end = days.day_start(first, tz), days.day_start(today + timedelta(days=1), tz)
    counts = Counter(
        days.lived_day(datetime.fromisoformat(stamp), tz)
        for (stamp,) in conn.execute(
            "SELECT authored_at FROM git_commits WHERE authored_at >= ? AND authored_at < ?",
            (iso(start), iso(end)),
        )
    )
    cuts = statistics.quantiles(counts.values(), n=4, method="inclusive") if counts else []

    def level(count: int) -> int:
        return 1 + bisect_left(cuts, count) if count else 0

    weeks = []
    for w in range(GRID_WEEKS):
        monday = first + timedelta(days=w * WEEK)
        # A month is named where its first Monday stands, if the name has room to the right.
        roomy = 0 < w <= GRID_WEEKS - 3
        new_month = roomy and monday.month != (monday - timedelta(days=WEEK)).month
        shown = (monday + timedelta(days=d) for d in range(WEEK))
        weeks.append(
            {
                "month": f"{monday:%b}" if new_month else "",
                "older": w < GRID_WEEKS - PHONE_WEEKS,
                "days": [
                    {
                        "level": level(counts[d]),
                        "read": f"{_grid_day(d, today)}: {_commits(counts[d])}",
                        "today": d == today,
                    }
                    for d in shown
                    if d <= today
                ],
            }
        )

    recent = [n for back in range(1, USUAL_DAYS + 1) if (n := counts[today - timedelta(days=back)])]
    usual = statistics.median_low(recent) if recent else None
    said = f"Today {_commits(counts[today])}" if counts[today] else "No commits yet today"
    half_from = first + timedelta(days=(GRID_WEEKS - PHONE_WEEKS) * WEEK)
    year = sum(counts.values())
    half = sum(n for d, n in counts.items() if d >= half_from)
    return {
        "weeks": weeks,
        "year": f"{year:,} in the last year." if year else "No commits in the last year.",
        "half": f"{half:,} in the last half year." if half else "No commits in the last half year.",
        "today": {
            "level": level(counts[today]),
            "read": f"{said}, a usual day {usual:,}." if usual else f"{said}.",
        },
    }


def today(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> dict:
    day = days.lived_day(now, tz)
    line = day_line(conn, day, now, tz)
    events = ical.day_items(conn, day, tz)
    return {
        "page": "today",
        "day": day.isoformat(),
        "tomorrow": (day + timedelta(days=1)).isoformat(),
        "date": long_day(day),
        "calendar": ", ".join(events) if events else "No events in the calendar today",
        "read_at": _local(now, tz, "%H:%M"),
        "sources": source_state(conn),
        "headline": _headline(conn, day, tz),
        "line": line,
        "evening": line["now"] is not None and line["now"] >= CLOSE_AT,
        "needs": needs(conn, now, tz),
        "ledger": ledger(conn, day, tz),
        "tasks": task_rows(conn, day),
        "habits": habit_rows(conn, day, tz),
        "quota": quota_rows(conn, now, tz),
        "commits": commit_grid(conn, day, tz),
        "news": news_items(conn, now, NEWS_BAND),
        "tokens": token_board(conn, day),
        "mail": mail_panel(conn, now, tz),
        "linkedin": linkedin_panel(conn, now, tz),
        "wide": wide_panels(conn, now, day, tz),
        "layout": layout.load(conn),
        "layout_names": layout.describe(),
    }


# --- Time ----------------------------------------------------------------------------------


def _shares(rows: list, total: float, limit: int = ROWS_SHOWN) -> list[dict]:
    return [
        {
            "label": r["label"],
            "time": duration(r["seconds"]),
            "share": round(100 * r["seconds"] / total, 1) if total else 0,
        }
        for r in rows[:limit]
    ]


def _week_lines(
    conn: sqlite3.Connection, day: date, now: datetime, tz: tzinfo | None = None
) -> list[dict]:
    """The last seven lived days as lines, today first."""
    lines = []
    for d in (day - timedelta(days=i) for i in range(WEEK)):
        n = daily.numbers(conn, d, tz)
        lines.append(
            {
                "day": d.isoformat(),
                "name": day_word(d, day) if (day - d).days < 2 else d.strftime("%A"),
                "short": days.fmt(d, "%a %-d"),
                "date": days.fmt(d, "%-d %b"),
                "active": duration(n.active_seconds) if n.active_seconds else None,
                "line": day_line(conn, d, now, tz),
            }
        )
    return lines


def time_page(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> dict:
    """The last seven lived days as lines, and where the time went."""
    day = days.lived_day(now, tz)
    lines = _week_lines(conn, day, now, tz)
    window = _span_range(day - timedelta(days=WEEK - 1), day + timedelta(days=1), tz)
    projects = reports.time_by_project(conn, window)
    total = sum(r["seconds"] for r in projects)
    on_projects = sum(r["seconds"] for r in projects if r["assigned"])
    if total:
        sentence = (
            f"{duration(total)} at the computer in the last {WEEK} days,"
            f" {duration(on_projects)} of it on projects."
        )
    else:
        sentence = f"Nothing at the computer in the last {WEEK} days."
    project_rows = [
        {
            "key": r["slug"] or "outside",
            "label": r["label"] if r["slug"] else "Outside projects",
            "area": area_of(r["area"]) if r["slug"] else "outside",
            "time": duration(r["seconds"]),
            "share": round(100 * r["seconds"] / total, 1) if total else 0,
        }
        for r in projects
    ]
    by_area: dict[str, float] = defaultdict(float)
    for r in projects:
        by_area[area_of(r["area"]) if r["slug"] else "outside"] += r["seconds"]
    groups = reports.time_by_group(conn, window)
    outside = sum(r["seconds"] for r in groups)
    return {
        "page": "time",
        "read_at": _local(now, tz, "%H:%M"),
        "sources": source_state(conn),
        "headline": {"words": words(sentence)},
        "lines": lines,
        "legend": [
            {"area": a, "label": AREA_NAMES[a], "time": duration(by_area[a])}
            for a in (*AREAS, "outside")
            if by_area.get(a)
        ],
        "projects": project_rows,
        "apps": _shares(reports.time_by_app(conn, window), total),
        "sites": _shares(reports.time_by_site(conn, window), total),
        "groups": _shares(groups, outside),
        "inbox": [
            {
                "kind": i["kind"],
                "pattern": i["pattern"],
                "time": duration(i["seconds"]),
                # Browser time without a web page has no rule to give it to a project.
                "command": f"overview assign {i['kind']} {shlex.quote(i['pattern'])} --project "
                if i["kind"] in rules.KINDS
                else None,
            }
            for i in reports.inbox(conn, window, limit=ROWS_SHOWN)
        ],
    }


# --- AI ------------------------------------------------------------------------------------


def _month_costs(conn: sqlite3.Connection, day: date) -> dict[str, sqlite3.Row]:
    first = (day - timedelta(days=MONTH - 1)).isoformat()
    return {r["label"]: r for r in reports.usage_by_day(conn, first, day.isoformat())}


def _month_bars(day: date, costs: dict[str, sqlite3.Row]) -> list[dict]:
    """A bar per day of the last 30, as tall as its API-price cost against the month's top."""
    week_start = (day - timedelta(days=WEEK - 1)).isoformat()
    top = max((r["cost_usd"] or 0 for r in costs.values()), default=0)
    bars = []
    for d in (day - timedelta(days=i) for i in range(MONTH - 1, -1, -1)):
        r = costs.get(d.isoformat())
        cost = (r["cost_usd"] or 0) if r else 0.0
        bars.append(
            {
                "day": d.isoformat(),
                "label": day_word(d, day),
                "short": days.fmt(d, "%-d"),
                "date": days.fmt(d, "%a %-d %b"),
                "weekday": d.strftime("%a"),
                "cost": money(cost),
                "value": cost,
                "tokens": tokens(r["fresh_tokens"] or 0) if r else tokens(0),
                "height": round(100 * cost / top, 1) if top else 0,
                "week": d.isoformat() >= week_start,
                "monday": d.weekday() == 0,
                "today": d == day,
            }
        )
    return bars


def me_page(
    conn: sqlite3.Connection, now: datetime, goals: Sequence[Goal] = (), tz: tzinfo | None = None
) -> dict:
    """Goals with their progress, this week against the last, and the records."""
    rows = me.goals(conn, goals, now, tz)
    this_week = me.week(conn, now, tz)
    return {
        "page": "me",
        "read_at": _local(now, tz, "%H:%M"),
        "sources": source_state(conn),
        "headline": {"words": words(me.sentence(rows, this_week), [g["name"] for g in rows])},
        "goal_rows": rows,
        "week": this_week,
        "records": me.records(conn, now, tz),
    }


PLAN_COLUMNS = (
    ("today", "Today"),
    ("week", "This week"),
    ("running", "Running"),
    ("later", "Later"),
)


def plan_page(
    conn: sqlite3.Connection, now: datetime, goals: Sequence[Goal] = (), tz: tzinfo | None = None
) -> dict:
    """Everything planned as one list: tasks, goals and challenges, for a table and a board."""
    today = days.lived_day(now, tz)
    rows = []
    for item in plan.items(conn, goals, now, tz):
        due = item["due"]
        rows.append(
            {
                **item,
                "area": area_of(item["area"]),
                "due_word": _due_word(due, today)
                if item["kind"] == "task"
                else (days.fmt(due, "%-d %b") if due else ""),
                "share": None if item["share"] is None else round(item["share"] * 100, 1),
            }
        )
    return {
        "page": "plan",
        "read_at": _local(now, tz, "%H:%M"),
        "sources": source_state(conn),
        "tomorrow": (today + timedelta(days=1)).isoformat(),
        "rows": rows,
        "columns": [
            {"key": key, "label": label, "rows": [r for r in rows if r["group"] == key]}
            for key, label in PLAN_COLUMNS
        ],
    }


def ai_page(conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None) -> dict:
    """API-price cost per day for a month, per project and model for the week, and quota."""
    day = days.lived_day(now, tz)
    week_start, last = (day - timedelta(days=WEEK - 1)).isoformat(), day.isoformat()
    costs = _month_costs(conn, day)
    bars = _month_bars(day, costs)
    week_rows = [r for r in costs.values() if r["label"] >= week_start]
    week_cost = sum(r["cost_usd"] or 0 for r in week_rows)
    today_cost = (costs[day.isoformat()]["cost_usd"] or 0) if day.isoformat() in costs else 0.0
    sentence = (
        f"{money(week_cost)} of AI at API prices in the last {WEEK} days,"
        f" {money(today_cost)} of it today."
    )
    projects = []
    for r in reports.usage_by_project(conn, week_start, last):
        label, remark = _usage_label(r)
        projects.append(
            {
                "key": r["slug"] or "unassigned",
                "label": label,
                "area": area_of(r["area"]) if r["slug"] else "outside",
                "tokens": tokens(r["fresh_tokens"] or 0),
                "cost": money(r["cost_usd"] or 0),
                "share": round(100 * (r["cost_usd"] or 0) / week_cost, 1) if week_cost else 0,
                "remark": remark or _price_note(r),
            }
        )
    by_model = reports.usage_by_model(conn, week_start, last)
    models = [
        {
            "account": _plan_name(*r["account"].split(" ", 1)),
            "model": r["label"],
            "tokens": tokens(r["fresh_tokens"] or 0),
            "cache": tokens(r["cache_read_tokens"] or 0),
            "cost": money(r["cost_usd"] or 0),
            "share": round(100 * (r["cost_usd"] or 0) / week_cost, 1) if week_cost else 0,
            "note": _price_note(r),
        }
        for r in by_model[:ROWS_SHOWN]
    ]
    others = by_model[ROWS_SHOWN:]
    windows = []
    for row in reports.quota_status(conn, iso(now)):
        resets = _resets(row)
        used = row["used_percent"] if resets else 0.0
        finished = row["finished"]
        windows.append(
            {
                "plan": _plan_name(row["provider"], row["account"]),
                "window": _window_word(row["window_name"]),
                "used": round(used, 1),
                "label": percent(used),
                "hot": used >= QUOTA_HOT,
                "resets": _local(resets, tz, "%a %-d %b %H:%M") if resets else None,
                "last": f"last one ended at {percent(finished['used_percent'])}"
                if finished
                else None,
            }
        )
    return {
        "page": "ai",
        "read_at": _local(now, tz, "%H:%M"),
        "sources": source_state(conn),
        "headline": {"words": words(sentence)},
        "price_note": "API list prices of the tokens used, not what the plans cost.",
        "bars": bars,
        "projects": projects,
        "models": models,
        "models_more": {
            "count": len(others),
            "cost": money(sum(r["cost_usd"] or 0 for r in others)),
        }
        if others
        else None,
        "windows": windows,
    }


# --- Projects ------------------------------------------------------------------------------


def projects_page(
    conn: sqlite3.Connection, now: datetime, tz: tzinfo | None = None, vault_dir: Path | None = None
) -> dict:
    """Every project by area: what moved in the last week, with links to its note."""
    day = days.lived_day(now, tz)
    week_start = day - timedelta(days=WEEK - 1)
    seconds = _time_by_project(conn, week_start, day + timedelta(days=1), tz)
    cost = {
        r["slug"]: r["cost_usd"] or 0
        for r in reports.usage_by_project(conn, week_start.isoformat(), day.isoformat())
        if r["slug"]
    }
    commits = {
        r["slug"]: r["commits"]
        for r in reports.commits_by_project(conn, week_start.isoformat())
        if r["slug"]
    }
    last_seen = {
        r["slug"]: r["last"]
        for r in conn.execute(
            "SELECT p.slug AS slug, max(s.start_at) AS last FROM activity_spans s"
            " JOIN projects p ON p.id = s.project_id GROUP BY p.id"
        )
    }
    groups: dict[str, list[dict]] = defaultdict(list)
    for p in reports.project_list(conn):
        slug = p["slug"]
        moved = bool(seconds.get(slug) or cost.get(slug) or commits.get(slug))
        last = last_seen.get(slug)
        groups[area_of(p["area"])].append(
            {
                "key": slug,
                "name": p["name"],
                "status": p["status"],
                "area": area_of(p["area"]),
                "moved": moved,
                "time": duration(seconds[slug]) if seconds.get(slug) else None,
                "cost": money(cost[slug]) if cost.get(slug) else None,
                "commits": commits.get(slug, 0),
                "last": day_word(days.lived_day(_stamp(last), tz), day) if last else None,
                "note": vault.note_uri(vault_dir, p["note"]) if vault_dir and p["note"] else None,
                "weight": seconds.get(slug, 0) + DOLLAR_SECONDS * cost.get(slug, 0),
            }
        )
    areas = []
    for area in (*AREAS, "outside"):
        items = sorted(groups.get(area, []), key=lambda i: (-i["weight"], i["name"].lower()))
        if items:
            areas.append(
                {
                    "area": area,
                    "label": AREA_NAMES[area] if area != "outside" else "No area",
                    "moved": [i for i in items if i["moved"]],
                    "still": [i for i in items if not i["moved"]],
                }
            )
    total = sum(len(g) for g in groups.values())
    moved = sum(len(a["moved"]) for a in areas)
    sentence = f"{moved} of {total} projects moved in the last {WEEK} days."
    return {
        "page": "projects",
        "read_at": _local(now, tz, "%H:%M"),
        "sources": source_state(conn),
        "headline": {"words": words(sentence)},
        "areas": areas,
    }
