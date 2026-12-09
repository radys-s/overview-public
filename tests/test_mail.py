import imaplib
from dataclasses import replace
from datetime import timedelta

import pytest

from overview.collectors import NotSetUp, mail
from overview.config import Config, ConfigError, MailAccount, parse_config

ME = "me@example.org"
PASSWORD = "abcd efgh ijkl mnop"


def header(sender: str, to: str = ME, subject: str = "Hello", extra: str = "") -> bytes:
    return f"From: {sender}\r\nTo: {to}\r\nSubject: {subject}\r\n{extra}\r\n".encode()


class FakeImap:
    """Answers like imaplib.IMAP4_SSL does, from (uid, flags, days ago, header) messages."""

    def __init__(
        self,
        now,
        messages,
        primary=None,
        password=PASSWORD,
        flags_after=(),
        tabs=None,
        threads=None,
    ):
        self.now = now
        self.threads = threads or {}
        self.messages = messages
        self.tabs = {**(tabs or {}), "primary": primary or []}
        self.password = password
        self.flags_after = flags_after
        self.fetch_specs: list[str] = []
        self.logged_out = False

    def login(self, user, password):
        if password != self.password:
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
        return "OK", [b"Logged in"]

    def select(self, mailbox, readonly=False):
        assert (mailbox, readonly) == ("INBOX", True)
        return "OK", [str(len(self.messages)).encode()]

    def response(self, code):
        return code, [b"777"]

    def uid(self, command, *args):
        if command == "SEARCH":
            if "X-GM-RAW" in args:
                tab = args[args.index("X-GM-RAW") + 1].strip('"').removeprefix("category:")
                return "OK", [" ".join(self.tabs.get(tab, [])).encode()]
            return "OK", [" ".join(m[0] for m in self.messages).encode()]
        assert command == "FETCH"
        self.fetch_specs.append(args[1])
        wanted = args[0].split(",")
        data = []
        for n, (uid, flags, days_ago, head) in enumerate(self.messages, 1):
            if uid not in wanted:
                continue
            when = (self.now - timedelta(days=days_ago)).strftime("%d-%b-%Y %H:%M:%S +0000")
            flag_text = f"FLAGS ({' '.join(flags)})"
            if uid in self.threads and "X-GM-THRID" in args[1]:
                flag_text = f"X-GM-THRID {self.threads[uid]} {flag_text}"
            literal = f"BODY[HEADER.FIELDS ({mail.FIELDS})] {{{len(head)}}}"
            if uid in self.flags_after:
                meta = f'{n} (UID {uid} INTERNALDATE "{when}" {literal}'
                data += [(meta.encode(), head), f" {flag_text})".encode()]
            else:
                meta = f'{n} (UID {uid} {flag_text} INTERNALDATE "{when}" {literal}'
                data += [(meta.encode(), head), b")"]
        return "OK", data

    def logout(self):
        self.logged_out = True


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path, mail_accounts=(MailAccount("work", ME),))


@pytest.fixture
def inbox(now):
    return FakeImap(
        now,
        [
            (
                "11",
                [],
                3,
                header("Alex Novák <alex@example.org>", subject="=?utf-8?q?Faktura_za_listopad?="),
            ),
            (
                "12",
                [],
                1,
                header("Shop <news@shop.example>", extra="List-Unsubscribe: <mailto:x>\r\n"),
            ),
            ("13", ["\\Seen", "\\Answered"], 2, header("Jana <jana@example.org>")),
            (
                "14",
                ["\\Flagged", "\\Seen"],
                5,
                header("GitHub <noreply@github.com>", subject="Review requested"),
            ),
            ("15", [], 1, header("Jana <jana@example.org>", to="team@example.org")),
            ("16", [], 10, header("Old <old@example.org>")),
            ("17", [], 1, header(f"Me <{ME}>", to=ME, subject="Note to self")),
            ("18", [], 2, header("Ad <deals@example.org>", subject="Sale")),
        ],
        primary=["11", "13", "14", "15", "16", "17"],
        tabs={"promotions": ["18"]},
        flags_after=("13",),
        threads={"11": "1711111111111111111", "13": "255"},
    )


def collect(conn, cfg, now, box, stored=PASSWORD, forgotten=None):
    return mail.collect(
        conn,
        cfg,
        now,
        connect=lambda host: box,
        secret=lambda name: stored,
        forget=(forgotten.append if forgotten is not None else lambda name: None),
    )


