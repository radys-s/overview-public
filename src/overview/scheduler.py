"""Background jobs on macOS and Windows; Linux uses systemd (timer.py, services.py).

Two jobs: `collect` every few minutes, and `web` (the pages on 127.0.0.1:8765) from login
on. On macOS both are launchd agents. On Windows `collect` is a Task Scheduler task and
`web` starts from the Startup folder, since a task that runs at logon needs an
administrator. Every job starts a small launcher script under `pythonw`, so no console
window opens, and the launcher imports the deployed copy (see release.py).

The window and idle watcher is not installed here: away from Hyprland the ActivityWatch
desktop app runs its own window and AFK watchers, and the collector reads their buckets.
"""

from __future__ import annotations

import os
import plistlib
import signal
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from overview import release, system

Run = Callable[[Sequence[str]], int]
TASK = "Overview\\collect"
WEB_PID = "web.pid"


class SchedulerError(Exception):
    """A job could not be installed or removed; the message says why."""


def run(argv: Sequence[str]) -> int:
    """Run a scheduler tool quietly and return its exit code."""
    try:
        return subprocess.run(list(argv), capture_output=True, text=True).returncode
    except FileNotFoundError as exc:
        raise SchedulerError(f"{argv[0]} not found") from exc


def _checked(runner: Run, argv: Sequence[str]) -> None:
    if runner(argv) != 0:
        raise SchedulerError(f"{' '.join(argv[:3])} failed")


def windowless(python: Path) -> Path:
    """`pythonw` beside `python` on Windows, so a job opens no console window."""
    quiet = python.with_name("pythonw.exe")
    return quiet if quiet.exists() else python


def launcher(launch: release.Launch, command: str, every: int | None = None) -> str:
    """A script that runs `overview <command>` from the deployed copy."""
    src = str(release.current_src(launch.data_dir))
    lines = [f"# every {every} min" if every else "# from login on", "import os, sys"]
    lines.append(f"sys.path.insert(0, {src!r})")
    if command == "serve":
        pid = str(launch.data_dir / WEB_PID)
        lines.append(f"open({pid!r}, 'w').write(str(os.getpid()))")
    lines += [
        f"sys.argv = ['overview', *{command.split()!r}]",
        "from overview.cli import main",
        "raise SystemExit(main())",
    ]
    return "\n".join(lines) + "\n"


def scripts_dir(data_dir: Path) -> Path:
    return data_dir / "scripts"


# macOS


def agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def label(job: str) -> str:
    return f"overview.{job}"


def plist(launch: release.Launch, job: str, script: Path, every: int | None) -> bytes:
    logs = launch.data_dir / "logs"
    body: dict = {
        "Label": label(job),
        "ProgramArguments": [str(launch.python), "-P", str(script)],
        "StandardOutPath": str(logs / f"{job}.log"),
        "StandardErrorPath": str(logs / f"{job}.log"),
    }
    if every:
        body["StartInterval"] = every * 60
    else:
        body["RunAtLoad"] = True
        body["KeepAlive"] = True
    return plistlib.dumps(body)


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _write_script(launch: release.Launch, job: str, command: str, every: int | None) -> Path:
    folder = scripts_dir(launch.data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / f"{job}.pyw"
    script.write_text(launcher(launch, command, every), encoding="utf-8")
    return script


def launchd_install(
    launch: release.Launch,
    job: str,
    command: str,
    every: int | None,
    agents: Path,
    runner: Run = run,
) -> list[Path]:
    script = _write_script(launch, job, command, every)
    (launch.data_dir / "logs").mkdir(parents=True, exist_ok=True)
    agents.mkdir(parents=True, exist_ok=True)
    path = agents / f"{label(job)}.plist"
    path.write_bytes(plist(launch, job, script, every))
    runner(["launchctl", "bootout", f"{_domain()}/{label(job)}"])  # not loaded yet is fine
    _checked(runner, ["launchctl", "bootstrap", _domain(), str(path)])
    return [script, path]


def launchd_remove(job: str, agents: Path, runner: Run = run) -> list[Path]:
    path = agents / f"{label(job)}.plist"
    if not path.exists():
        return []
    runner(["launchctl", "bootout", f"{_domain()}/{label(job)}"])
    path.unlink()
    return [path]


def launchd_interval(agents: Path) -> int | None:
    try:
        agent = plistlib.loads((agents / f"{label('collect')}.plist").read_bytes())
    except (OSError, plistlib.InvalidFileException):
        return None
    every = agent.get("StartInterval")
    return every // 60 if isinstance(every, int) else None


def launchd_restart(job: str, runner: Run = run) -> None:
    runner(["launchctl", "kickstart", "-k", f"{_domain()}/{label(job)}"])


# Windows


def startup_dir(env: dict[str, str] | None = None) -> Path:
    base = system.config_base(env, "windows")
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def task_install(launch: release.Launch, every: int, runner: Run = run) -> list[Path]:
    script = _write_script(launch, "collect", "collect", every)
    action = f'"{windowless(launch.python)}" -P "{script}"'
    _checked(
        runner,
        ["schtasks", "/Create", "/F", "/TN", TASK, "/SC", "MINUTE", "/MO", str(every)]
        + ["/TR", action],
    )
    return [script]


def task_remove(data_dir: Path, runner: Run = run) -> list[Path]:
    script = scripts_dir(data_dir) / "collect.pyw"
    if not script.exists():
        return []
    runner(["schtasks", "/Delete", "/F", "/TN", TASK])
    script.unlink()
    return [script]


def script_interval(data_dir: Path) -> int | None:
    """Minutes between collections, from the first line of the installed launcher."""
    try:
        first = (scripts_dir(data_dir) / "collect.pyw").read_text(encoding="utf-8")
    except OSError:
        return None
    words = first.split("\n", 1)[0].split()
    return int(words[2]) if len(words) == 4 and words[2].isdigit() else None


def startup_cmd(launch: release.Launch, script: Path) -> str:
    return f'@start "" "{windowless(launch.python)}" -P "{script}"\r\n'


Start = Callable[[Sequence[str]], None]


def _start(argv: Sequence[str]) -> None:
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    subprocess.Popen(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )


def stop_web(data_dir: Path, kill: Callable[[int, int], None] = os.kill) -> bool:
    """Stop the pages started by the launcher. False when none was running."""
    pid_file = data_dir / WEB_PID
    try:
        pid = int(pid_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    pid_file.unlink(missing_ok=True)
    try:
        kill(pid, signal.SIGTERM)
    except OSError:
        return False
    return True


def startup_install(launch: release.Launch, startup: Path, start: Start = _start) -> list[Path]:
    script = _write_script(launch, "web", "serve", None)
    startup.mkdir(parents=True, exist_ok=True)
    entry = startup / "Overview.cmd"
    entry.write_text(startup_cmd(launch, script), encoding="utf-8", newline="")
    stop_web(launch.data_dir)
    start([str(windowless(launch.python)), "-P", str(script)])
    return [script, entry]


def startup_remove(data_dir: Path, startup: Path) -> list[Path]:
    paths = (startup / "Overview.cmd", scripts_dir(data_dir) / "web.pyw")
    removed = [p for p in paths if p.exists()]
    for path in removed:
        path.unlink()
    stop_web(data_dir)
    return removed


def startup_restart(launch: release.Launch, start: Start = _start) -> None:
    script = scripts_dir(launch.data_dir) / "web.pyw"
    if script.exists():
        stop_web(launch.data_dir)
        start([str(windowless(launch.python)), "-P", str(script)])
