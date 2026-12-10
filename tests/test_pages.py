"""What the pages show, built from a synthetic database at a pinned moment, in UTC."""

from datetime import UTC, date, datetime, timedelta

import pytest

from overview import pages, projects, tasks
from overview.collectors import SPAN_STAMP

# The pinned `now` (Friday 4 Dec 2026, 15:00) falls in this lived day.
DAY = date(2026, 12, 4)


def span(conn, start, minutes, project=None, *, app="code", domain=None):
    """Active time from `start` ("2026-12-04 09:00", UTC) for `minutes`."""
    begin = datetime.fromisoformat(start).replace(tzinfo=UTC)
    end = begin + timedelta(minutes=minutes)
    conn.execute(
        "INSERT INTO activity_spans (start_at, end_at, day, seconds, app, domain, project_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            begin.strftime(SPAN_STAMP),
            end.strftime(SPAN_STAMP),
            begin.date().isoformat(),
            60 * minutes,
            app,
            domain,
            project,
        ),
    )


def usage(
    conn,
    day,
    *,
    cost,
    project=None,
    cwd=None,
    key="k",
    model="fable",
    agent="claude",
    account="A",
    priced=1,
):
    """One day of one model's tokens, 1000 of them fresh."""
    conn.execute(
        "INSERT INTO ai_usage_daily VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (day, agent, account, key, cwd, project, model, 600, 400, 5000, 0, cost, priced),
    )


def school_item(conn, kind, subject, day, topic=""):
    conn.execute(
        "INSERT INTO school_items VALUES (?, 'synthetic', ?, ?, ?, ?, NULL, ?)",
        (f"{kind} {subject} {day}", kind, subject, topic, day, "2026-11-01T08:00:00Z"),
    )


def quota(conn, provider, account, window, minutes, used, resets):
    conn.execute(
        "INSERT INTO quota_periods VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            provider,
            account,
            window,
            resets,
            minutes,
            used,
            "2026-12-01T08:00:00Z",
            "2026-12-04T14:00:00Z",
        ),
    )


def sentence(page):
    return " ".join(w["text"] for w in page["headline"]["words"])


@pytest.fixture
def alpha(conn):
    return projects.add_project(conn, slug="alpha", name="Alpha", area="personal")


def test_safe_link_keeps_only_web_addresses():
    assert pages.safe_link("https://example.org/a") == "https://example.org/a"
    assert pages.safe_link("HTTP://EXAMPLE.ORG") == "HTTP://EXAMPLE.ORG"
    for bad in ("javascript:alert(1)", " javascript:x", "data:text/html,hi", "//example.org", ""):
        assert pages.safe_link(bad) is None
    assert pages.safe_link(None) is None


def test_words_mark_the_ones_with_digits():
    assert pages.words("$3.20 of AI, 2 commits.") == [
        {"text": "$3.20", "num": True, "tail": ""},
        {"text": "of", "num": False, "tail": ""},
        {"text": "AI,", "num": False, "tail": ""},
        {"text": "2", "num": True, "tail": ""},
        {"text": "commits.", "num": False, "tail": ""},
    ]


def test_words_keep_punctuation_and_names_out_of_counters():
    got = pages.words("207 days to IOAI 2027, 45 min.", names=["IOAI 2027"])
    assert [(w["text"], w["num"], w["tail"]) for w in got] == [
        ("207", True, ""),
        ("days", False, ""),
        ("to", False, ""),
        ("IOAI", False, ""),
        ("2027,", False, ""),
        ("45", True, ""),
        ("min.", False, ""),
    ]
    assert pages.words("up 40%.")[1] == {"text": "40%", "num": True, "tail": "."}


