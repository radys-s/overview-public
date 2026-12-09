"""Mail: what needs an answer, from the headers of each account's inbox.

Read over IMAP with an app password kept in the keyring as `mail-<account>`. Only header
fields (sender, recipients, subject, list markers) and flags are fetched, with BODY.PEEK so
nothing is marked as read; message bodies are never downloaded. The headers of the last
two weeks stay in the local database, mirror the inbox (archived mail leaves) and are
sent nowhere. A refused login removes the stored password, so a wrong one is not tried
again every quarter hour; a login that breaks off or meets a busy server keeps it.

A message needs an answer when a person wrote it to you directly (not a list, newsletter
or robot; in Gmail, in the Primary tab), in the last week, and you have not answered; or
when you starred it and have not answered.
"""

from __future__ import annotations

import email
import email.header
import email.policy
import imaplib
import json
import re
import sqlite3
import ssl
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from email.utils import getaddresses, parseaddr
from urllib.parse import quote

from overview import secrets
from overview.collectors import NotSetUp, RunStats, iso, recorded_run, upsert_raw
from overview.config import Config, MailAccount

SOURCE = "mail"
WINDOW = timedelta(days=14)
RECENT = timedelta(days=7)
MAX_MESSAGES = 500
CHUNK = 100
FIELDS = "FROM TO CC SUBJECT LIST-ID LIST-UNSUBSCRIBE PRECEDENCE AUTO-SUBMITTED"
# Gmail's inbox tabs, searched one by one: a message takes the first that holds it.
TABS = ("primary", "social", "promotions", "updates", "forums")
ROBOT = re.compile(
    r"^(no-?reply|do-?not-?reply|notifications?|notify|mailer-daemon|postmaster|bounces?)\b",
    re.I,
)
SUBJECT_MAX = 50
# What a failed LOGIN says. A verdict on the credentials wins; otherwise a busy server
# (RFC 5530 codes, Gmail's wording) or BAD, a command the server did not understand, says
# nothing about the password.
VERDICT = re.compile(r"\[(AUTHENTICATIONFAILED|AUTHORIZATIONFAILED|EXPIRED)\]", re.I)
NO_VERDICT = re.compile(
    r"\[(UNAVAILABLE|INUSE|LIMIT|SERVERBUG)\]|command error: BAD|too many|try again|temporar",
    re.I,
)

Connect = Callable[[str], imaplib.IMAP4]
Secret = Callable[[str], str | None]
Forget = Callable[[str], None]


class MailError(RuntimeError):
    """An account could not be read."""


class LoginRefused(Exception):
    """The server refused the address and password. Not an OSError on purpose: network
    errors must never be mistaken for it, since it removes the stored password."""


def secret_name(account: MailAccount) -> str:
    return f"mail-{account.name}"


def connect(host: str) -> imaplib.IMAP4:
    return imaplib.IMAP4_SSL(host, 993, ssl_context=ssl.create_default_context(), timeout=30)


def _own(address: str) -> str:
    """An address without its +tag, lowercase: a+news@x.org is a@x.org."""
    local, _, domain = address.lower().partition("@")
    return f"{local.split('+')[0]}@{domain}"


def thread_link(address: str, thread: str | None) -> str | None:
    """The conversation in Gmail's own window, in the account that holds it. Gmail's
    address bar names a conversation by its X-GM-THRID in hex."""
    if not thread:
        return None
    return f"https://mail.google.com/mail/u/?authuser={quote(address)}#all/{int(thread):x}"


def parse_fetch(data: Iterable) -> list[tuple[str, set[str], str | None, str | None, bytes]]:
    """(uid, flags, internal date, Gmail thread id, header bytes) per message of a UID
    FETCH answer.

    Servers put FLAGS before or after the header literal, so both parts are read.
    """
    found = []
    parts = list(data)
    for i, part in enumerate(parts):
        if not isinstance(part, tuple):
            continue
        meta = part[0]
        if i + 1 < len(parts) and isinstance(parts[i + 1], bytes):
            meta += parts[i + 1]
        text = meta.decode("ascii", "replace")
        uid = re.search(r"\bUID (\d+)", text)
        if not uid:
            continue
        flags = re.search(r"\bFLAGS \(([^)]*)\)", text)
        when = re.search(r'\bINTERNALDATE "([^"]+)"', text)
        thread = re.search(r"\bX-GM-THRID (\d+)", text)
        found.append(
            (
                uid.group(1),
                set(flags.group(1).split()) if flags else set(),
                when.group(1) if when else None,
                thread.group(1) if thread else None,
                part[1],
            )
        )
    return found


def _received(internal: str | None) -> str | None:
    if not internal:
        return None
    try:
        return iso(datetime.strptime(internal.strip(), "%d-%b-%Y %H:%M:%S %z"))
    except ValueError:
        return None


