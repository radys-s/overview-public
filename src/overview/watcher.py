"""Watch the front window and whether the person is at the computer; report both to ActivityWatch.

Two buckets with ActivityWatch's standard names and types, so its own web UI reads them:
`aw-watcher-window_<host>` (app and title of the focused window) and
`aw-watcher-afk_<host>` ("afk" or "not-afk").

Rules chosen on 2026-12-04:
- Away after 3 minutes without input, unless sound plays from the front window's app.
  Sound does not count while the screen is locked.
- Everything is recorded except private browser windows. A private window has the same
  title as a normal one, so a browser title is kept only when the ActivityWatch browser
  extension, which does not run in private windows, reports a tab with that title.

Sources: Hyprland's event socket (focus and title changes), Hyprland's request socket (the
focused window, the lock), `swayidle` (input) and `pactl` (sound). The core below is pure;
`run` connects it to those sources.
"""

from __future__ import annotations

import json
import os
import select
import signal
import socket
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path

from overview import days
from overview.aw import AwError, Client

AFK_AFTER = timedelta(minutes=3)
# swayidle reports "idle" after this many seconds without input, so the last input is
# known to within this much.
INPUT_TIMEOUT = 5
TICK = timedelta(seconds=5)
# A window event waits this long before the window is read, so the browser extension has
# reported the new tab by then and bursts of events are read once.
SETTLE = timedelta(seconds=1)
# Heartbeats closer than this merge into one event. The afk bucket's is longer than
# AFK_AFTER, so a pause shorter than that stays inside one "not-afk" event.
WINDOW_PULSE = (TICK + SETTLE).total_seconds() + 1
AFK_PULSE = (AFK_AFTER + TICK).total_seconds() + 1
MS = timedelta(milliseconds=1)

AFK = {"status": "afk"}
NOT_AFK = {"status": "not-afk"}
BROWSERS = frozenset(
    {"google-chrome", "chromium", "microsoft-edge", "brave-browser", "vivaldi-stable"}
    | {"firefox", "librewolf", "zen"}
)
# What each browser appends to the page title in its window title. A browser missing here
# never has a title recorded: its page title cannot be cut out exactly.
TITLE_SUFFIXES = {
    "google-chrome": " - Google Chrome",
    "chromium": " - Chromium",
    "firefox": " — Mozilla Firefox",
}
WEB_BUCKET_TYPE = "web.tab.current"


class WatchError(RuntimeError):
    """A source the watcher cannot run without is gone; systemd restarts the watcher."""


@dataclass(frozen=True)
class Window:
    address: str
    app: str
    title: str
    pid: int


@dataclass(frozen=True)
class Beat:
    """One heartbeat: `data` held from `at` for `duration` seconds."""

    data: dict
    at: datetime
    duration: float = 0.0


def parse_event(line: str) -> tuple[str, str]:
    """A line from Hyprland's event socket, `name>>payload`."""
    name, _, payload = line.partition(">>")
    return name, payload


def concerns_focus(name: str, payload: str, focused: str | None) -> bool:
    """Whether a Hyprland event can change the focused window or its title."""
    if name == "activewindowv2":
        return True
    if name == "windowtitlev2":
        return payload.partition(",")[0].removeprefix("0x") == focused
    return False


def parse_window(answer: object) -> Window | None:
    """The focused window from Hyprland's `j/activewindow`; None when nothing has focus."""
    if not isinstance(answer, dict) or not answer.get("address"):
        return None
    return Window(
        address=str(answer["address"]).removeprefix("0x"),
        app=str(answer.get("class") or answer.get("initialClass") or ""),
        title=str(answer.get("title") or ""),
        pid=int(answer.get("pid") or 0),
    )


def is_browser(window: Window | None) -> bool:
    return window is not None and window.app.lower() in BROWSERS


def page_title(app: str, title: str) -> str | None:
    """The page title inside a browser window title; None when it cannot be cut out."""
    suffix = TITLE_SUFFIXES.get(app.lower())
    if suffix is None or not title.endswith(suffix):
        return None
    return title.removesuffix(suffix) or None


def confirms(tab: Mapping, page: str | None) -> bool:
    """Whether a tab the extension reported is exactly this page, outside private windows."""
    return page is not None and not tab.get("incognito") and tab.get("title") == page


def window_data(window: Window | None, tabs: Iterable[Mapping]) -> dict | None:
    """What the window bucket records. A browser title needs a tab that confirms it."""
    if window is None:
        return None
    title = window.title
    if is_browser(window):
        page = page_title(window.app, title)
        if not any(confirms(tab, page) for tab in tabs):
            title = ""
    return {"app": window.app, "title": title}