def test_only_header_fields_are_fetched_and_nothing_is_marked_read(conn, cfg, now, inbox):
    collect(conn, cfg, now, inbox)
    assert inbox.fetch_specs and all("BODY.PEEK[HEADER.FIELDS (" in s for s in inbox.fetch_specs)
    assert not any("RFC822" in s or "BODY[]" in s or "BODY.PEEK[]" in s for s in inbox.fetch_specs)
    assert inbox.logged_out


def test_what_needs_an_answer(conn, cfg, now, inbox):
    stats = collect(conn, cfg, now, inbox)
    assert (stats.rows_read, stats.rows_changed) == (8, 8)
    waiting = [(r["sender"], r["subject"]) for r in mail.waiting(conn, now)]
    # 11: a person, to me, Primary. 14: a robot, but starred. Not: a list (12), answered
    # (13, its flags after the header), not to me (15), older than a week (16), my own
    # (17), outside Primary (18).
    assert waiting == [("Alex Novák", "Faktura za listopad"), ("GitHub", "Review requested")]
    assert mail.answer_line(conn, now) == (
        "Mail to answer: Alex Novák (work): Faktura za listopad; GitHub (work): Review requested."
    )
    assert mail.answer_line(conn, now, limit=1).endswith("; and 1 more.")


def test_each_message_keeps_the_gmail_tab_that_holds_it(conn, cfg, now, inbox):
    collect(conn, cfg, now, inbox)
    rows = conn.execute("SELECT message_key, tab FROM mail_messages").fetchall()
    tabs = {key.rsplit(":", 1)[1]: tab for key, tab in rows}
    # 18 is in Promotions, 12 in no tab, the rest in Primary.
    assert (tabs.pop("18"), tabs.pop("12")) == ("promotions", None)
    assert set(tabs.values()) == {"primary"}


def test_a_gmail_message_links_to_its_conversation_in_its_own_account(conn, cfg, now, inbox):
    collect(conn, cfg, now, inbox)
    assert all("X-GM-THRID" in spec for spec in inbox.fetch_specs)
    rows = conn.execute("SELECT message_key, link FROM mail_messages").fetchall()
    links = {key.rsplit(":", 1)[1]: link for key, link in rows}
    start = "https://mail.google.com/mail/u/?authuser=me%40example.org#all/"
    # The id in hex, as Gmail's address bar writes it; 13 has its flags after the header.
    assert (links.pop("11"), links.pop("13")) == (start + "17bf167d5d0071c7", start + "ff")
    assert set(links.values()) == {None}


def test_another_mail_server_is_not_asked_for_gmail_ids(conn, cfg, now, inbox):
    elsewhere = replace(cfg, mail_accounts=(MailAccount("work", ME, "imap.example.org"),))
    collect(conn, elsewhere, now, inbox)
    assert not any("X-GM" in spec for spec in inbox.fetch_specs)
    assert conn.execute("SELECT count(link) FROM mail_messages").fetchone()[0] == 0


def test_collecting_twice_changes_nothing_and_the_inbox_is_mirrored(conn, cfg, now, inbox):
    collect(conn, cfg, now, inbox)
    again = collect(conn, cfg, now, inbox)
    assert again.rows_changed == 0
    inbox.messages = [m for m in inbox.messages if m[0] != "11"]
    collect(conn, cfg, now, inbox)
    assert [r["subject"] for r in mail.waiting(conn, now)] == ["Review requested"]


def test_a_refused_login_removes_the_password_and_fails_the_run(conn, cfg, now, inbox):
    forgotten = []
    with pytest.raises(mail.MailError, match="no account could be read"):
        collect(conn, cfg, now, inbox, stored="wrong", forgotten=forgotten)
    assert forgotten == ["mail-work"]
    error = conn.execute("SELECT error FROM collector_runs").fetchone()[0]
    assert "login refused" in error and "wrong" not in error