def test_day_line_joins_close_pieces_and_keeps_gaps(conn, now, alpha):
    span(conn, "2026-12-04 09:00", 30, alpha)
    span(conn, "2026-12-04 09:31", 20, alpha)  # a minute after: the same stretch
    span(conn, "2026-12-04 10:00", 10, alpha)  # nine minutes after: a new one
    span(conn, "2026-12-04 10:10", 5)
    line = pages.day_line(conn, DAY, now, UTC)
    assert [(s["key"], s["start"], s["end"], s["from"], s["to"]) for s in line["segments"]] == [
        ("alpha", 300.0, 351.0, "09:00", "09:51"),
        ("alpha", 360.0, 370.0, "10:00", "10:10"),
        ("outside", 370.0, 375.0, "10:10", "10:15"),
    ]
    assert line["segments"][0]["length"] == "51 min"
    assert line["segments"][2]["label"] == "outside projects"
    assert line["legend"] == [
        {"area": "personal", "label": "Personal", "time": "1 h 00 min"},
        {"area": "outside", "label": "Outside projects", "time": "5 min"},
    ]
    assert line["now"] == 660.0
    assert line["close_at"] == pages.CLOSE_AT == 840
    assert line["latest"]["key"] == "outside"


def test_day_line_runs_from_four_to_four(conn, now, alpha):
    span(conn, "2026-12-04 03:50", 5, alpha)  # still the night of 3 Dec
    span(conn, "2026-12-04 04:00", 5, alpha)
    span(conn, "2026-12-05 03:30", 60, alpha)  # runs on past the day's end
    line = pages.day_line(conn, DAY, now, UTC)
    assert [(s["start"], s["end"]) for s in line["segments"]] == [(0.0, 5.0), (1410.0, 1440.0)]
    night = pages.day_line(conn, DAY - timedelta(days=1), now, UTC)
    assert [(s["start"], s["end"]) for s in night["segments"]] == [(1430.0, 1435.0)]
    assert night["now"] is None and night["close_at"] is None


def test_needs_put_overdue_work_and_full_plans_first(conn, now):
    school_item(conn, "test", "Math", "2026-12-05", "derivations")
    school_item(conn, "test", "History", "2026-12-12")
    school_item(conn, "test", "Physics", "2026-12-03")  # written yesterday
    school_item(conn, "test", "Biology", "2026-12-28")  # more than two weeks away
    school_item(conn, "assignment", "English", "2026-11-30", "essay")
    quota(conn, "claude", "A", "session", 300, 50.0, "2026-12-04T16:00:00Z")
    quota(conn, "claude", "A", "weekly", 10080, 92.0, "2026-12-07T10:00:00Z")
    quota(conn, "codex", "default", "weekly", 10080, 40.0, "2026-12-05T01:00:00Z")
    items = pages.needs(conn, now, UTC)
    assert [(i["kind"], i["title"], i.get("value"), i["when"], i["marked"]) for i in items] == [
        ("Assignment", "English: essay", None, "overdue since Mon 30 Nov", True),
        ("Plan quota", "Claude A week at", "92%", "resets Mon 10:00", True),
        ("Plan quota", "Codex week:", "60% unused", "resets Sat 01:00", True),
        ("Test", "Math: derivations", None, "tomorrow", True),
        ("Test", "History", None, "Sat 12 Dec", False),
    ]


def test_ledger_orders_by_price_and_names_folders_without_a_project(conn, now, alpha):
    beta = projects.add_project(conn, slug="beta", name="Beta", area="school")
    usage(conn, "2026-12-04", cost=2.5, project=alpha)
    usage(conn, "2026-12-04", cost=1.0, cwd="/code/foo", key="foo")
    usage(conn, "2026-12-01", cost=4.0, project=beta, key="b")
    span(conn, "2026-12-04 09:00", 30, alpha)
    span(conn, "2026-12-04 10:00", 45, beta)
    span(conn, "2026-12-04 11:00", 10)
    ledger = pages.ledger(conn, DAY, UTC)
    assert [(r["key"], r["label"], r["area"], r["cost"], r["remark"]) for r in ledger["rows"]] == [
        ("alpha", "Alpha", "personal", "$2.50", None),
        ("unassigned", "foo", "outside", "$1.00", "no project yet"),
        ("beta", "Beta", "school", None, "most this week"),
        ("outside", "Outside projects", "outside", None, None),
    ]
    assert [r["share"] for r in ledger["rows"]] == [33.3, 13.3, 53.3, 0]
    assert [r["sort"] for r in ledger["rows"]] == [
        {"active": 1800, "tokens": 1000, "cost": 2.5, "week": 2.5},
        {"active": None, "tokens": 1000, "cost": 1.0, "week": 1.0},
        {"active": 2700, "tokens": None, "cost": None, "week": 4.0},
        {"active": 600, "tokens": None, "cost": None, "week": None},
    ]
    assert ledger["total"] == {
        "active": "1 h 25 min",
        "tokens": "0.00M",
        "cost": "$3.50",
        "week": "$7.50",
    }
    assert ledger["foot"] == "The last 7 days peaked on Tuesday at $4.00."