def plays_sound(pid: int, streams: Iterable[Mapping], parent: Callable[[int], int | None]) -> bool:
    """Whether an audible stream comes from process `pid` or a process started under it.

    Browsers play sound from a child process, so the stream's process is followed up its
    parents until the window's process or the top is reached.
    """
    if pid <= 1:
        return False
    for stream in streams:
        if stream.get("corked") or stream.get("mute"):
            continue
        try:
            current: int | None = int(stream["properties"]["application.process.id"])
        except (KeyError, TypeError, ValueError):
            continue
        for _ in range(64):
            if current is None or current <= 1:
                break
            if current == pid:
                return True
            current = parent(current)
    return False


class Focus:
    """Window heartbeats: the focused window's event grows until the window changes."""

    def __init__(self) -> None:
        self.data: dict | None = None

    def update(self, now: datetime, data: dict | None, changed_at: datetime | None) -> list[Beat]:
        """Beats for the window read at `now`; a change is dated to its first event."""
        if data == self.data:
            return [Beat(data, now)] if data is not None else []
        at = min(changed_at or now, now)
        beats = [Beat(self.data, at)] if self.data is not None else []
        if data is not None:
            beats.append(Beat(data, at))
            if at < now:
                beats.append(Beat(data, now))
        self.data = data
        return beats


class Afk:
    """Away or present, with the semantics of ActivityWatch's own afk watcher.

    Activity is input or sound from the front window. Being away starts at the last
    activity, not when the 3 minutes ran out, so time away is not counted as present.
    """

    def __init__(self, now: datetime) -> None:
        self.input_idle = False
        self.last_input = now
        self.last_sound: datetime | None = None
        self.away_since: datetime | None = None
        # End of the "not-afk" event as reported; an "afk" event never starts before it.
        self.reported = now

    def idle(self, at: datetime) -> None:
        """swayidle saw no input for INPUT_TIMEOUT seconds, reported at `at`."""
        self.input_idle = True
        self.last_input = at - timedelta(seconds=INPUT_TIMEOUT)

    def active(self, at: datetime) -> None:
        """swayidle saw input again at `at`."""
        self.input_idle = False
        self.last_input = at

    def tick(self, now: datetime, sound: bool) -> list[Beat]:
        if not self.input_idle:
            self.last_input = now
        if sound:
            self.last_sound = now
        last = max(self.last_input, self.last_sound or self.last_input)
        if self.away_since is None:
            if now - last < AFK_AFTER:
                self.reported = max(self.reported, last)
                return [Beat(NOT_AFK, last)]
            self.away_since = max(last, self.reported) + MS
            return [Beat(AFK, self.away_since, (now - self.away_since).total_seconds())]
        if last > self.away_since:
            beats = [
                Beat(AFK, self.away_since, (last - self.away_since).total_seconds()),
                Beat(NOT_AFK, last + MS),
            ]
            self.away_since, self.reported = None, last + MS
            return beats
        return [Beat(AFK, self.away_since, (now - self.away_since).total_seconds())]


class Morning:
    """Starts the morning at the first input on the unlocked computer of a lived day: the
    Today page in its window, or the brief as a notification when the page cannot open.

    Presence here is input, not sound: a video left playing overnight does not show the
    morning to an empty room. The morning command runs once a day by itself, so a
    restarted watcher that starts it again changes nothing. A morning that was not shown
    (it could not start, or exited with an error) is tried again after RETRY.
    """

    # Until swayidle could have said "idle", "not idle" is the watcher's assumption at
    # start, not input.
    WARMUP = timedelta(seconds=INPUT_TIMEOUT) + TICK
    # Minutes, not a tick: a failure that lasts costs a start every few minutes.
    RETRY = timedelta(minutes=5)

    def __init__(self, start: Callable[[], subprocess.Popen | None], tz: tzinfo | None = None):
        self.start = start
        self.tz = tz
        self.day: date | None = None
        self.child: subprocess.Popen | None = None
        self.not_before: datetime | None = None

    def step(self, now: datetime, present: bool, locked: Callable[[], bool]) -> None:
        if self.not_before is None:
            self.not_before = now + self.WARMUP
        if self.child is not None and (code := self.child.poll()) is not None:
            self.child = None
            if code != 0:
                self._again(now)
        day = days.lived_day(now, self.tz)
        if now < self.not_before or day == self.day or not present or locked():
            return
        self.day = day
        self.child = self.start()
        if self.child is None:
            self._again(now)

    def _again(self, now: datetime) -> None:
        """The morning was not shown: its day is open again after RETRY."""
        self.day = None
        self.not_before = now + self.RETRY