@pytest.mark.parametrize(
    "failure",
    [
        imaplib.IMAP4.abort("socket error: EOF"),
        imaplib.IMAP4.abort("[UNAVAILABLE] Server shutting down"),
        imaplib.IMAP4.error(b"[UNAVAILABLE] Temporary System Problem.  Try again later"),
        imaplib.IMAP4.error(b"[ALERT] Too many simultaneous connections. (Failure)"),
        imaplib.IMAP4.error("LOGIN command error: BAD [b'Invalid arguments']"),
        UnicodeEncodeError("ascii", "heslo-\u010d", 6, 7, "ordinal not in range(128)"),
    ],
)
def test_a_login_that_breaks_or_meets_a_busy_server_keeps_the_password(
    conn, cfg, now, inbox, failure
):
    def login(user, password):
        raise failure

    inbox.login = login
    forgotten = []
    with pytest.raises(mail.MailError, match="no account could be read"):
        collect(conn, cfg, now, inbox, forgotten=forgotten)
    assert forgotten == []
    error = conn.execute("SELECT error FROM collector_runs").fetchone()[0]
    assert "password was removed" not in error and "codec" not in error


def test_a_verdict_on_the_password_wins_over_try_again(conn, cfg, now, inbox):
    def login(user, password):
        raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Authentication failed, try again")

    inbox.login = login
    forgotten = []
    with pytest.raises(mail.MailError):
        collect(conn, cfg, now, inbox, forgotten=forgotten)
    assert forgotten == ["mail-work"]


def test_a_network_error_keeps_the_password(conn, cfg, now, inbox):
    def broken(host):
        raise ConnectionRefusedError("refused")

    forgotten = []
    with pytest.raises(mail.MailError, match="cannot connect"):
        mail.collect(
            conn, cfg, now, connect=broken, secret=lambda n: PASSWORD, forget=forgotten.append
        )
    assert forgotten == []


def test_an_account_dropped_while_every_account_fails_leaves_the_table_too(
    conn, cfg, tmp_path, now, inbox
):
    two = replace(cfg, mail_accounts=(*cfg.mail_accounts, MailAccount("personal", "p@x.org")))
    collect(conn, two, now, inbox)

    def broken(host):
        raise ConnectionRefusedError("refused")

    with pytest.raises(mail.MailError, match="no account could be read"):
        mail.collect(conn, cfg, now, connect=broken, secret=lambda n: PASSWORD)
    accounts = {row[0] for row in conn.execute("SELECT DISTINCT account FROM mail_messages")}
    assert accounts == {"work"}


def test_an_account_without_a_password_is_noted_and_none_at_all_is_not_set_up(
    conn, tmp_path, now, inbox
):
    two = Config(
        data_dir=tmp_path,
        mail_accounts=(MailAccount("work", ME), MailAccount("personal", "p@example.org")),
    )
    stats = mail.collect(
        conn,
        two,
        now,
        connect=lambda host: inbox,
        secret=lambda name: PASSWORD if name == "mail-work" else None,
    )
    assert stats.notes == ["personal: no password stored"]
    with pytest.raises(NotSetUp):
        mail.collect(conn, two, now, connect=lambda host: inbox, secret=lambda name: None)


def test_a_name_with_a_comma_keeps_its_sender_and_recipients():
    head = header(
        "=?utf-8?q?Nov=C3=A1k=2C_Jan?= <jan@example.org>",
        to=f'"Team, All" <team@example.org>, =?utf-8?q?Tom=C3=A1=C5=A1=2C_R?= <{ME}>',
    )
    payload = mail.describe(head, set(), ME)
    assert (payload["sender"], payload["sender_address"]) == ("Novák, Jan", "jan@example.org")
    assert payload["to_me"]


def test_config_reads_mail_accounts(tmp_path):
    cfg = parse_config({"mail_accounts": [{"name": "personal", "address": ME}]}, tmp_path)
    assert cfg.mail_accounts == (MailAccount("personal", ME, "imap.gmail.com"),)
    with pytest.raises(ConfigError, match=r"mail_accounts\[0\]\.name"):
        parse_config({"mail_accounts": [{"name": "Personal Mail", "address": ME}]}, tmp_path)
    # [mail_accounts] instead of [[mail_accounts]]: one table, not a list of them.
    with pytest.raises(ConfigError, match="mail_accounts must be a list of tables"):
        parse_config({"mail_accounts": {"name": "personal", "address": ME}}, tmp_path)
    with pytest.raises(ConfigError, match=r"mail_accounts\[0\]\.address"):
        parse_config({"mail_accounts": [{"name": "personal", "address": "me"}]}, tmp_path)
