"""OpenRouter: tokens and cost of every request on the account, from its analytics API.

OpenCode's records already hold the requests it sent through OpenRouter, tied to their
project; ai_usage adds what OpenRouter counted beyond them, per day, as usage from other
apps. The analytics API takes a management key (openrouter.ai, Settings, Management keys),
kept in the keyring as `openrouter`.

Every run reads the last days hour by hour, so each hour lands on its local day. Once a day
it also reads a year of daily totals, which are UTC days, for the days before that. A UTC
day counts by the hour once a read covered all of it; a day the reads left half done, when
the laptop was off, takes its daily total.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime, time, timedelta, tzinfo

from overview import secrets
from overview.collectors import NotSetUp, RunStats, ai_usage, iso, recorded_run, upsert_raw, web
from overview.config import Config

SOURCE = "openrouter"
SECRET = "openrouter"
URL = "https://openrouter.ai/api/v1/analytics/query"
HOURLY_DAYS = 2
YEAR = timedelta(days=365)
DAILY_EVERY = timedelta(days=1)
LIMIT = 10_000
DAILY_MARK = "meta|daily"
METRICS = (
    "tokens_prompt",
    "tokens_completion",
    "cached_tokens",
    "cache_write_tokens",
    "total_usage",
)
# Cache writes are a token-kind metric: the API reads those only from raw generations, at
# most 31 days, so the year of daily totals goes without them.
DAILY_METRICS = tuple(m for m in METRICS if m != "cache_write_tokens")

Post = Callable[[str, Mapping, Mapping[str, str], str], object]
Lookup = Callable[[str], str | None]


class OpenRouterError(RuntimeError):
    """The analytics API refused the key or answered with something unusable."""


def _post(url: str, body: Mapping, headers: Mapping[str, str], label: str) -> object:
    try:
        return web.post_json(url, body, headers, label)
    except web.FetchError as exc:
        raise OpenRouterError(str(exc)) from None


def _midnight(moment: datetime) -> datetime:
    return datetime.combine(moment.astimezone(UTC).date(), time(), tzinfo=UTC)


def _number(value: object) -> float:
    """Counts can arrive as strings."""
    try:
        return float(value) if value is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _start(row: Mapping, grain: str) -> datetime | None:
    for key in (f"created_at__{grain}", f"date__{grain}", grain, "date"):
        value = row.get(key)
        if isinstance(value, str) and value:
            try:
                moment = datetime.fromisoformat(value.replace(" ", "T").removesuffix("Z"))
            except ValueError:
                return None
            return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment
    return None


def records(answer: object, grain: str) -> Iterator[dict]:
    """One record per model and hour (or day) from an analytics answer."""
    data = answer.get("data") if isinstance(answer, dict) else None
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise OpenRouterError("analytics: the answer has no rows")
    for row in rows:
        start = _start(row, grain) if isinstance(row, dict) else None
        if start is None:
            continue
        prompt = _number(row.get("tokens_prompt"))
        cached = _number(row.get("cached_tokens"))
        written = _number(row.get("cache_write_tokens"))
        yield {
            "grain": grain,
            "start": start.astimezone(UTC).isoformat(),
            "model": str(row.get("model") or "unknown"),
            # The prompt count holds the cached and the newly cached tokens too.
            "input_tokens": int(max(0.0, prompt - cached - written)),
            "output_tokens": int(_number(row.get("tokens_completion"))),
            "cache_read_tokens": int(cached),
            "cache_write_tokens": int(written),
            "cost_usd": _number(row.get("total_usage")),
        }


def _truncated(answer: object) -> bool:
    data = answer.get("data") if isinstance(answer, dict) else None
    meta = data.get("metadata") if isinstance(data, dict) else None
    return bool(meta.get("truncated")) if isinstance(meta, dict) else False


def _daily_due(conn: sqlite3.Connection, now: datetime) -> bool:
    row = conn.execute(
        "SELECT updated_at FROM raw_events WHERE source = ? AND ext_key = ?", (SOURCE, DAILY_MARK)
    ).fetchone()
    return row is None or row["updated_at"] <= iso(now - DAILY_EVERY)


def collect(
    conn: sqlite3.Connection,
    cfg: Config,
    now: datetime,
    post: Post = _post,
    lookup: Lookup = secrets.lookup,
    tz: tzinfo | None = None,
) -> RunStats:
    key = (lookup(SECRET) or "").strip()
    if not key:
        raise NotSetUp("no management key: `overview secret set openrouter`")
    headers = {"Authorization": f"Bearer {key}"}
    today = _midnight(now)
    windows = [("hour", today - timedelta(days=HOURLY_DAYS), now + timedelta(hours=1))]
    daily = _daily_due(conn, now)
    if daily:
        windows.append(("day", today - YEAR, today))
    with recorded_run(conn, SOURCE, now) as stats:
        for grain, start, end in windows:
            body = {
                "metrics": list(METRICS if grain == "hour" else DAILY_METRICS),
                "dimensions": ["model"],
                "granularity": grain,
                "time_range": {"start": iso(start), "end": iso(end)},
                "limit": LIMIT,
            }
            answer = post(URL, body, headers, f"openrouter {grain}ly")
            if _truncated(answer):
                stats.notes.append(f"{grain}ly figures past the first {LIMIT} rows")
            for record in records(answer, grain):
                ext_key = f"{grain}|{record['start']}|{record['model']}"
                stats.rows_read += 1
                stats.rows_changed += upsert_raw(conn, SOURCE, ext_key, record, now)
            if grain == "hour":
                day = start
                while day + timedelta(days=1) <= now:
                    read = day.date().isoformat()
                    upsert_raw(conn, SOURCE, ai_usage.READ_BY_HOUR + read, {"day": read}, now)
                    day += timedelta(days=1)
        if daily:
            upsert_raw(conn, SOURCE, DAILY_MARK, {"at": iso(now)}, now)
        ai_usage.derive(conn, tz)
    return stats