class Rounds:
    """Starts `overview notify` every few minutes while someone is at the keyboard and the
    screen is not locked. One run at a time: a run waits for its notices to close."""

    EVERY = timedelta(minutes=5)

    def __init__(self, start: Callable[[], subprocess.Popen | None]):
        self.start = start
        self.child: subprocess.Popen | None = None
        self.not_before: datetime | None = None

    def step(self, now: datetime, present: bool, locked: Callable[[], bool]) -> None:
        if self.not_before is None:
            self.not_before = now + Morning.WARMUP
        if self.child is not None and self.child.poll() is None:
            return
        self.child = None
        if now < self.not_before or not present or locked():
            return
        self.not_before = now + self.EVERY
        self.child = self.start()


def start_command(command: str) -> subprocess.Popen | None:
    """`overview <command>` from the same Python and import path as the watcher.

    Its errors land in the watcher's journal. It failing never stops the watcher.
    """
    try:
        return subprocess.Popen(
            [sys.executable, "-P", "-m", "overview.cli", command],
            stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        print(f"watcher: cannot start `overview {command}`: {exc}", file=sys.stderr, flush=True)
        return None


def start_morning() -> subprocess.Popen | None:
    return start_command("morning")


def start_notify() -> subprocess.Popen | None:
    return start_command("notify")


class Reporter:
    """Sends beats to the two buckets. ActivityWatch being down loses beats, not the watcher."""

    def __init__(self, client: Client, host: str, log: Callable[[str], None]) -> None:
        self.client = client
        self.host = host
        self.window_bucket = f"aw-watcher-window_{host}"
        self.afk_bucket = f"aw-watcher-afk_{host}"
        self._log = log
        self._ready = False
        self._last_error: str | None = None

    def _failed(self, exc: AwError) -> None:
        if str(exc) != self._last_error:
            self._log(f"ActivityWatch: {exc}")
        self._last_error = str(exc)

    def ready(self) -> bool:
        if not self._ready:
            try:
                for bucket, kind in (
                    (self.window_bucket, "currentwindow"),
                    (self.afk_bucket, "afkstatus"),
                ):
                    self.client.ensure_bucket(bucket, kind, "overview-watcher", self.host)
            except AwError as exc:
                self._failed(exc)
                return False
            self._ready = True
        return True

    def send(self, bucket: str, beats: Iterable[Beat], pulsetime: float) -> None:
        if not self.ready():
            return
        try:
            for beat in beats:
                self.client.heartbeat(bucket, beat.at, beat.data, pulsetime, beat.duration)
        except AwError as exc:
            # The server may have come back with an empty database: create the buckets again.
            self._ready = False
            self._failed(exc)
            return
        if self._last_error:
            self._log("ActivityWatch: reachable again")
            self._last_error = None

    def window(self, beats: Iterable[Beat]) -> None:
        self.send(self.window_bucket, beats, WINDOW_PULSE)

    def afk(self, beats: Iterable[Beat]) -> None:
        self.send(self.afk_bucket, beats, AFK_PULSE)

    def tabs(self) -> list[dict]:
        """The newest tab each browser extension reported; none when unreachable."""
        try:
            return [
                event.get("data") or {}
                for name, meta in self.client.buckets().items()
                if isinstance(meta, dict) and meta.get("type") == WEB_BUCKET_TYPE
                for event in self.client.events(name, limit=1)
            ]
        except AwError:
            return []


# --- The sources -------------------------------------------------------------------------


def hypr_folder(env: Mapping[str, str]) -> Path:
    """The running Hyprland's socket folder; the newest one when the variable is stale."""
    runtime = Path(env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "hypr"
    signature = env.get("HYPRLAND_INSTANCE_SIGNATURE")
    if signature and (runtime / signature / ".socket2.sock").exists():
        return runtime / signature
    sockets = sorted(runtime.glob("*/.socket2.sock"), key=lambda p: p.stat().st_mtime)
    if not sockets:
        raise WatchError(f"Hyprland is not running: no socket in {runtime}")
    return sockets[-1].parent


def hypr_request(folder: Path, command: str) -> object:
    """Ask Hyprland over its request socket, as `hyprctl` does, without starting it."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(2)
            conn.connect(str(folder / ".socket.sock"))
            conn.sendall(command.encode())
            chunks = []
            while chunk := conn.recv(65536):
                chunks.append(chunk)
    except OSError as exc:
        raise WatchError(f"Hyprland did not answer {command!r}: {exc}") from None
    try:
        return json.loads(b"".join(chunks) or b"{}")
    except json.JSONDecodeError:
        raise WatchError(f"Hyprland sent something that is not JSON for {command!r}") from None


def is_locked(folder: Path) -> bool:
    answer = hypr_request(folder, "j/locked")
    return isinstance(answer, dict) and bool(answer.get("locked"))


def sound_streams() -> list[dict]:
    """Playback streams as PipeWire's PulseAudio server lists them; none if it cannot."""
    try:
        done = subprocess.run(
            ["pactl", "-f", "json", "list", "sink-inputs"],
            capture_output=True,
            timeout=5,
        )
        streams = json.loads(done.stdout) if done.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return []
    return [s for s in streams if isinstance(s, dict)] if isinstance(streams, list) else []


def parent_pid(pid: int) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # The process name is in parentheses and may hold spaces; the parent follows the state.
    fields = stat.rpartition(")")[2].split()
    return int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else None


class Lines:
    """Whole lines from a file descriptor that select() said is readable."""

    def __init__(self, fd: int, name: str) -> None:
        self.fd = fd
        self.name = name
        self._rest = b""

    def read(self) -> Iterator[str]:
        chunk = os.read(self.fd, 65536)
        if not chunk:
            raise WatchError(f"{self.name} stopped")
        *lines, self._rest = (self._rest + chunk).split(b"\n")
        for line in lines:
            yield line.decode("utf-8", "replace")


def run(
    reporter: Reporter,
    folder: Path,
    log: Callable[[str], None],
    morning: Morning | None = None,
    rounds: Rounds | None = None,
) -> None:
    """Watch until a source disappears. Each step is dated by the wall clock in UTC."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as events:
        try:
            events.connect(str(folder / ".socket2.sock"))
            idle = subprocess.Popen(
                ["swayidle", "timeout", str(INPUT_TIMEOUT), "echo idle", "resume", "echo active"],
                stdout=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
            )
        except OSError as exc:
            raise WatchError(f"cannot start: {exc}") from None
        try:
            _watch(
                reporter,
                folder,
                log,
                events,
                idle,
                morning or Morning(lambda: None),
                rounds or Rounds(lambda: None),
            )
        finally:
            idle.terminate()
            try:
                idle.wait(timeout=2)
            except subprocess.TimeoutExpired:
                idle.kill()


def _watch(
    reporter: Reporter,
    folder: Path,
    log: Callable[[str], None],
    events: socket.socket,
    idle: subprocess.Popen,
    morning: Morning,
    rounds: Rounds,
) -> None:
    assert idle.stdout is not None
    sources = {
        events.fileno(): Lines(events.fileno(), "Hyprland's event socket"),
        idle.stdout.fileno(): Lines(idle.stdout.fileno(), "swayidle"),
    }
    focus, window = Focus(), None
    afk = Afk(datetime.now(UTC))
    changed_at: datetime | None = datetime.now(UTC)
    next_tick = datetime.now(UTC)

    def afk_step(now: datetime) -> None:
        sound = False
        if afk.input_idle and window is not None:
            sound = plays_sound(window.pid, sound_streams(), parent_pid)
            if sound:
                sound = not is_locked(folder)
        reporter.afk(afk.tick(now, sound))

    log(f"watching Hyprland at {folder.name}; reporting to {reporter.window_bucket}")
    while True:
        due = changed_at + SETTLE if changed_at else next_tick
        wait = max(0.0, (due - datetime.now(UTC)).total_seconds())
        ready, _, _ = select.select(list(sources), [], [], wait)
        now = datetime.now(UTC)
        for fd in ready:
            for line in sources[fd].read():
                if fd == events.fileno():
                    name, payload = parse_event(line)
                    if concerns_focus(name, payload, window.address if window else None):
                        changed_at = changed_at or now
                elif line == "idle":
                    afk.idle(now)
                    afk_step(now)
                elif line == "active":
                    afk.active(now)
                    afk_step(now)
        if now < due:
            continue
        window = parse_window(hypr_request(folder, "j/activewindow"))
        tabs = reporter.tabs() if is_browser(window) else []
        reporter.window(focus.update(now, window_data(window, tabs), changed_at))
        afk_step(now)
        morning.step(now, not afk.input_idle, lambda: is_locked(folder))
        rounds.step(now, not afk.input_idle, lambda: is_locked(folder))
        changed_at, next_tick = None, now + TICK


def main() -> int:
    """`overview watcher run`: the entry point of the systemd service."""

    def log(message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    reporter = Reporter(Client(), socket.gethostname(), log)
    try:
        run(reporter, hypr_folder(os.environ), log, Morning(start_morning), Rounds(start_notify))
    except WatchError as exc:
        log(f"watcher: {exc}")
        return 1
    return 0