def test_today_on_an_empty_database(conn, now):
    page = pages.today(conn, now, UTC)
    assert sentence(page) == "No AI used yet today."
    assert page["headline"]["sub"][0]["text"] == "Nothing at the computer yet today. "
    assert page["sources"]["text"] == "No source has run yet."
    assert page["calendar"] == "No events in the calendar today"
    assert page["line"]["segments"] == [] and page["ledger"]["rows"] == []
    assert page["tasks"] == {"rows": [], "more": 0, "done": []}
    assert page["needs"] == page["habits"] == page["quota"] == []
    assert page["evening"] is False
    assert page["commits"]["today"] == {"level": 0, "read": "No commits yet today."}
    assert page["commits"]["year"] == "No commits in the last year."
    assert pages.today(conn, now.replace(hour=19), UTC)["evening"] is True
    assert page["tokens"]["total"] == "0" and page["tokens"]["providers"] == []
    assert page["mail"] == {"unread": 0, "rows": []}
    assert page["linkedin"] == {"new": 0, "rows": []}
    wide = page["wide"]
    assert len(wide["week"]) == 7 and len(wide["bars"]) == 30
    assert wide["models"] == wide["moved"] == wide["apps"] == []
    assert wide["peak"] == "No AI used in the last 30 days."


def test_task_rows_show_twelve_and_count_the_rest(conn, now):
    for n in range(13):
        tasks.add(conn, f"Read chapter {n}", now)
    tasks.add(conn, "Pay for the trip", now, due=DAY)
    shown = pages.task_rows(conn, DAY)
    assert len(shown["rows"]) == pages.TASKS_SHOWN == 12
    assert shown["more"] == 2
    assert (shown["rows"][0]["title"], shown["rows"][0]["due"]) == ("Pay for the trip", "today")
    assert shown["rows"][-1]["due"] == "someday"


def test_ai_page_shows_ten_models_and_sums_the_rest(conn, now):
    for n in range(12):
        usage(conn, "2026-12-03", cost=12 - n, model=f"m{n:02d}")
    page = pages.ai_page(conn, now, UTC)
    assert [m["model"] for m in page["models"]] == [f"m{n:02d}" for n in range(10)]
    assert page["models"][0]["account"] == "Claude A"
    assert page["models_more"] == {"count": 2, "cost": "$3.00"}


def test_ai_page_marks_a_price_that_is_not_whole(conn, now):
    usage(conn, "2026-12-03", cost=2.0, model="paid", agent="codex", account="default")
    usage(conn, "2026-12-03", cost=1.0, model="mixed", key="a")
    usage(conn, "2026-12-03", cost=0.0, model="mixed", key="b", priced=0)
    usage(conn, "2026-12-03", cost=0.0, model="local", priced=0)
    page = pages.ai_page(conn, now, UTC)
    assert [(m["model"], m["account"], m["note"]) for m in page["models"]] == [
        ("paid", "Codex", None),
        ("mixed", "Claude A", "partly priced"),
        ("local", "Claude A", "no price"),
    ]
    assert page["models_more"] is None


