"""AI usage: tokens and API-price cost per day, agent, account, project and model.

The numbers come from the ccusage CLI, which reads each agent's local transcripts.
Costs are API list-price estimates, not subscription charges.

Claude Code is read per project folder. Codex and OpenCode have no project in their
daily report, so they are read per session and day, and the session's working directory
ties the usage to a project. A session report is only asked for on days whose daily total
changed since the last run.

The Grok CLI is read directly: every session folder keeps a usage.json with each turn's
tokens and cost per model, and the folder above it is the working directory.

OpenRouter's own figures (the `openrouter` source) count every request on the account.
OpenCode already recorded the ones it sent, so only what is left over per day is added, as
usage from other apps.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from urllib.parse import quote, unquote

from overview.collectors import RunStats, recorded_run, upsert_raw
from overview.config import Config
from overview.projects import resolve_path

SOURCE = "ai_usage"
DAY_TOTALS = "ai_usage_day_total"
SESSION_AGENTS = ("codex", "opencode")
OPENROUTER = "openrouter"
# Marks a UTC day whose every hour an OpenRouter read covered: "meta|hours|2026-12-04".
READ_BY_HOUR = "meta|hours|"
# xAI reports cost in ticks of a ten-billionth of a dollar.
GROK_TICKS_PER_USD = 10_000_000_000
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
SUMS = (*TOKEN_FIELDS, "cost_usd")

Runner = Callable[[Sequence[str], Mapping[str, str]], str]
CwdLookup = Callable[[Path, str], str | None]
SessionCwd = Callable[[Config, str, Mapping], str | None]


@dataclass(frozen=True)
class DayTotal:
    """The daily total an agent reported, stored once that day's sessions are stored."""

    agent: str
    day: str
    total_tokens: int


class CcusageError(RuntimeError):
    """ccusage could not be run or returned something unusable."""