def describe(header: bytes, flags: set[str], own: str) -> dict:
    """What the dashboard keeps of one message: no body, no other recipients."""
    # Raw UTF-8 headers (RFC 6532) are common; encoded words are decoded below either way.
    msg = email.message_from_string(header.decode("utf-8", "replace"), policy=email.policy.compat32)

    def raw(name: str) -> str:
        return " ".join(str(msg.get(name) or "").split())

    def decoded(value: str) -> str:
        try:
            value = str(email.header.make_header(email.header.decode_header(value)))
        except (ValueError, LookupError):
            pass
        return " ".join(value.split())

    def text(name: str) -> str:
        return decoded(raw(name))

    # Addresses are parsed before encoded words are decoded: the comma in a decoded name
    # such as "Novák, Jan" would split the address.
    name, address = parseaddr(raw("From"))
    name = decoded(name)
    recipients = {_own(a) for _, a in getaddresses([raw("To"), raw("Cc")]) if a}
    precedence = text("Precedence").lower()
    automatic = text("Auto-Submitted").lower()
    bulk = (
        bool(text("List-Id") or text("List-Unsubscribe"))
        or precedence in ("bulk", "list", "junk")
        or (automatic not in ("", "no"))
        or bool(ROBOT.match(address.split("@")[0]))
    )
    return {
        "sender": name or address or "(unknown)",
        "sender_address": address.lower(),
        "subject": text("Subject") or "(no subject)",
        "to_me": own in recipients,
        "from_me": _own(address) == own if address else False,
        "bulk": bulk,
        "unread": "\\Seen" not in flags,
        "answered": "\\Answered" in flags,
        "flagged": "\\Flagged" in flags,
    }


def _search(box: imaplib.IMAP4, *criteria: str) -> list[str]:
    status, data = box.uid("SEARCH", *criteria)
    if status != "OK":
        raise MailError(f"search refused: {status}")
    return data[0].decode().split() if data and data[0] else []


def read_account(
    account: MailAccount, password: str, now: datetime, connect: Connect = connect
) -> list[tuple[str, dict]]:
    """(key, payload) for every inbox message of the window. Raises MailError, or
    LoginRefused."""
    try:
        box = connect(account.host)
    except (OSError, imaplib.IMAP4.error) as exc:
        raise MailError(f"{account.name}: cannot connect ({type(exc).__name__})") from None
    try:
        try:
            box.login(account.address, password)
        except imaplib.IMAP4.abort:
            # A dropped connection or a BYE (abort is a subclass of error): no answer at all.
            raise MailError(f"{account.name}: the connection broke off at login") from None
        except imaplib.IMAP4.error as exc:
            if NO_VERDICT.search(str(exc)) and not VERDICT.search(str(exc)):
                raise MailError(f"{account.name}: the server did not take a login now") from None
            raise LoginRefused(account.name) from None
        except UnicodeError:
            # imaplib sends LOGIN as ASCII, and the codec's message quotes the character.
            raise MailError(f"{account.name}: the password is not plain ASCII") from None
        status, _ = box.select("INBOX", readonly=True)
        if status != "OK":
            raise MailError(f"{account.name}: no inbox")
        _, validity = box.response("UIDVALIDITY")
        uidvalidity = validity[0].decode() if validity and validity[0] else "0"
        since = (now - WINDOW).strftime("%d-%b-%Y")
        uids = _search(box, "SINCE", since)[-MAX_MESSAGES:]
        tabs: dict[str, str] | None = None
        if account.host.endswith("gmail.com"):
            tabs = {}
            for tab in TABS:
                for uid in _search(box, "X-GM-RAW", f'"category:{tab}"', "SINCE", since):
                    tabs.setdefault(uid, tab)
        own = _own(account.address)
        wanted = "UID FLAGS INTERNALDATE" + (" X-GM-THRID" if tabs is not None else "")
        found = []
        for i in range(0, len(uids), CHUNK):
            chunk = ",".join(uids[i : i + CHUNK])
            status, data = box.uid(
                "FETCH", chunk, f"({wanted} BODY.PEEK[HEADER.FIELDS ({FIELDS})])"
            )
            if status != "OK":
                raise MailError(f"{account.name}: fetch refused")
            for uid, flags, internal, thread, header in parse_fetch(data):
                received = _received(internal)
                if received is None:
                    continue
                payload = describe(header, flags, own)
                payload.update(
                    account=account.name,
                    received_at=received,
                    primary_tab=None if tabs is None else tabs.get(uid) == "primary",
                    tab=None if tabs is None else tabs.get(uid),
                    link=thread_link(account.address, thread),
                )
                found.append((f"{account.name}:{uidvalidity}:{uid}", payload))
        return found
    except (OSError, imaplib.IMAP4.error) as exc:
        raise MailError(f"{account.name}: {type(exc).__name__}") from None
    finally:
        try:
            box.logout()
        except (OSError, imaplib.IMAP4.error):
            pass