def test_ai_page_draws_thirty_days_against_the_highest(conn, now):
    usage(conn, "2026-12-02", cost=8.0)
    usage(conn, "2026-12-04", cost=2.0)
    usage(conn, "2026-10-01", cost=99.0)  # before the month
    page = pages.ai_page(conn, now, UTC)
    bars = page["bars"]
    assert (len(bars), bars[0]["day"], bars[-1]["day"]) == (30, "2026-11-05", "2026-12-04")
    assert {b["day"]: b["height"] for b in bars if b["height"]} == {
        "2026-12-02": 100.0,
        "2026-12-04": 25.0,
    }
    assert sum(b["week"] for b in bars) == 7
    assert sentence(page) == "$10.00 of AI at API prices in the last 7 days, $2.00 of it today."


def test_time_inbox_copies_a_command_only_where_a_rule_can_exist(conn, now):
    span(conn, "2026-12-04 09:00", 20, app="firefox", domain="news.example.org")
    span(conn, "2026-12-04 10:00", 10, app="firefox")  # a private window: no page
    span(conn, "2026-12-04 11:00", 5, app="Big Picture")
    inbox = pages.time_page(conn, now, UTC)["inbox"]
    assert [(i["kind"], i["pattern"], i["command"]) for i in inbox] == [
        ("site", "news.example.org", "overview assign site news.example.org --project "),
        ("browser", "firefox", None),
        ("app", "Big Picture", "overview assign app 'Big Picture' --project "),
    ]


def test_projects_page_splits_moved_from_still(conn, now, alpha):
    projects.add_project(conn, slug="beta", name="Beta", area="personal")
    span(conn, "2026-12-03 09:00", 30, alpha)
    page = pages.projects_page(conn, now, UTC)
    (personal,) = page["areas"]
    assert [p["key"] for p in personal["moved"]] == ["alpha"]
    assert [p["key"] for p in personal["still"]] == ["beta"]
    assert (personal["moved"][0]["time"], personal["moved"][0]["last"]) == ("30 min", "yesterday")
    assert sentence(page) == "1 of 2 projects moved in the last 7 days."


# Half past one at night is still the lived day of 4 Dec.
AFTER_MIDNIGHT = datetime(2026, 12, 5, 1, 30, tzinfo=UTC)


def test_after_midnight_ai_usage_counts_the_lived_day_only(conn):
    usage(conn, "2026-12-04", cost=4.0)
    usage(conn, "2026-12-05", cost=1.0)  # its calendar day starts the next lived day
    page = pages.today(conn, AFTER_MIDNIGHT, UTC)
    assert sentence(page) == "$4.00 of AI at API prices so far today."
    assert page["ledger"]["total"]["cost"] == "$4.00"
    ai = pages.ai_page(conn, AFTER_MIDNIGHT, UTC)
    assert sentence(ai) == "$4.00 of AI at API prices in the last 7 days, $4.00 of it today."


def test_time_tables_count_the_same_lived_days_as_the_lines(conn, now, alpha):
    span(conn, "2026-11-28 02:00", 60, alpha)  # the night of 27 Nov, before the week
    span(conn, "2026-12-04 10:00", 30, alpha)
    page = pages.time_page(conn, now, UTC)
    assert sentence(page) == "30 min at the computer in the last 7 days, 30 min of it on projects."
    assert [p["time"] for p in page["projects"]] == ["30 min"]
    assert page["apps"] == [{"label": "code", "time": "30 min", "share": 100.0}]


def test_a_week_ending_within_a_day_says_what_is_left(conn, now):
    quota(conn, "claude", "A", "weekly", 10080, 92.0, "2026-12-05T11:00:00Z")
    (item,) = pages.needs(conn, now, UTC)
    assert (item["title"], item["value"]) == ("Claude A week:", "8% unused")


def test_a_task_more_than_a_day_late_says_since_when(conn, now):
    tasks.add(conn, "Return the book", now, due=date(2026, 11, 30))
    tasks.add(conn, "Call the dentist", now, due=date(2026, 12, 3))
    rows = pages.task_rows(conn, DAY)["rows"]
    assert [t["due"] for t in rows] == ["since Mon 30 Nov", "yesterday"]


