"""School: announced tests and new grades from i4, a school intranet that several Czech schools run.

i4 has no programming interface and its login is home-made obfuscation, so the reader
drives the real page in a hidden Chromium (the installed one, through Playwright): it fills
in the login dialog, lets the page's own code sign in, asks the page's own request
function for the grades, and signs out. The password lives in the keyring as `i4`.

i4 locks the account, and the address, after repeated wrong passwords. So a refused login
removes the stored password at once: a wrong password is tried exactly once.

In i4 a test that a teacher announces is a placeholder grade ("oznámení testu") with a
topic and a date; once marked it turns into a real grade. The stored items mirror what i4
shows for both halves of the school year; a half whose request failed keeps its items, and
a half that has not started has none.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime, tzinfo

from overview import secrets
from overview.browser import CHROMIUM
from overview.collectors import NotSetUp, RunStats, recorded_run, upsert_raw
from overview.config import Config

SOURCE = "i4"
SECRET = "i4"
PERIODS = (1, 2)
REFUSED = ("denied", "account", "address")
WAIT_MS = 30_000

# Answers of the page's own request function, by school-year half.
Grades = dict[int, dict]
Browse = Callable[[str, str, str], Grades]
Secret = Callable[[str], str | None]
Forget = Callable[[str], None]

LOGIN_READY = (
    "() => window.Ext && Ext.ComponentQuery"
    " && Ext.ComponentQuery.query('[reference=btnLogin]').length > 0"
)
FILL_AND_SUBMIT = """([user, password]) => {
    const button = Ext.ComponentQuery.query('[reference=btnLogin]')[0];
    const dialog = button && button.up('window');
    if (!dialog || !dialog.lookup('txfUser') || !dialog.lookup('txfPassword')) return false;
    dialog.lookup('txfUser').setValue(user);
    dialog.lookup('txfPassword').setValue(password);
    button.click();
    return true;
}"""
ASK = """([command, extra, wait]) => new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('no answer in time')), wait);
    Support.Communication.async(Object.assign({command}, extra), {
        suppressDialog: true,
        success: (request, response) => { clearTimeout(timer); resolve(response); },
        failure: (request, message) => { clearTimeout(timer); reject(new Error(String(message))); },
    });
})"""


class I4Error(RuntimeError):
    """i4 could not be read."""


class LoginRefused(Exception):
    """i4 refused the user name and password, or locked the account or the address."""


def _is_login(response) -> bool:
    request = response.request
    return request.method == "POST" and "user.user.login" in (request.post_data or "")


def browse(url: str, user: str, password: str) -> Grades:
    """Sign in through the page, read the grades of both halves, sign out."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=CHROMIUM, headless=True)
            try:
                page = browser.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=WAIT_MS)
                page.wait_for_function(LOGIN_READY, timeout=WAIT_MS)
                try:
                    with page.expect_response(_is_login, timeout=WAIT_MS) as answer:
                        if not page.evaluate(FILL_AND_SUBMIT, [user, password]):
                            raise I4Error("i4: the login dialog has changed")
                    body = answer.value.json()
                except (PlaywrightError, ValueError) as exc:
                    # Never the message: it could quote what was typed.
                    raise I4Error(f"i4: the login step failed ({type(exc).__name__})") from None
                status = body.get("response", {}).get("login") if isinstance(body, dict) else None
                if status in REFUSED:
                    raise LoginRefused(status)
                if status != "success":
                    raise I4Error(f"i4: login answered {status or 'something unexpected'}")
                page.wait_for_function("() => Support.Data.uid > 0", timeout=WAIT_MS)
                try:
                    return _grades(page)
                finally:
                    try:
                        page.evaluate(ASK, ["user.user.logout", {}, WAIT_MS])
                    except PlaywrightError:
                        pass
            finally:
                browser.close()
    except PlaywrightError as exc:
        raise I4Error(f"i4: {str(exc).splitlines()[0][:120]}") from None


def _grades(page) -> Grades:
    """Every half of the school year, asked for the way the page asks.

    i4 refuses a grades request ("Přístup odepřen") until the grades module is open, which
    takes asking for its config, and rejects a half that has not started ("Neplatný
    argument"). The config names the current half; a later half is answered as empty.
    """
    from playwright.sync_api import Error as PlaywrightError

    try:
        module = page.evaluate(ASK, ["classification.module.config", {}, WAIT_MS])
    except PlaywrightError as exc:
        reason = str(exc).splitlines()[0][:80]
        raise I4Error(f"i4: the grades module did not open: {reason}") from None
    config = module.get("config") if isinstance(module, dict) else None
    current = config.get("period") if isinstance(config, dict) else None
    if current not in PERIODS:
        raise I4Error("i4: the grades module did not name the current half")
    asked = [p for p in PERIODS if p <= current]
    found: Grades = {p: {"items": []} for p in PERIODS if p > current}
    errors = []
    for period in asked:
        try:
            found[period] = page.evaluate(
                ASK, ["classification.show.my.grades", {"period": period}, WAIT_MS]
            )
        except PlaywrightError as exc:
            errors.append(f"half {period}: {str(exc).splitlines()[0][:80]}")
    if len(errors) == len(asked):
        raise I4Error("i4: no grades: " + "; ".join(errors))
    return found