def run_ccusage(argv: Sequence[str], env: Mapping[str, str]) -> str:
    try:
        result = subprocess.run(
            list(argv),
            env={**os.environ, **env},
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CcusageError(f"{' '.join(argv)}: {exc}") from exc
    if result.returncode != 0:
        raise CcusageError(f"{' '.join(argv)}: exit {result.returncode}: {result.stderr[-300:]}")
    return result.stdout


def claude_cwd(config_dir: Path, project_key: str) -> str | None:
    """The working directory a Claude Code project folder belongs to.

    ccusage names a project by its folder, which encodes the path with every
    separator and dot turned into a dash. The transcripts hold the real path.
    """
    folder = config_dir / "projects" / project_key
    if not folder.is_dir():
        return None
    for transcript in sorted(folder.glob("*.jsonl"))[:5]:
        with transcript.open(encoding="utf-8", errors="replace") as fh:
            for _, line in zip(range(50), fh, strict=False):
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(entry, dict) and isinstance(entry.get("cwd"), str):
                    return entry["cwd"]
    return None


def codex_cwd(home: Path, row: Mapping) -> str | None:
    """The working directory in the first line of a Codex session file."""
    candidates = (
        home / "sessions" / f"{row.get('sessionId', '')}.jsonl",
        home / "archived_sessions" / f"{row.get('sessionFile', '')}.jsonl",
    )
    for path in candidates:
        try:
            with path.open(encoding="utf-8", errors="replace") as fh:
                meta = json.loads(fh.readline())
        except (OSError, json.JSONDecodeError):
            continue
        payload = meta.get("payload") if isinstance(meta, dict) else None
        if isinstance(payload, dict) and isinstance(payload.get("cwd"), str):
            return payload["cwd"]
    return None


def opencode_cwd(db_path: Path, session_id: str) -> str | None:
    """The directory OpenCode stored for a session. Its database is opened read-only."""
    if not db_path.is_file():
        return None
    try:
        other = sqlite3.connect(f"file:{quote(str(db_path))}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        for table in ("session_v2", "session"):
            try:
                row = other.execute(
                    f"SELECT directory FROM {table} WHERE id = ?", (session_id,)
                ).fetchone()
            except sqlite3.Error:
                continue
            if row and isinstance(row[0], str) and row[0]:
                return row[0]
        return None
    finally:
        other.close()


def session_cwd(cfg: Config, agent: str, row: Mapping) -> str | None:
    if agent == "codex":
        return codex_cwd(cfg.codex_home, row)
    return opencode_cwd(cfg.opencode_db, str(row.get("sessionId", "")))


def _record(
    agent: str, account: str, project_key: str, cwd: str | None, day: str, model: str, b: Mapping
) -> dict:
    return {
        "agent": agent,
        "account": account,
        "project_key": project_key,
        "cwd": cwd,
        "day": day,
        "model": model,
        "input_tokens": int(b.get("inputTokens", 0)),
        "output_tokens": int(b.get("outputTokens", 0)),
        "cache_read_tokens": int(b.get("cacheReadTokens", 0)),
        "cache_write_tokens": int(b.get("cacheCreationTokens", 0)),
        "cost_usd": float(b.get("cost", 0.0)),
        "priced": not b.get("missingPricing", False),
    }


def _breakdown_records(
    agent: str, account: str, project_key: str, cwd: str | None, rows: Sequence[Mapping]
) -> Iterator[dict]:
    for row in rows:
        for b in row.get("modelBreakdowns") or []:
            yield _record(agent, account, project_key, cwd, row["date"], b["modelName"], b)


def _session_models(agent: str, row: Mapping) -> Iterator[tuple[str, Mapping]]:
    """Model name and token breakdown, with a cost, for one session row."""
    if agent != "codex":
        for b in row.get("modelBreakdowns") or []:
            yield b["modelName"], b
        return
    # Codex reports one cost per row, so it is split across models by their token share.
    models: Mapping[str, Mapping] = row.get("models") or {}
    total = sum(int(m.get("totalTokens", 0)) for m in models.values())
    for name, m in models.items():
        share = int(m.get("totalTokens", 0)) / total if total else 1 / len(models)
        yield name, {**m, "cost": float(row.get("costUSD", 0.0)) * share}


def _session_records(
    conn: sqlite3.Connection, cfg: Config, agent: str, runner: Runner, cwd_of: SessionCwd
) -> Iterator[dict | DayTotal]:
    known = {
        row["ext_key"]: json.loads(row["payload"])["total_tokens"]
        for row in conn.execute(
            "SELECT ext_key, payload FROM raw_events WHERE source = ?", (DAY_TOTALS,)
        )
    }
    daily = _load(runner, [*cfg.ccusage_cmd, agent, "daily", "--json"], {}).get("daily", [])
    for day_row in daily:
        day, total = day_row["date"], int(day_row.get("totalTokens", 0))
        if known.get(f"{agent}|{day}") == total:
            continue
        argv = [*cfg.ccusage_cmd, agent, "session", "--since", day, "--until", day, "--json"]
        for row in _load(runner, argv, {}).get("sessions", []):
            cwd = cwd_of(cfg, agent, row)
            for model, breakdown in _session_models(agent, row):
                record = _record(agent, "default", cwd or "", cwd, day, model, breakdown)
                yield {**record, "session": str(row["sessionId"])}
        yield DayTotal(agent, day, total)


def _moment(text: object) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def grok_records(home: Path, tz: tzinfo | None = None) -> Iterator[dict]:
    """Usage per Grok session, local day and model, from each session's usage.json.

    Grok counts cache reads inside its input tokens; they are moved out of them here, as
    ccusage reports them for the other agents.
    """
    for path in sorted(home.glob("sessions/*/*/usage.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        cwd = unquote(path.parent.parent.name) or None
        session = str(data.get("sessionId") or path.parent.name)
        sums: dict[tuple[str, str], dict] = {}
        for turn in data.get("turns") or []:
            ended = _moment(turn.get("endedAt")) if isinstance(turn, dict) else None
            if ended is None:
                continue
            day = ended.astimezone(tz).date().isoformat()
            usage = turn.get("modelUsage") or {}
            if not usage and int(turn.get("totalTokens") or 0):
                usage = {str(turn.get("primaryModelId") or "grok"): turn}
            for model, u in usage.items():
                cached = int(u.get("cachedReadTokens") or 0)
                created = int(u.get("cacheCreationTokens") or 0)
                b = sums.setdefault(
                    (day, model),
                    {
                        "inputTokens": 0,
                        "outputTokens": 0,
                        "cacheReadTokens": 0,
                        "cacheCreationTokens": 0,
                        "cost": 0.0,
                    },
                )
                b["inputTokens"] += max(0, int(u.get("inputTokens") or 0) - cached - created)
                b["outputTokens"] += int(u.get("outputTokens") or 0)
                b["cacheReadTokens"] += cached
                b["cacheCreationTokens"] += created
                b["cost"] += int(u.get("costUsdTicks") or 0) / GROK_TICKS_PER_USD
        for (day, model), b in sorted(sums.items()):
            if any(b[k] for k in ("inputTokens", "outputTokens", "cacheReadTokens")):
                record = _record("grok", "default", cwd or "", cwd, day, model, b)
                yield {**record, "session": session}


def _load(runner: Runner, argv: Sequence[str], env: Mapping[str, str]) -> dict:
    text = runner(argv, env)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CcusageError(f"{' '.join(argv)}: output is not JSON: {text[:120]!r}") from exc
    if not isinstance(data, dict):
        raise CcusageError(f"{' '.join(argv)}: expected a JSON object")
    return data


def collect(
    conn: sqlite3.Connection,
    cfg: Config,
    now: datetime,
    runner: Runner = run_ccusage,
    cwd_lookup: CwdLookup = claude_cwd,
    session_cwd_lookup: SessionCwd = session_cwd,
    tz: tzinfo | None = None,
) -> RunStats:
    """Read every configured agent. One failing agent does not lose the others' data."""
    failed: list[str] = []

    def records() -> Iterator[dict | DayTotal]:
        if "claude" in cfg.agents:
            for account in cfg.claude_accounts:
                argv = [*cfg.ccusage_cmd, "claude", "daily", "--instances", "--json"]
                # Without this, ccusage reads whichever account the calling shell uses.
                env = {"CLAUDE_CONFIG_DIR": str(account.config_dir)}
                try:
                    data = _load(runner, argv, env)
                except CcusageError as exc:
                    failed.append(f"claude {account.name}: {exc}")
                    continue
                for key, rows in (data.get("projects") or {}).items():
                    cwd = cwd_lookup(account.config_dir, key)
                    yield from _breakdown_records("claude", account.name, key, cwd, rows)
        for agent in SESSION_AGENTS:
            if agent not in cfg.agents:
                continue
            try:
                yield from _session_records(conn, cfg, agent, runner, session_cwd_lookup)
            except CcusageError as exc:
                failed.append(f"{agent}: {exc}")
        if "grok" in cfg.agents:
            yield from grok_records(cfg.grok_home, tz)

    with recorded_run(conn, SOURCE, now) as stats:
        for record in records():
            if isinstance(record, DayTotal):
                # Stored after the day's sessions: a run that dies in between asks again.
                key = f"{record.agent}|{record.day}"
                upsert_raw(conn, DAY_TOTALS, key, {"total_tokens": record.total_tokens}, now)
                continue
            scope = f"session:{record['session']}" if "session" in record else record["project_key"]
            key = "|".join(
                (record["agent"], record["account"], scope, record["day"], record["model"])
            )
            stats.rows_read += 1
            stats.rows_changed += upsert_raw(conn, SOURCE, key, record, now)
        derive(conn, tz)
        if failed:
            raise CcusageError("; ".join(failed))
    return stats


def _add(into: dict, key: str, sums: Mapping) -> None:
    row = into.setdefault(key, dict.fromkeys(SUMS, 0))
    for name in SUMS:
        row[name] += sums[name]


def openrouter_rest(
    conn: sqlite3.Connection, opencode: Mapping[str, Mapping], tz: tzinfo | None = None
) -> list[dict]:
    """Rows for what OpenRouter counted beyond OpenCode's own records, per local day.

    `opencode` holds, per day, what OpenCode recorded for OpenRouter models. A UTC day read
    in full by the hour has its hours placed on their local days. A day the hourly reads
    left half done (the laptop was off) takes its daily total, and a day without one yet
    (today) counts the hours read so far.
    """
    hourly: dict[str, list[dict]] = defaultdict(list)
    whole: set[str] = set()
    daily: dict[str, dict] = {}
    for raw in conn.execute(
        "SELECT ext_key, payload FROM raw_events WHERE source = ?", (OPENROUTER,)
    ):
        if raw["ext_key"].startswith(READ_BY_HOUR):
            whole.add(raw["ext_key"].removeprefix(READ_BY_HOUR))
        if raw["ext_key"].startswith("meta|"):
            continue
        p = json.loads(raw["payload"])
        utc_day = datetime.fromisoformat(p["start"]).date().isoformat()
        if p["grain"] == "hour":
            hourly[utc_day].append(p)
        else:
            _add(daily, utc_day, p)
    totals: dict[str, dict] = {}
    for utc_day, hours in hourly.items():
        if utc_day in whole or utc_day not in daily:
            for p in hours:
                _add(
                    totals, datetime.fromisoformat(p["start"]).astimezone(tz).date().isoformat(), p
                )
    for utc_day, sums in daily.items():
        if utc_day not in whole:
            _add(totals, utc_day, sums)
    rows = []
    for day, sums in sorted(totals.items()):
        seen = opencode.get(day, {})
        rest = {name: max(0, sums[name] - seen.get(name, 0)) for name in SUMS}
        if any(rest[name] for name in TOKEN_FIELDS):
            rows.append(
                {
                    "day": day,
                    "agent": OPENROUTER,
                    "account": "default",
                    "project_key": "",
                    "cwd": None,
                    "project_id": None,
                    "model": "other apps",
                    "priced": True,
                    **rest,
                }
            )
    return rows


def derive(conn: sqlite3.Connection, tz: tzinfo | None = None) -> int:
    """Rebuild ai_usage_daily from the raw records. Returns the number of rows."""
    rows: dict[tuple, dict] = {}
    for raw in conn.execute(
        "SELECT payload FROM raw_events WHERE source = ? ORDER BY ext_key", (SOURCE,)
    ):
        p = json.loads(raw["payload"])
        key = (p["day"], p["agent"], p["account"], p["project_key"], p["model"])
        row = rows.get(key)
        if row is None:
            # Sessions of one project, day and model share a row.
            rows[key] = {**p, "project_id": resolve_path(conn, p["cwd"])}
            continue
        for name in SUMS:
            row[name] += p[name]
        row["priced"] = row["priced"] and p["priced"]
    via_opencode: dict[str, dict] = {}
    for row in rows.values():
        if row["agent"] == "opencode" and "/" in row["model"]:
            _add(via_opencode, row["day"], row)
    rest = openrouter_rest(conn, via_opencode, tz)
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM ai_usage_daily")
        conn.executemany(
            "INSERT INTO ai_usage_daily (day, agent, account, project_key, cwd, project_id,"
            " model, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,"
            " cost_usd, priced) VALUES (:day, :agent, :account, :project_key, :cwd, :project_id,"
            " :model, :input_tokens, :output_tokens, :cache_read_tokens, :cache_write_tokens,"
            " :cost_usd, :priced)",
            [{**row, "priced": int(row["priced"])} for row in [*rows.values(), *rest]],
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(rows) + len(rest)
