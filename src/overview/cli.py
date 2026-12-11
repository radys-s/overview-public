"""Command line: `overview <command>`."""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import sys
import traceback
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from overview import (
    aw,
    cli_day,
    cli_inputs,
    cli_open,
    days,
    db,
    habits,
    notify,
    opener,
    release,
    reports,
    rules,
    scheduler,
    secrets,
    services,
    system,
    tasks,
    timer,
    watcher,
)
from overview.collectors import (
    NotSetUp,
    activity,
    ai_usage,
    due,
    git_activity,
    i4,
    ical,
    mail,
    microsoft,
    news,
    openrouter,
    plan_quota,
    record_failure,
    vault,
)
from overview.collectors import iso as db_time
from overview.config import (
    ConfigError,
    default_config_path,
    default_config_text,
    default_data_dir,
    load_config,
)
from overview.daily import duration
from overview.seed import seed_projects


def cmd_init(args: argparse.Namespace) -> int:
    path = default_config_path()
    if path.exists():
        print(f"config exists: {path}")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(default_config_text(Path.home()), encoding="utf-8")
        print(f"config written: {path}")
    cfg = load_config(path)
    conn = db.connect(cfg.db_path)
    applied = db.migrate(conn)
    print(f"database: {cfg.db_path} ({len(applied)} migration(s) applied)")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from overview import demo

    folder = Path(args.folder).expanduser().resolve()
    try:
        config, data = demo.make(folder, datetime.now(UTC))
    except FileExistsError as exc:
        print(f"demo: {exc}", file=sys.stderr)
        return 1
    print(f"demo written to {folder}, every name and number in it invented. See it with:")
    print(f"  OVERVIEW_CONFIG={config} OVERVIEW_DATA_DIR={data} overview serve")
    return 0


def cmd_migrate(args: argparse.Namespace) -> int:
    conn = db.connect(default_data_dir() / "overview.sqlite")
    applied = db.migrate(conn)
    print("\n".join(applied) if applied else "up to date")
    return 0