def commit(conn, at, count=1):
    """`count` of my commits authored at `at` ("2026-12-04 10:00", UTC)."""
    stamp = datetime.fromisoformat(at).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.executemany(
        "INSERT INTO git_commits VALUES ('repo', ?, NULL, ?, ?, 1, 1, 0)",
        [(f"{stamp} {n}", at[:10], stamp) for n in range(count)],
    )


# The grid's first square: the Monday 53 weeks back from the week of DAY.
GRID_FIRST = date(2025, 12, 1)


def square(grid, day):
    return [d for w in grid["weeks"] for d in w["days"]][(day - GRID_FIRST).days]


def test_the_commit_grid_is_a_year_of_lived_days_ending_today(conn):
    commit(conn, "2026-12-04 01:30")  # still the night of 3 Dec
    commit(conn, "2026-12-04 10:00", 2)
    grid = pages.commit_grid(conn, DAY, UTC)
    weeks = grid["weeks"]
    assert len(weeks) == 53 and {len(w["days"]) for w in weeks[:-1]} == {7}
    assert len(weeks[-1]["days"]) == 5  # Monday to Friday, today
    assert square(grid, GRID_FIRST)["read"] == "Mon 1 Dec 2025: no commits"
    assert square(grid, DAY - timedelta(days=1))["read"] == "Yesterday: 1 commit"
    assert weeks[-1]["days"][-1] == {"level": 4, "read": "Today: 2 commits", "today": True}
    assert sum(d["today"] for w in weeks for d in w["days"]) == 1
    months = [w["month"] for w in weeks if w["month"]]
    assert months == ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov"]
    assert [w["older"] for w in weeks] == [True] * 27 + [False] * 26
    monday = pages.commit_grid(conn, date(2026, 12, 7), UTC)["weeks"]
    assert monday[-1]["month"] == ""  # December starts in the last column: no room
    assert (grid["year"], grid["half"]) == ("3 in the last year.", "3 in the last half year.")


def test_commit_levels_are_quartiles_of_the_days_with_commits(conn):
    for n in range(1, 9):
        commit(conn, f"2026-11-{10 + n} 12:00", n)
    grid = pages.commit_grid(conn, DAY, UTC)
    levels = [square(grid, date(2026, 11, 10 + n))["level"] for n in range(1, 10)]
    assert levels == [1, 1, 2, 2, 3, 3, 4, 4, 0]


def test_a_usual_day_is_the_median_of_the_last_four_weeks_with_commits(conn):
    commit(conn, "2026-11-05 12:00")  # 29 days back, too old
    commit(conn, "2026-11-06 12:00", 2)
    commit(conn, "2026-11-20 12:00", 4)
    commit(conn, "2026-12-03 12:00", 9)
    commit(conn, "2026-12-04 12:00")  # today is not its own yardstick
    grid = pages.commit_grid(conn, DAY, UTC)
    assert grid["today"]["read"] == "Today 1 commit, a usual day 4."
    assert grid["year"] == "17 in the last year."


def mail_row(
    conn,
    key,
    received,
    sender,
    address,
    subject,
    *,
    account="gmail",
    unread=1,
    primary=1,
    from_me=0,
    tab=None,
    link=None,
):
    conn.execute(
        "INSERT INTO mail_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (key, account, received, sender, address, subject, 1, from_me, 0, unread, 0, 0, primary)
        + (tab, link),
    )


def test_the_odometer_turns_the_right_hand_wheels_most():
    wheels = pages.odometer(4_301)
    assert [w.get("digit") for w in wheels] == ["4", None, "3", "0", "1"]
    # A wheel stops on a strip of 0-9 three times over: the last turns twice, the next two once.
    assert [(w["p"], w["hot"]) for w in wheels if "digit" in w] == [
        (4, False),
        (13, True),
        (10, True),
        (21, True),
    ]