def _day(value: object, tz: tzinfo | None) -> str | None:
    """i4 sends dates as JavaScript time (milliseconds); a date string is taken as is."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, UTC).astimezone(tz).date().isoformat()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            return None
    return None


def _digest(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def items(grades: Grades, tz: tzinfo | None = None) -> list[tuple[str, dict]]:
    """(key, payload) for every announced test and grade in the answers."""
    found: dict[str, dict] = {}
    for period, answer in sorted(grades.items()):
        for row in answer.get("items", []) if isinstance(answer, dict) else []:
            subject = row.get("subject") or {}
            name = " ".join(str(subject.get("name") or "?").split())
            sid = str(subject.get("sid") or name)
            for grade in row.get("grades") or []:
                if not isinstance(grade, dict):
                    continue
                kind = {"placeholder": "test", "common": "grade", "single": "grade"}.get(
                    grade.get("type")
                )
                day = _day(grade.get("date"), tz)
                if kind is None or day is None:
                    continue
                topic = " ".join(str(grade.get("content") or "").split())
                value = grade.get("value")
                base = f"{kind}:{period}:{sid}:{day}:{_digest(topic)}"
                key, n = base, 1
                while key in found:
                    n += 1
                    key = f"{base}#{n}"
                found[key] = {
                    "kind": kind,
                    "period": period,
                    "subject": name,
                    "topic": topic,
                    "day": day,
                    "value": None if kind == "test" or value is None else str(value),
                }
    return list(found.items())


def collect(
    conn: sqlite3.Connection,
    cfg: Config,
    now: datetime,
    browse: Browse = browse,
    secret: Secret = secrets.lookup,
    forget: Forget = secrets.forget,
    tz: tzinfo | None = None,
) -> RunStats:
    if not cfg.i4_user:
        raise NotSetUp('no i4 user: add `[i4] user = "..."` to the config')
    password = secret(SECRET)
    if not password:
        raise NotSetUp("no i4 password: run `overview secret set i4`")
    with recorded_run(conn, SOURCE, now) as stats:
        try:
            grades = browse(cfg.i4_url, cfg.i4_user, password)
        except LoginRefused as exc:
            forget(SECRET)
            raise I4Error(
                f"i4 refused the login ({exc}); the stored password was removed so it is not"
                " tried again: store the right one with `overview secret set i4`"
            ) from None
        found = items(grades, tz)
        stats.rows_read = len(found)
        keys = set()
        for key, payload in found:
            keys.add(key)
            stats.rows_changed += upsert_raw(conn, SOURCE, key, payload, now)
        # Only the halves that answered are mirrored: dropping the items of a half that
        # failed would bring them back as new grades on the next good run.
        stats.notes += [
            f"half {p} was not read; its items were kept" for p in PERIODS if p not in grades
        ]
        stored = conn.execute(
            "SELECT ext_key, json_extract(payload, '$.period') FROM raw_events WHERE source = ?",
            (SOURCE,),
        )
        gone = [
            (SOURCE, key)
            for key, period in stored.fetchall()
            if period in grades and key not in keys
        ]
        conn.executemany("DELETE FROM raw_events WHERE source = ? AND ext_key = ?", gone)
        stats.rows_changed += len(gone)
        derive(conn)
    return stats


def derive(conn: sqlite3.Connection) -> int:
    """Rebuild school_items (source i4) from raw_events. Returns the number of rows."""
    rows = []
    for raw in conn.execute(
        "SELECT ext_key, payload, first_seen_at FROM raw_events WHERE source = ?", (SOURCE,)
    ).fetchall():
        p = json.loads(raw["payload"])
        rows.append(
            (
                raw["ext_key"],
                SOURCE,
                p["kind"],
                p["subject"],
                p["topic"],
                p["day"],
                p["value"],
                raw["first_seen_at"],
            )
        )
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM school_items WHERE source = ?", (SOURCE,))
        conn.executemany(
            "INSERT INTO school_items (item_key, source, kind, subject, topic, day, value,"
            " first_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(rows)
