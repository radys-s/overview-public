"""Plan quota: how much of each subscription's rate-limit window is used.

Each provider's usage endpoint is asked with the login the CLI already stores. The login
is read and sent to its own provider, nothing else: it is never refreshed, stored, logged
or put into an error message. One record is kept per window (account, kind, reset time)
and updated until that window resets, so its last value is what was used when it ended.
"""

from __future__ import annotations

import json
import sqlite3
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from overview.collectors import RunStats, iso, recorded_run, upsert_raw
from overview.config import Config

SOURCE = "plan_quota"
CLAUDE_URL = "https://api.anthropic.com/api/oauth/usage"
CODEX_URL = "https://chatgpt.com/backend-api/wham/usage"
# The endpoint answers 429 to clients it does not know.
CLAUDE_AGENT = "claude-code/2.1.336"
# The usage endpoints cost no tokens but rate-limit callers that ask often, and the CLIs
# ask them too. An account read this recently is not asked again.
QUIET = timedelta(minutes=30)
# A failed ask while the last reading is this fresh is a note, not a failed run.
GRACE = timedelta(hours=3)

Fetch = Callable[[str, Mapping[str, str]], Any]


class QuotaError(RuntimeError):
    """A provider could not be asked or answered something unusable."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Skipped(Exception):
    """There is nothing to read for this account and that is not a fault."""


@dataclass(frozen=True)
class Window:
    name: str
    used_percent: float
    resets_at: str
    minutes: int


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib repeats every header on a redirect, so the login would follow it elsewhere."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_json(url: str, headers: Mapping[str, str]) -> Any:
    host = urlsplit(url).hostname
    request = urllib.request.Request(url, headers=dict(headers))
    # `from None` everywhere: the original exception can carry the request.
    try:
        with _OPENER.open(request, timeout=15) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise QuotaError(f"{host}: HTTP {exc.code}", status=exc.code) from None
    except (OSError, ValueError) as exc:
        raise QuotaError(f"{host}: {type(exc).__name__}") from None


def _minute(moment: datetime) -> str:
    """Reset times arrive up to a second around the minute; one window needs one key."""
    rounded = (moment + timedelta(seconds=30)).replace(second=0, microsecond=0)
    return iso(rounded)


def _reset(value: object) -> str | None:
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return _minute(datetime.fromtimestamp(value, UTC))
        if isinstance(value, str) and value:
            return _minute(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except (ValueError, OverflowError, OSError):
        return None
    return None


def _window(name: str, used: object, reset: object, minutes: int) -> Window | None:
    resets_at = _reset(reset)
    if resets_at is None or isinstance(used, bool) or not isinstance(used, (int, float)):
        # No reset time means the window has not started: nothing is used.
        return None
    return Window(name, float(used), resets_at, minutes)


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _ask(fetch: Fetch, url: str, headers: Mapping[str, str]) -> dict:
    try:
        data = fetch(url, headers)
    except QuotaError as exc:
        if exc.status == 401:
            raise Skipped("login rejected; open the CLI on this account once") from None
        raise
    if not isinstance(data, dict):
        raise QuotaError(f"{urlsplit(url).hostname}: unexpected answer")
    return data


def read_claude(config_dir: Path, now: datetime, fetch: Fetch) -> list[Window]:
    try:
        stored = json.loads((config_dir / ".credentials.json").read_text(encoding="utf-8"))
        oauth = stored["claudeAiOauth"]
        token = oauth["accessToken"]
        expires = float(oauth.get("expiresAt", 0))
    except (OSError, ValueError, KeyError, TypeError):
        raise Skipped("no stored login") from None
    if expires <= now.timestamp() * 1000:
        raise Skipped("login expired; open Claude Code on this account once")
    data = _ask(
        fetch,
        CLAUDE_URL,
        {
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "User-Agent": CLAUDE_AGENT,
        },
    )
    windows = []
    for name, key, minutes in (("session", "five_hour", 300), ("weekly", "seven_day", 10080)):
        part = data.get(key)
        if isinstance(part, dict):
            windows.append(_window(name, part.get("utilization"), part.get("resets_at"), minutes))
    limits = data.get("limits")
    for limit in limits if isinstance(limits, list) else []:
        if _dict(limit).get("kind") != "weekly_scoped":
            continue
        model = _dict(_dict(limit.get("scope")).get("model")).get("display_name")
        if isinstance(model, str) and model:
            name = f"weekly {model}"
            windows.append(_window(name, limit.get("percent"), limit.get("resets_at"), 10080))
    return [w for w in windows if w is not None]


def read_codex(auth_file: Path, fetch: Fetch) -> list[Window]:
    try:
        tokens = json.loads(auth_file.read_text(encoding="utf-8"))["tokens"]
        token = tokens["access_token"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Skipped("no stored login") from None
    headers = {
        "Authorization": f"Bearer {token}",
        "OpenAI-Beta": "codex-1",
        "Originator": "Codex Desktop",
    }
    if tokens.get("account_id"):
        headers["Chatgpt-Account-Id"] = str(tokens["account_id"])
    limits = _dict(_ask(fetch, CODEX_URL, headers).get("rate_limit"))
    windows = []
    for key in ("primary_window", "secondary_window"):
        part = limits.get(key)
        seconds = _dict(part).get("limit_window_seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            continue
        minutes = round(seconds / 60)
        name = {300: "session", 10080: "weekly"}.get(minutes, f"{minutes} min")
        windows.append(_window(name, part.get("used_percent"), part.get("reset_at"), minutes))
    return [w for w in windows if w is not None]


def last_read(conn: sqlite3.Connection, provider: str, account: str) -> datetime | None:
    """When this account last gave a reading, or None if it never did."""
    row = conn.execute(
        "SELECT max(json_extract(payload, '$.read_at')) FROM raw_events WHERE source = ?"
        " AND json_extract(payload, '$.provider') = ? AND json_extract(payload, '$.account') = ?",
        (SOURCE, provider, account),
    ).fetchone()
    return datetime.fromisoformat(row[0]) if row and row[0] else None


def collect(
    conn: sqlite3.Connection, cfg: Config, now: datetime, fetch: Fetch = http_json
) -> RunStats:
    """Read every account. One failing account does not lose the others' readings."""
    readers: list[tuple[str, str, Callable[[], list[Window]]]] = []
    if "claude" in cfg.agents:
        for account in cfg.claude_accounts:
            readers.append(
                ("claude", account.name, lambda a=account: read_claude(a.config_dir, now, fetch))
            )
    if "codex" in cfg.agents:
        auth_file = cfg.codex_home / "auth.json"
        readers.append(("codex", "default", lambda: read_codex(auth_file, fetch)))

    failed: list[str] = []
    with recorded_run(conn, SOURCE, now) as stats:
        for provider, account, read in readers:
            last = last_read(conn, provider, account)
            age = now - last if last else None
            if age is not None and age < QUIET:
                stats.notes.append(f"{provider} {account}: read {_minute(last)}, not asked again")
                continue
            try:
                windows = read()
            except Skipped as exc:
                stats.notes.append(f"{provider} {account}: {exc}")
                continue
            except QuotaError as exc:
                if age is not None and age < GRACE:
                    stats.notes.append(f"{provider} {account}: {exc}; kept {_minute(last)}")
                else:
                    failed.append(f"{provider} {account}: {exc}")
                continue
            for window in windows:
                key = f"{provider}|{account}|{window.name}|{window.resets_at}"
                payload = {
                    "provider": provider,
                    "account": account,
                    "window_name": window.name,
                    "resets_at": window.resets_at,
                    "window_minutes": window.minutes,
                    "used_percent": window.used_percent,
                    "read_at": iso(now),
                }
                stats.rows_read += 1
                stats.rows_changed += upsert_raw(conn, SOURCE, key, payload, now)
        derive(conn)
        if failed:
            raise QuotaError("; ".join(failed))
    return stats


def derive(conn: sqlite3.Connection) -> int:
    """Rebuild quota_periods from the raw records. Returns the number of rows."""
    rows = [
        {**json.loads(raw["payload"]), "first_read_at": raw["first_seen_at"]}
        for raw in conn.execute(
            "SELECT payload, first_seen_at FROM raw_events WHERE source = ? ORDER BY ext_key",
            (SOURCE,),
        )
    ]
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM quota_periods")
        conn.executemany(
            "INSERT INTO quota_periods (provider, account, window_name, resets_at,"
            " window_minutes, used_percent, first_read_at, last_read_at) VALUES (:provider,"
            " :account, :window_name, :resets_at, :window_minutes, :used_percent,"
            " :first_read_at, :read_at)",
            rows,
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(rows)
