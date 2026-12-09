"""School Microsoft 365: Teams assignments, through a browser profile signed into once.

Reading a student's assignments through Microsoft's API needs the school administrator's
consent, which a student cannot ask for. So they are read the way the student sees them: a
dedicated Chromium profile keeps the school sign-in, and the reader opens Microsoft's Assignments
page in it, hidden, and keeps the three lists the page loads for itself: the classes, the
work coming up and the work past due. No app ID is borrowed and no token is taken out of
the browser. Whether the school's rules allow this is the user's call.

The stored assignments mirror the work in those lists that the student has not turned in. The
page loads only the first page of past-due work, so old unfinished work can be missing;
the brief shows a week of it at most.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, datetime, tzinfo
from urllib.parse import parse_qsl, urlsplit

from overview import browser
from overview.collectors import NotSetUp, RunStats, recorded_run, upsert_raw
from overview.config import Config

SOURCE = "teams"
PAGE = "https://assignments.onenote.com/classes/all/list"
LOGIN = "https://login.microsoftonline.com"
# Set by Microsoft's login when "Stay signed in?" is answered Yes. Without it a hidden
# window cannot sign in again.
KEPT = "ESTSAUTHPERSISTENT"
WAIT_MS = 15 * 60_000
READ_MS = 60_000
CLASSES = "/api/v1.0/edu/me/classes"
WORK = "/api/v1.0/edu/me/work"
LISTS = ("classes", "upcoming", "past")
# Submission states of work that needs nothing more from the student.
DONE = ("submitted", "released", "returned", "excused")

# The page's answers, by list name.
Lists = dict[str, dict]
Browse = Callable[[Config], Lists]


class TeamsError(RuntimeError):
    """The Assignments page could not be read."""


def kept_until(cookies: list[dict]) -> datetime | None:
    """When the kept sign-in among these cookies ends, or None when there is none."""
    ends = [c["expires"] for c in cookies if c.get("name") == KEPT and c.get("expires", -1) > 0]
    return datetime.fromtimestamp(max(ends), UTC) if ends else None


def _open(pw, cfg: Config, headless: bool):
    return pw.chromium.launch_persistent_context(
        str(browser.profile(cfg, "microsoft")),
        executable_path=browser.CHROMIUM,
        headless=headless,
    )


def status(cfg: Config) -> datetime | None:
    """When the kept school sign-in ends, read from the profile without opening a page."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        context = _open(pw, cfg, headless=True)
        try:
            return kept_until(context.cookies(LOGIN))
        finally:
            context.close()


def sign_in(cfg: Config, wait_ms: int = WAIT_MS) -> datetime | None:
    """Open a visible window on the Assignments page, which pops up Microsoft's sign-in,
    wait until the person closes it (or `wait_ms` passes), and return when the kept sign-in
    ends."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        context = _open(pw, cfg, headless=False)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(PAGE, wait_until="domcontentloaded")
        try:
            context.wait_for_event("close", timeout=wait_ms)
        except PlaywrightTimeout:
            context.close()
    return status(cfg)


def list_name(method: str, url: str) -> str | None:
    """Which of the page's lists a request loads: classes, upcoming (due today or later),
    past (due by now), or None for any other request."""
    parts = urlsplit(url)
    if method != "GET":
        return None
    if parts.path == CLASSES:
        return "classes"
    if parts.path != WORK:
        return None
    where = dict(parse_qsl(parts.query)).get("$filter", "")
    if "dueDateTime ge " in where:
        return "upcoming"
    if "dueDateTime le " in where:
        return "past"
    return None


def _is(name: str) -> Callable[[object], bool]:
    return lambda response: list_name(response.request.method, response.url) == name


def _body(response) -> dict:
    if not response.ok:
        raise TeamsError(f"the Assignments page got HTTP {response.status} for a list")
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("value"), list):
        raise TeamsError("a list of the Assignments page has changed its form")
    return body


def browse(cfg: Config) -> Lists:
    """Open the Assignments page hidden in the signed-in profile and keep the lists it
    loads for itself."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as pw:
            context = _open(pw, cfg, headless=True)
            try:
                if kept_until(context.cookies(LOGIN)) is None:
                    raise TeamsError("no kept school sign-in: run `overview microsoft signin`")
                page = context.pages[0] if context.pages else context.new_page()
                try:
                    with ExitStack() as stack:
                        waits = {
                            name: stack.enter_context(
                                page.expect_response(_is(name), timeout=READ_MS)
                            )
                            for name in LISTS
                        }
                        page.goto(PAGE, wait_until="domcontentloaded", timeout=READ_MS)
                except PlaywrightTimeout:
                    login = urlsplit(LOGIN).netloc
                    if any(urlsplit(p.url).netloc == login for p in context.pages):
                        raise TeamsError(
                            "Microsoft asks for a new sign-in: run `overview microsoft signin`"
                        ) from None
                    raise TeamsError(
                        "the Assignments page did not load its lists in time"
                    ) from None
                return {name: _body(wait.value) for name, wait in waits.items()}
            finally:
                context.close()
    except PlaywrightError as exc:
        raise TeamsError(f"the browser failed: {str(exc).splitlines()[0][:120]}") from None


