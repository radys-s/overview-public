from datetime import UTC, datetime, timedelta

from overview import habits, notify, tasks
from overview.collectors import iso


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


def test_a_fresh_mail_gives_one_notice_with_its_link_or_gmail_fallback(conn, now):
    fresh = iso(now - timedelta(hours=2))
    stale = iso(now - timedelta(hours=19))
    mail_row(
        conn,
        "m1",
        fresh,
        "Alice",
        "alice@example.com",
        "Lunch",
        link="https://mail.google.com/mail/u/0/#inbox/m1",
    )
    mail_row(conn, "m2", fresh, "Bob", "bob@example.com", "Notes", link=None)
    mail_row(conn, "m3", stale, "Carol", "carol@example.com", "Old thread")

    notices = notify.due(conn, now, UTC)

    assert len(notices) == 2
    by_key = {n.keys: n for n in notices}
    first = by_key[("mail|m1",)]
    assert first.title == "Mail from Alice"
    assert first.body == "Lunch (gmail)"
    assert first.link == "https://mail.google.com/mail/u/0/#inbox/m1"
    assert first.button == "Open in Gmail"

    second = by_key[("mail|m2",)]
    assert second.title == "Mail from Bob"
    assert second.body == "Notes (gmail)"
    assert second.link == "https://mail.google.com/"
    assert second.button == "Open in Gmail"


def test_more_than_three_mails_combine_into_one_notice(conn, now):
    fresh = iso(now - timedelta(hours=1))
    for i, sender in enumerate(("Alice", "Bob", "Carol", "Dave"), start=1):
        mail_row(conn, f"m{i}", fresh, sender, f"{sender.lower()}@example.com", f"Subj {i}")

    notices = notify.due(conn, now, UTC)

    assert len(notices) == 1
    notice = notices[0]
    assert set(notice.keys) == {"mail|m1", "mail|m2", "mail|m3", "mail|m4"}
    assert notice.title == "4 mails to answer"
    assert notice.body == "Alice, Bob, Carol and 1 more"
    assert notice.link == "https://mail.google.com/"


def test_a_mail_is_said_once_and_its_button_opens_the_conversation(conn, now):
    fresh = iso(now - timedelta(hours=1))
    mail_row(
        conn,
        "m1",
        fresh,
        "Alice",
        "alice@example.com",
        "Pressed",
        link="https://mail.google.com/mail/u/0/#inbox/m1",
    )
    mail_row(
        conn,
        "m2",
        fresh,
        "Bob",
        "bob@example.com",
        "Dismissed",
        link="https://mail.google.com/mail/u/0/#inbox/m2",
    )

    shown = []
    opened = []

    def fake_show(notice):
        shown.append(notice)
        return notice.keys == ("mail|m1",)

    count = notify.run(conn, now, UTC, show=fake_show, open_link=opened.append)

    assert count == 2
    assert len(shown) == 2
    assert opened == ["https://mail.google.com/mail/u/0/#inbox/m1"]

    shown.clear()
    opened.clear()
    assert notify.run(conn, now, UTC, show=fake_show, open_link=opened.append) == 0
    assert shown == []
    assert opened == []


def test_a_notice_that_could_not_be_shown_is_tried_again_next_run(conn, now):
    mail_row(conn, "m1", iso(now - timedelta(hours=1)), "Alice", "a@example.com", "Hello")
    shown = []

    def fail_show(notice):
        shown.append(notice)
        return None

    assert notify.run(conn, now, UTC, show=fail_show, open_link=lambda _: None) == 0
    assert len(shown) == 1

    assert notify.run(conn, now, UTC, show=lambda n: False, open_link=lambda _: None) == 1