def test_opencode_models_with_a_maker_are_openrouters():
    assert pages.provider_name("opencode", "default", "nvidia/x:free") == "OpenRouter"
    assert pages.provider_name("opencode", "default", "big-pickle") == "OpenCode Zen"
    assert pages.provider_name("openrouter", "default", "other apps") == "OpenRouter"
    assert pages.provider_name("claude", "W", "claude-fable-5-2") == "Claude W"
    assert pages.provider_name("codex", "default", "gpt") == "Codex"


def test_the_token_board_counts_every_token_and_today_per_provider(conn):
    usage(conn, "2026-12-03", cost=1)  # Claude A, yesterday only
    for key in ("w1", "w2", "w3"):
        usage(conn, "2026-12-04", cost=1, account="W", key=key)
    usage(conn, "2026-12-04", cost=0, agent="opencode", account="default", model="big-pickle")
    usage(conn, "2026-12-04", cost=0, agent="opencode", account="default", model="nvidia/x")
    usage(conn, "2026-12-04", cost=0, agent="openrouter", account="default", model="other apps")
    board = pages.token_board(conn, DAY)
    assert board["total"] == "42,000"
    assert (board["today"], board["fresh"]) == ("36.0k", "6.0k")
    assert [(p["name"], p["tokens"], p["width"]) for p in board["providers"]] == [
        ("Claude W", "18.0k", 100.0),
        ("OpenRouter", "12.0k", 66.7),
        ("OpenCode Zen", "6.0k", 33.3),
    ]
    assert board["providers"][0]["read"] == "Claude W today: 18.0k tokens, 83% read from cache."
    assert board["idle"] == "Nothing today: Claude A."
    assert board["title"] == "42.0k tokens since 3 Dec, 83% of them read from cache"
    assert board["since"] == "3 Dec"


def test_mail_lists_both_inboxes_newest_first_without_linkedin(conn, now):
    mail_row(
        conn,
        "1",
        "2026-12-04T14:20:00Z",
        "Team lead",
        "lead@work.example",
        "Review",
        account="work",
    )
    mail_row(conn, "2", "2026-12-02T09:00:00Z", "Club", "club@example.org", "Results", unread=0)
    mail_row(conn, "3", "2026-11-20T09:00:00Z", "Shop", "shop@example.org", "Order")
    mail_row(conn, "4", "2026-12-04T15:00:00Z", "LinkedIn", "invitations@linkedin.com", "Hi")
    promo = {"primary": 0, "tab": "promotions"}
    mail_row(conn, "5", "2026-12-04T13:00:00Z", "Promo", "promo@example.org", "Sale", **promo)
    mail_row(conn, "6", "2026-12-04T12:00:00Z", "Me", "me@example.org", "Sent", from_me=1)
    mail_row(conn, "7", "2026-12-04T11:00:00Z", "Club", "club@example.org", "Hi", tab="social")
    # Gmail can file a whole work inbox under Updates; that mail stays.
    work = {"account": "work", "primary": 0, "tab": "updates"}
    work["link"] = "https://mail.example/#all/8"
    mail_row(conn, "8", "2026-12-04T10:00:00Z", "Chat", "chat@work.example", "2 unread", **work)
    panel = pages.mail_panel(conn, now, UTC)
    assert [(r["who"], r["when"], r["account"], r["unread"]) for r in panel["rows"]] == [
        ("Team lead", "14:20", "work", True),
        ("Chat", "10:00", "work", True),
        ("Club", "Wed", "gmail", False),
        ("Shop", "20 Nov", "gmail", True),
    ]
    assert panel["unread"] == 3
    # A row opens its conversation where Gmail named one.
    assert [r["link"] for r in panel["rows"]] == [None, "https://mail.example/#all/8", None, None]