def cmd_projects_list(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    rows = reports.project_list(conn)
    for row in rows:
        print(f"{row['area']:<9} {row['status']:<9} {row['slug']:<32} {row['repo_path']}")
    print(f"{len(rows)} project(s)")
    return 0


def cmd_projects_seed(args: argparse.Namespace) -> int:
    cfg = load_config()
    conn = db.open(cfg.db_path)
    result = seed_projects(conn, cfg)
    ai_usage.derive(conn)
    git_activity.derive(conn)
    activity.derive(conn, Path.home())
    vault.derive(conn)
    print(f"{result.projects} project(s), {result.rules} path rule(s)")
    return 0


ALWAYS, HOUR = timedelta(0), timedelta(hours=1)
# Every source `collect` reads, in order: its module, whose SOURCE names its runs and whose
# `collect(conn, cfg, now)` reads it; the error it reports with; how often it runs; when a
# failure is retried. The collect tests stand in for every module here, so a new source is
# never run for real.
COLLECTORS = (
    (ai_usage, ai_usage.CcusageError, ALWAYS, ALWAYS),
    (openrouter, openrouter.OpenRouterError, ALWAYS, ALWAYS),
    (plan_quota, plan_quota.QuotaError, ALWAYS, ALWAYS),
    (git_activity, git_activity.GitError, ALWAYS, ALWAYS),
    (activity, aw.AwError, ALWAYS, ALWAYS),
    (news, news.NewsError, 2 * HOUR, ALWAYS),
    (ical, ical.CalendarError, HOUR, ALWAYS),
    (mail, mail.MailError, ALWAYS, ALWAYS),
    (vault, OSError, HOUR, ALWAYS),
    # School pages, signed into through a browser: a few times a day is plenty.
    (i4, i4.I4Error, 4 * HOUR, HOUR),
    (microsoft, microsoft.TeamsError, 4 * HOUR, HOUR),
)


def cmd_collect(args: argparse.Namespace) -> int:
    cfg = load_config()
    conn = db.open(cfg.db_path)
    now = datetime.now(UTC)
    failures = 0
    for module, error, every, retry in COLLECTORS:
        name = module.SOURCE
        if not (args.all or due(conn, name, now, every, retry)):
            continue
        try:
            stats = module.collect(conn, cfg, now)
        except NotSetUp as exc:
            print(f"{name}: not set up: {exc}")
            continue
        except Exception as exc:
            # Each source fails alone: the ones after it still run.
            record_failure(conn, name, now, exc)
            failures += 1
            if isinstance(exc, (error, secrets.SecretError)):
                print(f"{name}: failed: {exc}", file=sys.stderr)
            else:
                traceback.print_exc()
            continue
        print(f"{name}: {stats.rows_read} record(s) read, {stats.rows_changed} changed")
        for note in stats.notes:
            print(f"{name}: skipped {note}")
    return 1 if failures else 0


def cmd_serve(args: argparse.Namespace) -> int:
    # Imported here so that `collect`, which the timer starts often, stays light.
    import uvicorn

    from overview.api import create_app

    uvicorn.run(create_app(load_config()), host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def ago(started_at: str, now: datetime) -> str:
    """How long ago a stored timestamp was, in the largest unit that fits."""
    then = datetime.strptime(started_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    minutes = int((now - then).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 60 * 24:
        return f"{minutes // 60} h ago"
    return f"{minutes // (60 * 24)} d ago"


def _print_sources(conn) -> None:
    now = datetime.now(UTC)
    rows = reports.source_health(conn)
    for row in rows:
        state = "ok" if row["ok"] else f"FAILED: {row['error']}"
        age = ago(row["started_at"], now)
        print(f"  {row['source']:<12} last run {row['started_at']} ({age})  {state}")
    if not rows:
        print("  nothing has been collected yet: run `overview collect`")


def _deploy(data_dir: Path) -> release.Launch:
    """Copy the last commit for the services to run, and say which one it is."""
    sha, dirty = release.deploy(release.checkout(), data_dir)
    note = "; uncommitted changes in src/ are left out" if dirty else ""
    print(f"services run commit {sha[:10]}{note}")
    return release.Launch(Path(sys.executable), data_dir)


def _web_agent() -> Path:
    return scheduler.agents_dir() / f"{scheduler.label('web')}.plist"


def cmd_deploy(args: argparse.Namespace) -> int:
    cfg = load_config()
    launch = _deploy(cfg.data_dir)
    # The timer picks the new copy up at its next run; the watcher and the pages run all
    # the time, so they are restarted onto it.
    os_name = system.current()
    if os_name == "macos":
        if _web_agent().exists():
            scheduler.launchd_restart("web")
        return 0
    if os_name == "windows":
        scheduler.startup_restart(launch)
        return 0
    installed = [u for u in services.OWN_CODE if (services.unit_dir() / u).exists()]
    if installed:
        services.systemctl(["try-restart", *installed])
    return 0


def cmd_timer_install(args: argparse.Namespace) -> int:
    cfg = load_config()
    if not 1 <= args.every <= 59:
        raise timer.TimerError("--every must be between 1 and 59 minutes")
    launch = _deploy(cfg.data_dir)
    os_name = system.current()
    if os_name == "macos":
        written = scheduler.launchd_install(
            launch, "collect", "collect", args.every, scheduler.agents_dir()
        )
    elif os_name == "windows":
        written = scheduler.task_install(launch, args.every)
    else:
        written = timer.install(launch, args.every, timer.unit_dir())
    for path in written:
        print(f"written: {path}")
    print(f"collecting every {args.every} min; `overview timer status` shows the last run")
    return 0


def cmd_timer_remove(args: argparse.Namespace) -> int:
    os_name = system.current()
    if os_name == "macos":
        removed = scheduler.launchd_remove("collect", scheduler.agents_dir())
    elif os_name == "windows":
        removed = scheduler.task_remove(load_config().data_dir)
    else:
        removed = timer.remove(timer.unit_dir())
    print("\n".join(f"removed: {p}" for p in removed) if removed else "no timer installed")
    return 0


def cmd_timer_status(args: argparse.Namespace) -> int:
    cfg = load_config()
    os_name = system.current()
    if os_name == "macos":
        every = scheduler.launchd_interval(scheduler.agents_dir())
    elif os_name == "windows":
        every = scheduler.script_interval(cfg.data_dir)
    else:
        every = timer.installed_interval(timer.unit_dir())
    if every is not None:
        print(f"timer installed: every {every} min")
    else:
        print("timer not installed: run `overview timer install`")
    running = release.deployed(cfg.data_dir)
    print(f"services run commit {running[:10] if running else 'none: run `overview deploy`'}")
    print("Sources")
    _print_sources(db.open(cfg.db_path))
    return 0


def cmd_watcher_run(args: argparse.Namespace) -> int:
    return watcher.main()


STOCK_WATCHERS = (
    "Keep the ActivityWatch app (https://activitywatch.net) running: its own window and"
    " AFK watchers record the time Overview reads."
)


def cmd_watcher_install(args: argparse.Namespace) -> int:
    os_name = system.current()
    hyprland = os_name == "linux" and bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"))
    aw_server = shutil.which("aw-server-rust")
    if hyprland and aw_server is None:
        print("aw-server-rust not found: install the activitywatch-bin package", file=sys.stderr)
        return 1
    launch = _deploy(load_config().data_dir)
    if os_name == "macos":
        written = scheduler.launchd_install(launch, "web", "serve", None, scheduler.agents_dir())
    elif os_name == "windows":
        written = scheduler.startup_install(launch, scheduler.startup_dir())
    else:
        written = services.install(
            launch,
            Path(aw_server or "aw-server-rust"),
            services.unit_dir(),
            services.autostart_dir(),
            watcher=hyprland,
        )
    for path in written:
        print(f"written: {path}")
    if hyprland:
        print("ActivityWatch runs on http://127.0.0.1:5600; `overview watcher status` checks it")
    else:
        print(STOCK_WATCHERS)
    print("The Overview pages run on http://127.0.0.1:8765; `overview open` shows them")
    return 0


def cmd_watcher_remove(args: argparse.Namespace) -> int:
    os_name = system.current()
    if os_name == "macos":
        removed = scheduler.launchd_remove("web", scheduler.agents_dir())
    elif os_name == "windows":
        removed = scheduler.startup_remove(load_config().data_dir, scheduler.startup_dir())
    else:
        removed = services.remove(services.unit_dir(), services.autostart_dir())
    print("\n".join(f"removed: {p}" for p in removed) if removed else "nothing installed")
    return 0


def cmd_watcher_status(args: argparse.Namespace) -> int:
    if system.current() == "linux":
        for unit in services.UNITS:
            print(f"  {unit:<36} {services.state(unit)}")
    pages = "answering" if opener.server_up() else "not answering"
    print(f"  {'pages on 127.0.0.1:8765':<36} {pages}")
    client, now = aw.Client(), datetime.now(UTC)
    try:
        buckets = client.buckets()
        print("Buckets")
        for name in sorted(buckets):
            events = client.events(name, limit=1)
            if not events:
                print(f"  {name:<36} no events yet")
                continue
            start = datetime.fromisoformat(events[0]["timestamp"])
            end = start + timedelta(seconds=events[0].get("duration") or 0)
            print(f"  {name:<36} last event ended {ago(db_time(end), now)}")
    except aw.AwError as exc:
        print(f"  {exc}")
        return 1
    host = socket.gethostname()
    if f"aw-watcher-window_{host}" not in buckets:
        print("  no window bucket yet: run `overview watcher install`")
    return 0


def _tokens(n: int) -> str:
    for limit, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if n >= limit:
            return f"{n / limit:.1f}{unit}"
    return str(n)


def _print_usage(title: str, rows: list, key: str = "label", show_all: bool = True) -> None:
    print(f"\n{title}")
    print(f"  {'':<46} {'fresh':>8} {'cached':>8} {'API price':>10}")
    hidden = [] if show_all else [r for r in rows if not r["assigned"]]
    for row in rows:
        if row in hidden:
            continue
        label = row[key] if key == "label" else f"{row['account']:<18} {row['label']}"
        note = "" if row["priced"] or row["cost_usd"] else "  (no price)"
        print(
            f"  {label[:46]:<46} {_tokens(row['fresh_tokens']):>8}"
            f" {_tokens(row['cache_read_tokens']):>8} {row['cost_usd']:>9.2f}${note}"
        )
    if hidden:
        label = f"unassigned ({len(hidden)} folder(s), see --all)"
        print(
            f"  {label:<46} {_tokens(sum(r['fresh_tokens'] for r in hidden)):>8}"
            f" {_tokens(sum(r['cache_read_tokens'] for r in hidden)):>8}"
            f" {sum(r['cost_usd'] for r in hidden):>9.2f}$"
        )


def _local(stamp: str) -> str:
    moment = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).astimezone()
    return moment.strftime("%a %d %b %H:%M")


def _print_quota(conn) -> None:
    now = datetime.now(UTC)
    rows = reports.quota_status(conn, db_time(now))
    print("\nPlan quota")
    if not rows:
        print("  no reading yet: run `overview collect`")
    for row in rows:
        name = f"{row['provider']} {row['account']}"
        if row["resets_at"]:
            state = f"{row['used_percent']:>4.0f}% used   resets {_local(row['resets_at'])}"
        else:
            state = f"{0:>4}% used   window has reset"
        print(f"  {name:<16} {row['window_name']:<16} {state}")
    for row in rows:
        done = row["finished"]
        if done and row["window_name"] != "session":
            name = f"{row['provider']} {row['account']} {row['window_name']}"
            print(
                f"  lost at the reset of {_local(done['resets_at'])}: {name}"
                f" {done['lost_percent']:.0f}% unused (last read {_local(done['last_read_at'])})"
            )


def cmd_report_ai(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    since = (date.today() - timedelta(days=args.days - 1)).isoformat()
    print(f"AI usage since {since}. Prices are API list-price estimates, not plan charges.")
    _print_usage("By project", reports.usage_by_project(conn, since), show_all=args.all)
    _print_usage("By account and model", reports.usage_by_model(conn, since), key="model")
    _print_usage("By day", reports.usage_by_day(conn, since))
    _print_quota(conn)
    print("\nSources")
    _print_sources(conn)
    return 0


def cmd_report_git(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    since = (date.today() - timedelta(days=args.days - 1)).isoformat()
    print(f"Own commits since {since}")
    for title, rows in (
        ("By project", reports.commits_by_project(conn, since)),
        ("By day", reports.commits_by_day(conn, since)),
    ):
        print(f"\n{title}")
        for row in rows:
            print(
                f"  {row['label'][:46]:<46} {row['commits']:>5} commit(s)"
                f"  +{row['insertions']} -{row['deletions']}"
            )
        if not rows:
            print("  none")
    return 0


def cmd_report_notices(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    since = datetime.now(UTC) - timedelta(days=args.days)
    print(f"Desktop notices in the last {args.days} days: said, and opened from the notice.")
    rows = notify.summary(conn, db_time(since))
    for row in rows:
        print(f"  {row['kind']:<8} {row['sent']:>4} said {row['opened']:>4} opened")
    if not rows:
        print("  none")
    return 0


def cmd_report_time(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    since = (date.today() - timedelta(days=args.days - 1)).isoformat()
    print(f"Active time since {since}: the front window while you were at the computer.")
    sections = (
        ("By project", reports.time_by_project(conn, since)),
        ("Outside projects, by group", reports.time_by_group(conn, since)),
        ("By app", reports.time_by_app(conn, since)),
        ("By site", reports.time_by_site(conn, since)[: args.top]),
        ("By day", reports.time_by_day(conn, since)),
    )
    for title, rows in sections:
        print(f"\n{title}")
        for row in rows:
            print(f"  {row['label'][:56]:<56} {duration(row['seconds']):>12}")
        if not rows:
            print("  none")
    print("\nSources")
    _print_sources(conn)
    return 0


def cmd_inbox(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    since = (date.today() - timedelta(days=args.days - 1)).isoformat()
    items = reports.inbox(conn, since, args.top)
    print(f"Active time since {since} with no project and no group, largest first")
    for item in items:
        note = "" if item["kind"] != "browser" else "  (no web page: private, local or new tab)"
        print(
            f"  {item['kind']:<8} {item['pattern'][:48]:<48} {duration(item['seconds']):>12}{note}"
        )
    if not items:
        print("  nothing: everything is sorted")
        return 0
    print("\nGive one a home, for example:")
    print("  overview assign site youtube.com --group entertainment")
    print("  overview assign app obsidian --project <slug>")
    print(f"Groups: {', '.join(rules.GROUPS)}. Project slugs: `overview projects list`.")
    return 0


def cmd_assign(args: argparse.Namespace) -> int:
    conn = db.open(load_config().db_path)
    if args.clear:
        gone = rules.clear(conn, args.kind, args.pattern)
        print(f"{gone} rule(s) removed for {args.kind} {args.pattern}")
    else:
        rules.assign(conn, args.kind, args.pattern, project=args.project, group=args.group)
        print(f"{args.kind} {args.pattern} -> {args.project or args.group}")
    written = activity.derive(conn, Path.home())
    print(f"time rebuilt: {written} stretch(es)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="overview", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the config file and the database").set_defaults(
        func=cmd_init
    )
    demo_cmd = sub.add_parser("demo", help="a config and database of invented data to look at")
    demo_cmd.add_argument("folder", nargs="?", default="overview-demo", help="a new folder")
    demo_cmd.set_defaults(func=cmd_demo)
    sub.add_parser("migrate", help="apply database migrations").set_defaults(func=cmd_migrate)

    projects = sub.add_parser("projects", help="the project registry")
    projects_sub = projects.add_subparsers(dest="projects_command", required=True)
    projects_sub.add_parser("list", help="list projects").set_defaults(func=cmd_projects_list)
    projects_sub.add_parser(
        "seed", help="scan the configured folders and update the registry"
    ).set_defaults(func=cmd_projects_seed)

    collect = sub.add_parser("collect", help="read every source that is due")
    collect.add_argument("--all", action="store_true", help="also the sources not due yet")
    collect.set_defaults(func=cmd_collect)
    cli_day.register(sub)
    cli_open.register(sub)
    cli_inputs.register(sub)
    sub.add_parser(
        "deploy", help="make the timer and watcher run the last commit of this checkout"
    ).set_defaults(func=cmd_deploy)

    serve = sub.add_parser("serve", help="run the local API on 127.0.0.1")
    serve.add_argument("--port", type=int, default=8765, help="port (default 8765)")
    serve.set_defaults(func=cmd_serve)

    timer_cmd = sub.add_parser("timer", help="collect on a schedule (systemd user timer)")
    timer_sub = timer_cmd.add_subparsers(dest="timer_command", required=True)
    timer_install = timer_sub.add_parser("install", help="install or update the timer")
    timer_install.add_argument("--every", type=int, default=15, help="minutes (default 15)")
    timer_install.set_defaults(func=cmd_timer_install)
    timer_sub.add_parser("remove", help="stop and delete the timer").set_defaults(
        func=cmd_timer_remove
    )
    timer_sub.add_parser("status", help="timer state and last run per source").set_defaults(
        func=cmd_timer_status
    )

    watcher_cmd = sub.add_parser(
        "watcher", help="services: ActivityWatch, the window watcher and the Overview pages"
    )
    watcher_sub = watcher_cmd.add_subparsers(dest="watcher_command", required=True)
    for name, func, text in (
        ("run", cmd_watcher_run, "watch in the foreground (what the service runs)"),
        ("install", cmd_watcher_install, "install and start the services (safe to repeat)"),
        ("remove", cmd_watcher_remove, "stop and delete the services"),
        ("status", cmd_watcher_status, "service state and the age of the last event per bucket"),
    ):
        watcher_sub.add_parser(name, help=text).set_defaults(func=func)

    inbox = sub.add_parser("inbox", help="active time that has no project and no group yet")
    inbox.add_argument("--days", type=int, default=7, help="days to include (default 7)")
    inbox.add_argument("--top", type=int, default=20, help="rows to show (default 20)")
    inbox.set_defaults(func=cmd_inbox)

    assign = sub.add_parser("assign", help="give a site, app or title text to a project or group")
    assign.add_argument("kind", choices=sorted(rules.KINDS), help="what the pattern is")
    assign.add_argument("pattern", help="the site, the app name, or text in the window title")
    target = assign.add_mutually_exclusive_group(required=True)
    target.add_argument("--project", help="project slug")
    target.add_argument("--group", choices=rules.GROUPS)
    target.add_argument("--clear", action="store_true", help="remove the rule")
    assign.set_defaults(func=cmd_assign)

    report = sub.add_parser("report", help="print a report")
    report_sub = report.add_subparsers(dest="report_command", required=True)
    report_ai = report_sub.add_parser("ai", help="tokens and API-price cost")
    report_ai.add_argument("--days", type=int, default=7, help="days to include (default 7)")
    report_ai.add_argument("--all", action="store_true", help="list every unassigned folder")
    report_ai.set_defaults(func=cmd_report_ai)
    report_git = report_sub.add_parser("git", help="own commits per project and day")
    report_git.add_argument("--days", type=int, default=7, help="days to include (default 7)")
    report_git.set_defaults(func=cmd_report_git)
    report_time = report_sub.add_parser("time", help="active time per project, app and site")
    report_time.add_argument("--days", type=int, default=1, help="days to include (default 1)")
    report_time.add_argument("--top", type=int, default=15, help="rows per long list (default 15)")
    report_time.set_defaults(func=cmd_report_time)
    report_notices = report_sub.add_parser("notices", help="desktop notices sent and opened")
    report_notices.add_argument("--days", type=int, default=30, help="days to include (default 30)")
    report_notices.set_defaults(func=cmd_report_notices)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except (rules.RuleError, tasks.TaskError, days.DayError, habits.HabitError) as exc:
        print(f"{args.command}: {exc}", file=sys.stderr)
        return 2
    except (
        timer.TimerError,
        services.ServiceError,
        scheduler.SchedulerError,
        release.ReleaseError,
    ) as exc:
        print(f"{args.command}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