def test_quiet_hours_hold_notices_until_seven(conn):
    at_22 = datetime(2026, 12, 4, 22, 0, tzinfo=UTC)
    at_0659 = datetime(2026, 12, 5, 6, 59, tzinfo=UTC)
    at_0700 = datetime(2026, 12, 5, 7, 0, tzinfo=UTC)
    mail_row(conn, "m1", iso(at_0659 - timedelta(hours=1)), "Alice", "a@example.com", "Morning")
    shown = []

    assert notify.run(conn, at_22, UTC, show=shown.append, open_link=lambda _: None) == 0
    assert notify.run(conn, at_0659, UTC, show=shown.append, open_link=lambda _: None) == 0
    assert shown == []

    assert notify.run(conn, at_0700, UTC, show=lambda n: False, open_link=lambda _: None) == 1


def test_close_the_day_notice_timing_and_open_tasks_count(conn):
    before = datetime(2026, 12, 4, 17, 59, tzinfo=UTC)
    at_18 = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)
    after_midnight = datetime(2026, 12, 5, 1, 0, tzinfo=UTC)

    assert notify.due(conn, before, UTC) == []
    assert notify.due(conn, after_midnight, UTC) == []

    notices = notify.due(conn, at_18, UTC)
    assert len(notices) == 1
    assert notices[0].keys == ("close|2026-12-04",)
    assert notices[0].title == "Time to close the day"
    assert notices[0].body == "Settle what is left and plan tomorrow."
    assert notices[0].link is None
    assert notices[0].button == "Open Overview"

    today = at_18.date()
    first = tasks.parse_entry("Send report @today", today)
    tasks.add(conn, first.title, at_18, due=first.due)
    tasks.add(conn, "Overdue task", at_18, due=today - timedelta(days=1))

    with_tasks = notify.due(conn, at_18, UTC)
    assert len(with_tasks) == 1
    assert with_tasks[0].body.startswith("2 tasks due are still open. ")


def test_unanswered_habit_notice_at_21_disappears_when_answered(conn):
    at_21 = datetime(2026, 12, 4, 21, 0, tzinfo=UTC)
    today = at_21.date()
    habits.start_challenge(conn, "90-day challenge", today)
    habit_id = habits.add(conn, "No scrolling", challenge="90-day challenge")

    notices = [n for n in notify.due(conn, at_21, UTC) if n.keys == ("habits|2026-12-04",)]
    assert len(notices) == 1
    assert notices[0].title == "No scrolling is not answered"

    habits.answer(conn, habits.get(conn, habit_id), today, True, at_21, today)
    after = [n for n in notify.due(conn, at_21, UTC) if n.keys == ("habits|2026-12-04",)]
    assert after == []


def test_plan_quota_notices_for_used_up_and_unused_windows(conn, now):
    quota(conn, "claude", "A", "week", 10080, 100.0, "2026-12-07T10:00:00Z")
    quota(conn, "claude", "B", "week", 10080, 92.0, "2026-12-07T10:00:00Z")
    quota(conn, "codex", "default", "weekly", 10080, 40.0, "2026-12-05T10:00:00Z")
    quota(conn, "gemini", "default", "weekly", 10080, 80.0, "2026-12-05T10:00:00Z")

    notices = notify.due(conn, now, UTC)

    assert len(notices) == 2
    by_title = {n.title: n for n in notices}
    assert by_title["Claude A week is used up"].body == "It resets Mon 10:00."
    assert "Codex week: 60% unused" in by_title


def test_more_than_three_plan_notices_combine_into_one(conn, now):
    for acct in ("A", "B", "C", "D"):
        quota(conn, "claude", acct, "week", 10080, 100.0, "2026-12-07T10:00:00Z")

    notices = notify.due(conn, now, UTC)

    assert len(notices) == 1
    assert notices[0].title == "4 plans want a look"
    assert len(notices[0].keys) == 4


def test_old_notices_are_deleted_after_sixty_days(conn, now):
    conn.execute("INSERT INTO notices VALUES (?, ?)", ("old|1", iso(now - timedelta(days=61))))
    conn.execute("INSERT INTO notices VALUES (?, ?)", ("keep|1", iso(now - timedelta(days=59))))

    notify.run(conn, now, UTC, show=lambda _: False, open_link=lambda _: None)

    keys = {r[0] for r in conn.execute("SELECT notice_key FROM notices")}
    assert keys == {"keep|1"}