def test_linkedin_reads_each_mails_kind_from_its_address(conn, now):
    mail_row(conn, "a", "2026-12-04T14:00:00Z", "LinkedIn", "invitations@linkedin.com", "Connect")
    mail_row(
        conn,
        "b",
        "2026-12-03T10:00:00Z",
        "LinkedIn",
        "messages-noreply@linkedin.com",
        "A message",
        unread=0,
    )
    mail_row(
        conn,
        "c",
        "2026-12-01T10:00:00Z",
        "LinkedIn",
        "notifications-noreply@linkedin.com",
        "9 searches",
        primary=0,
    )
    mail_row(conn, "d", "2026-12-04T10:00:00Z", "Other", "news@notlinkedin.com", "Not it")
    panel = pages.linkedin_panel(conn, now, UTC)
    assert [(r["kind"], r["text"], r["when"]) for r in panel["rows"]] == [
        ("Invitation", "Connect", "14:00"),
        ("Message", "A message", "Thu"),
        ("Notice", "9 searches", "Tue"),
    ]
    assert panel["new"] == 2


def test_models_today_add_up_accounts_and_name_who_ran_them(conn):
    usage(conn, "2026-12-04", cost=1, account="W", model="opus", key="w1")
    usage(conn, "2026-12-04", cost=1, account="W", model="opus", key="w2")
    usage(conn, "2026-12-04", cost=1, account="A", model="opus")
    usage(conn, "2026-12-04", cost=0, agent="opencode", account="default", model="nvidia/x")
    usage(conn, "2026-12-03", cost=1, model="yesterday")
    assert [
        (m["model"], m["via"], m["tokens"], m["width"]) for m in pages.models_today(conn, DAY)
    ] == [
        ("opus", "Claude W, Claude A", "18.0k", 100.0),
        ("nvidia/x", "OpenRouter", "6.0k", 33.3),
    ]


def test_the_bar_counts_what_needs_you_and_presses_for_mail_and_school_work_due(conn, now):
    quota(conn, "claude", "A", "weekly", 10080, 92.0, "2026-12-07T10:00:00Z")
    school_item(conn, "test", "History", "2026-12-12")
    calm = pages.bar(conn, now, UTC)
    assert (calm["count"], calm["pressing"]) == (2, False)
    assert calm["lines"] == [
        "Plan quota: Claude A week at 92% (resets Mon 10:00)",
        "Test: History (Sat 12 Dec)",
    ]
    school_item(conn, "test", "Math", "2026-12-05")
    assert pages.bar(conn, now, UTC)["pressing"]
    for n in range(6):
        school_item(conn, "assignment", f"Subject {n}", "2026-12-10")
    crowded = pages.bar(conn, now, UTC)
    assert crowded["count"] == 9 and crowded["lines"][-1] == "and 3 more"
    assert len(crowded["lines"]) == 7


def test_plan_page_lists_tasks_goals_and_board_columns(conn, now):
    from overview.config import Goal

    tasks.add(conn, "Write it", now, due=now.date())
    page = pages.plan_page(conn, now, [Goal("Finals", day=now.date() + timedelta(days=10))], UTC)

    assert [(r["kind"], r["name"], r["due_word"]) for r in page["rows"]] == [
        ("task", "Write it", "today"),
        ("goal", "Finals", "14 Dec"),
    ]
    assert [(c["key"], len(c["rows"])) for c in page["columns"]] == [
        ("today", 1),
        ("week", 0),
        ("running", 1),
        ("later", 0),
    ]


def test_quota_rows_carry_the_five_hour_window_for_the_hairline(conn, now):
    quota(conn, "claude", "A", "session", 300, 88.0, "2026-12-04T16:00:00Z")
    quota(conn, "claude", "A", "weekly", 10080, 40.0, "2026-12-07T10:00:00Z")
    quota(conn, "codex", "default", "weekly", 10080, 40.0, "2026-12-05T01:00:00Z")
    rows = {r["name"]: r for r in pages.quota_rows(conn, now, UTC)}
    assert rows["Claude A"]["session"] == {
        "used": 88.0,
        "hot": True,
        "title": "5-hour window 88% until 16:00",
    }
    assert rows["Codex"]["session"] is None