def _day(value: object, tz: tzinfo | None) -> str | None:
    """The local day of a due time such as 2026-12-17T22:59:00Z."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(tz).date().isoformat()


def _rows(answer: dict) -> list[dict]:
    return [row for row in answer.get("value") or [] if isinstance(row, dict)]


def items(lists: Lists, tz: tzinfo | None = None) -> list[tuple[str, dict]]:
    """(key, payload) for each assignment in the work lists that the student has not turned in."""
    classes = {
        c.get("id"): " ".join(str(c.get("name") or "?").split()) for c in _rows(lists["classes"])
    }
    found: dict[str, dict] = {}
    for work in ("upcoming", "past"):
        for assignment in _rows(lists[work]):
            submissions = assignment.get("submissions") or []
            if any(isinstance(s, dict) and s.get("status") in DONE for s in submissions):
                continue
            key = assignment.get("id")
            day = _day(assignment.get("dueDateTime"), tz)
            if not isinstance(key, str) or not key or day is None:
                continue
            found[key] = {
                "subject": classes.get(assignment.get("classId"), "?"),
                "topic": " ".join(str(assignment.get("displayName") or "").split()),
                "day": day,
            }
    return sorted(found.items())


def collect(
    conn: sqlite3.Connection,
    cfg: Config,
    now: datetime,
    browse: Browse = browse,
    tz: tzinfo | None = None,
) -> RunStats:
    # A profile no browser has opened yet has never been signed into.
    if not any(browser.profile(cfg, "microsoft").iterdir()):
        raise NotSetUp("no school sign-in: run `overview microsoft signin`")
    with recorded_run(conn, SOURCE, now) as stats:
        found = items(browse(cfg), tz)
        stats.rows_read = len(found)
        for key, payload in found:
            stats.rows_changed += upsert_raw(conn, SOURCE, key, payload, now)
        keys = {key for key, _ in found}
        stored = conn.execute("SELECT ext_key FROM raw_events WHERE source = ?", (SOURCE,))
        gone = [(SOURCE, key) for (key,) in stored.fetchall() if key not in keys]
        conn.executemany("DELETE FROM raw_events WHERE source = ? AND ext_key = ?", gone)
        stats.rows_changed += len(gone)
        derive(conn)
    return stats


def derive(conn: sqlite3.Connection) -> int:
    """Rebuild school_items (source teams) from raw_events. Returns the number of rows."""
    rows = []
    for raw in conn.execute(
        "SELECT ext_key, payload, first_seen_at FROM raw_events WHERE source = ?", (SOURCE,)
    ).fetchall():
        p = json.loads(raw["payload"])
        rows.append(
            (raw["ext_key"], SOURCE, "assignment", p["subject"], p["topic"], p["day"], None,
             raw["first_seen_at"])
        )  # fmt: skip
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