def collect(
    conn: sqlite3.Connection,
    cfg: Config,
    now: datetime,
    connect: Connect = connect,
    secret: Secret = secrets.lookup,
    forget: Forget = secrets.forget,
) -> RunStats:
    ready = [(a, secret(secret_name(a))) for a in cfg.mail_accounts]
    ready = [(a, password) for a, password in ready if password]
    if not ready:
        raise NotSetUp("no mail account with a password: run `overview secret list`")
    with recorded_run(conn, SOURCE, now) as stats:
        for account in cfg.mail_accounts:
            if account not in [a for a, _ in ready]:
                stats.notes.append(f"{account.name}: no password stored")
        failed = 0
        for account, password in ready:
            try:
                found = read_account(account, password, now, connect)
            except LoginRefused:
                forget(secret_name(account))
                stats.notes.append(
                    f"{account.name}: login refused; the stored password was removed,"
                    f" store a new app password with `overview secret set {secret_name(account)}`"
                )
                failed += 1
                continue
            except MailError as exc:
                stats.notes.append(str(exc))
                failed += 1
                continue
            stats.rows_read += len(found)
            keys = set()
            for key, payload in found:
                keys.add(key)
                stats.rows_changed += upsert_raw(conn, SOURCE, key, payload, now)
            stats.rows_changed += _drop_others(conn, account.name, keys)
        stats.rows_changed += _drop_accounts(conn, [a.name for a in cfg.mail_accounts])
        # Rebuilt before a failure is raised, so a dropped account leaves the table too.
        derive(conn)
        if failed == len(ready):
            raise MailError("no account could be read: " + "; ".join(stats.notes))
    return stats


def _drop_others(conn: sqlite3.Connection, account: str, keys: set[str]) -> int:
    """The inbox is mirrored: what left it (archived, deleted, too old) leaves here too."""
    stored = conn.execute(
        "SELECT ext_key FROM raw_events WHERE source = ? AND ext_key LIKE ?",
        (SOURCE, f"{account}:%"),
    ).fetchall()
    gone = [(SOURCE, row[0]) for row in stored if row[0] not in keys]
    conn.executemany("DELETE FROM raw_events WHERE source = ? AND ext_key = ?", gone)
    return len(gone)


def _drop_accounts(conn: sqlite3.Connection, names: list[str]) -> int:
    marks = ",".join("?" * len(names))
    return conn.execute(
        f"DELETE FROM raw_events WHERE source = ? AND json_extract(payload, '$.account')"
        f" NOT IN ({marks})",
        (SOURCE, *names),
    ).rowcount


def derive(conn: sqlite3.Connection) -> int:
    """Rebuild mail_messages from raw_events. Returns the number of rows written."""
    rows = []
    for raw in conn.execute(
        "SELECT ext_key, payload FROM raw_events WHERE source = ?", (SOURCE,)
    ).fetchall():
        p = json.loads(raw["payload"])
        primary = p["primary_tab"]
        rows.append(
            (
                raw["ext_key"],
                p["account"],
                p["received_at"],
                p["sender"],
                p["sender_address"],
                p["subject"],
                int(p["to_me"]),
                int(p["from_me"]),
                int(p["bulk"]),
                int(p["unread"]),
                int(p["answered"]),
                int(p["flagged"]),
                None if primary is None else int(primary),
                p.get("tab"),
                p.get("link"),
            )
        )
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM mail_messages")
        conn.executemany(
            "INSERT INTO mail_messages (message_key, account, received_at, sender,"
            " sender_address, subject, to_me, from_me, bulk, unread, answered, flagged,"
            " primary_tab, tab, link) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(rows)


def waiting(conn: sqlite3.Connection, now: datetime) -> list[sqlite3.Row]:
    """Messages that need an answer, newest first (see the module docstring)."""
    return conn.execute(
        "SELECT * FROM mail_messages WHERE answered = 0 AND from_me = 0 AND ("
        " (bulk = 0 AND to_me = 1 AND coalesce(primary_tab, 1) = 1 AND received_at >= ?)"
        " OR flagged = 1) ORDER BY received_at DESC, message_key",
        (iso(now - RECENT),),
    ).fetchall()


def _short(text: str) -> str:
    return text if len(text) <= SUBJECT_MAX else text[: SUBJECT_MAX - 1].rstrip() + "…"


def answer_line(conn: sqlite3.Connection, now: datetime, limit: int = 3) -> str | None:
    """ "Mail to answer: Alex (work): Invoice; Jana (personal): Saturday?; and 2 more." """
    rows = waiting(conn, now)
    if not rows:
        return None
    named = [f"{r['sender']} ({r['account']}): {_short(r['subject'])}" for r in rows[:limit]]
    more = f"; and {len(rows) - limit} more" if len(rows) > limit else ""
    return f"Mail to answer: {'; '.join(named)}{more}."
