import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest

from overview import aw, watcher
from overview.watcher import AFK, MS, NOT_AFK, Afk, Beat, Focus, Morning, Rounds, Window

S = timedelta(seconds=1)


def chrome(title: str) -> Window:
    return Window(address="abc", app="google-chrome", title=title, pid=100)


# --- Hyprland -------------------------------------------------------------------------


def test_an_event_line_splits_into_name_and_payload():
    assert watcher.parse_event("windowtitlev2>>abc,a >> b") == ("windowtitlev2", "abc,a >> b")


def test_focus_changes_and_title_changes_of_the_focused_window_concern_focus():
    assert watcher.concerns_focus("activewindowv2", "abc", None)
    assert watcher.concerns_focus("windowtitlev2", "abc,New title", "abc")
    assert watcher.concerns_focus("windowtitlev2", "0xabc,New title", "abc")
    assert not watcher.concerns_focus("windowtitlev2", "def,A window behind", "abc")
    assert not watcher.concerns_focus("openlayer", "launcher", "abc")


def test_no_focused_window_reads_as_none():
    assert watcher.parse_window({}) is None


def test_the_focused_window_is_read_from_hyprland_json():
    answer = {"address": "0x56", "class": "kitty", "title": "~/notes", "pid": 42, "mapped": True}
    assert watcher.parse_window(answer) == Window("56", "kitty", "~/notes", 42)


def test_the_hyprland_folder_follows_the_variable_or_else_the_newest_instance(tmp_path):
    for name in ("old", "new"):
        (tmp_path / "hypr" / name).mkdir(parents=True)
        (tmp_path / "hypr" / name / ".socket2.sock").touch()
    os.utime(tmp_path / "hypr" / "old" / ".socket2.sock", (1, 1))
    env = {"XDG_RUNTIME_DIR": str(tmp_path), "HYPRLAND_INSTANCE_SIGNATURE": "old"}
    assert watcher.hypr_folder(env).name == "old"
    env["HYPRLAND_INSTANCE_SIGNATURE"] = "gone"
    assert watcher.hypr_folder(env).name == "new"


def test_no_hyprland_is_an_error_that_says_so(tmp_path):
    with pytest.raises(watcher.WatchError, match="Hyprland is not running"):
        watcher.hypr_folder({"XDG_RUNTIME_DIR": str(tmp_path)})


# --- Private windows --------------------------------------------------------------------


def test_a_title_outside_browsers_is_kept():
    window = Window("a", "kitty", "vim notes.md", 1)
    assert watcher.window_data(window, []) == {"app": "kitty", "title": "vim notes.md"}


def test_a_browser_title_is_kept_when_the_extension_reports_that_tab():
    tabs = [{"title": "Example Domain", "url": "https://example.com/", "incognito": False}]
    data = watcher.window_data(chrome("Example Domain - Google Chrome"), tabs)
    assert data == {"app": "google-chrome", "title": "Example Domain - Google Chrome"}


def test_a_browser_title_no_tab_confirms_is_dropped():
    tabs = [{"title": "Inbox", "incognito": False}]
    data = watcher.window_data(chrome("Something private - Google Chrome"), tabs)
    assert data == {"app": "google-chrome", "title": ""}


def test_a_tab_the_extension_marks_private_confirms_nothing():
    tabs = [{"title": "Something private", "incognito": True}]
    assert watcher.window_data(chrome("Something private - Google Chrome"), tabs)["title"] == ""


def test_a_tab_title_confirms_only_the_whole_page_title():
    tabs = [{"title": "Mail"}, {"title": ""}]
    assert watcher.window_data(chrome("Mail from the bank - Google Chrome"), tabs)["title"] == ""


def test_firefox_titles_end_with_an_em_dash():
    window = Window("a", "firefox", "Example — Mozilla Firefox", 1)
    assert watcher.window_data(window, [{"title": "Example"}])["title"] == window.title


def test_web_app_windows_are_not_browsers():
    window = Window("a", "chrome-web.example.com__-Default", "Example chat", 1)
    assert watcher.window_data(window, [])["title"] == "Example chat"


def test_a_short_tab_title_does_not_confirm_a_private_window_that_starts_with_it():
    tabs = [{"title": "Search", "incognito": False}]
    data = watcher.window_data(chrome("Search - something private - Google Chrome"), tabs)
    assert data["title"] == ""


def test_a_browser_whose_title_suffix_is_unknown_never_keeps_its_title():
    window = Window("a", "microsoft-edge", "Example - Profile 1 - Microsoft Edge", 1)
    assert watcher.window_data(window, [{"title": "Example"}])["title"] == ""


def test_the_page_title_is_cut_out_only_with_the_browser_own_suffix():
    assert watcher.page_title("google-chrome", "A - B - Google Chrome") == "A - B"
    assert watcher.page_title("Google-chrome", "A - Google Chrome") == "A"
    assert watcher.page_title("google-chrome", "A - Chromium") is None
    assert watcher.page_title("google-chrome", " - Google Chrome") is None
    assert watcher.page_title("kitty", "A - Google Chrome") is None


def test_no_window_records_nothing():
    assert watcher.window_data(None, []) is None


# --- Sound --------------------------------------------------------------------------------

PARENTS = {300: 200, 200: 100, 100: 1, 900: 1}


def stream(pid: object, corked: bool = False, mute: bool = False) -> dict:
    return {"corked": corked, "mute": mute, "properties": {"application.process.id": str(pid)}}


def test_sound_from_a_process_under_the_front_window_counts():
    assert watcher.plays_sound(100, [stream(300)], PARENTS.get)


def test_sound_from_the_front_window_process_itself_counts():
    assert watcher.plays_sound(100, [stream(100)], PARENTS.get)


def test_sound_from_another_app_does_not_count():
    assert not watcher.plays_sound(100, [stream(900)], PARENTS.get)


def test_paused_and_muted_streams_do_not_count():
    assert not watcher.plays_sound(
        100, [stream(300, corked=True), stream(300, mute=True)], PARENTS.get
    )


def test_streams_without_a_usable_process_id_are_skipped():
    streams = [{"corked": False, "properties": {}}, stream("x"), {"corked": False}]
    assert not watcher.plays_sound(100, streams, PARENTS.get)


def test_a_window_without_a_process_plays_no_sound():
    assert not watcher.plays_sound(0, [stream(0)], PARENTS.get)


@pytest.mark.linux_only
def test_the_parent_of_this_process_is_read_from_proc():
    assert watcher.parent_pid(os.getpid()) == os.getppid()
    assert watcher.parent_pid(10**9) is None


# --- Window events ------------------------------------------------------------------------

A = {"app": "kitty", "title": "a"}
B = {"app": "kitty", "title": "b"}


def test_the_first_window_starts_at_its_first_event(now):
    assert Focus().update(now, A, now - S) == [Beat(A, now - S), Beat(A, now)]


def test_the_same_window_extends_its_event(now):
    focus = Focus()
    focus.update(now, A, None)
    assert focus.update(now + 5 * S, A, None) == [Beat(A, now + 5 * S)]


def test_a_change_closes_the_old_event_where_the_new_one_starts(now):
    focus = Focus()
    focus.update(now, A, None)
    beats = focus.update(now + 6 * S, B, now + 5 * S)
    assert beats == [Beat(A, now + 5 * S), Beat(B, now + 5 * S), Beat(B, now + 6 * S)]


def test_losing_focus_only_closes_the_event(now):
    focus = Focus()
    focus.update(now, A, None)
    assert focus.update(now + 5 * S, None, None) == [Beat(A, now + 5 * S)]
    assert focus.update(now + 10 * S, None, None) == []


# --- Away and present ----------------------------------------------------------------------


def test_present_while_there_is_input(now):
    afk = Afk(now)
    assert afk.tick(now + 5 * S, sound=False) == [Beat(NOT_AFK, now + 5 * S)]


def test_a_pause_shorter_than_three_minutes_stays_present_without_growing(now):
    afk = Afk(now)
    afk.tick(now, False)
    afk.idle(now + 5 * S)
    assert afk.tick(now + 60 * S, False) == [Beat(NOT_AFK, now)]
    assert afk.tick(now + 175 * S, False) == [Beat(NOT_AFK, now)]


def test_away_starts_at_the_last_input_once_three_minutes_passed(now):
    afk = Afk(now)
    afk.tick(now, False)
    afk.idle(now + 5 * S)
    assert afk.tick(now + 185 * S, False) == [Beat(AFK, now + MS, pytest.approx(184.999))]
    assert afk.tick(now + 190 * S, False) == [Beat(AFK, now + MS, pytest.approx(189.999))]


def test_coming_back_ends_away_at_the_input(now):
    afk = Afk(now)
    afk.tick(now, False)
    afk.idle(now + 5 * S)
    afk.tick(now + 200 * S, False)
    afk.active(now + 300 * S)
    assert afk.tick(now + 300 * S, False) == [
        Beat(AFK, now + MS, pytest.approx(299.999)),
        Beat(NOT_AFK, now + 300 * S + MS),
    ]
    assert afk.tick(now + 305 * S, False) == [Beat(NOT_AFK, now + 305 * S)]


def test_sound_from_the_front_window_keeps_present_without_input(now):
    afk = Afk(now)
    afk.tick(now, False)
    afk.idle(now + 5 * S)
    for second in range(10, 600, 5):
        beats = afk.tick(now + second * S, sound=True)
    assert beats == [Beat(NOT_AFK, now + 595 * S)]


def test_away_after_sound_starts_when_the_sound_stopped(now):
    afk = Afk(now)
    afk.tick(now, False)
    afk.idle(now + 5 * S)
    afk.tick(now + 100 * S, sound=True)
    assert afk.tick(now + 200 * S, False) == [Beat(NOT_AFK, now + 100 * S)]
    assert afk.tick(now + 280 * S, False) == [Beat(AFK, now + 100 * S + MS, pytest.approx(179.999))]


def test_away_never_starts_before_present_was_reported(now):
    afk = Afk(now)
    afk.tick(now + 4 * S, False)
    afk.idle(now + 6 * S)
    assert afk.tick(now + 200 * S, False)[0].at == now + 4 * S + MS


def test_a_pause_shorter_than_three_minutes_merges_into_one_present_event():
    assert watcher.AFK_PULSE > (watcher.AFK_AFTER + watcher.TICK).total_seconds()
    assert watcher.WINDOW_PULSE > (watcher.TICK + watcher.SETTLE).total_seconds()


# --- ActivityWatch --------------------------------------------------------------------------


class FakeServer:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = []

    def __call__(self, method, url, body):
        self.calls.append((method, url.removeprefix("http://127.0.0.1:5600/api/0"), body))
        if self.fail:
            raise aw.AwError("not answering")
        if url.endswith("/buckets/"):
            return {
                "aw-watcher-web-chrome": {"type": "web.tab.current"},
                "aw-watcher-window_h": {"type": "currentwindow"},
            }
        if "/events" in url:
            return [{"data": {"title": "Example"}}]
        return None


def test_beats_go_to_the_standard_buckets_with_their_merge_windows(now):
    server = FakeServer()
    reporter = watcher.Reporter(aw.Client(send=server), "h", log=lambda _: None)
    reporter.window([Beat(A, now)])
    reporter.afk([Beat(AFK, now, 2.5)])
    stamp = "2026-12-04T15:00:00+00:00"
    assert server.calls == [
        ("POST", "/buckets/aw-watcher-window_h",
         {"client": "overview-watcher", "type": "currentwindow", "hostname": "h"}),
        ("POST", "/buckets/aw-watcher-afk_h",
         {"client": "overview-watcher", "type": "afkstatus", "hostname": "h"}),
        ("POST", "/buckets/aw-watcher-window_h/heartbeat?pulsetime=7.0",
         {"timestamp": stamp, "duration": 0.0, "data": A}),
        ("POST", "/buckets/aw-watcher-afk_h/heartbeat?pulsetime=186.0",
         {"timestamp": stamp, "duration": 2.5, "data": AFK}),
    ]  # fmt: skip


def test_activitywatch_being_down_is_logged_once_and_never_raised(now):
    logs = []
    reporter = watcher.Reporter(aw.Client(send=FakeServer(fail=True)), "h", logs.append)
    reporter.window([Beat(A, now)])
    reporter.afk([Beat(AFK, now)])
    assert logs == ["ActivityWatch: not answering"]
    assert reporter.tabs() == []


def test_tabs_are_the_newest_event_of_each_browser_bucket():
    server = FakeServer()
    reporter = watcher.Reporter(aw.Client(send=server), "h", log=lambda _: None)
    assert reporter.tabs() == [{"title": "Example"}]
    assert ("GET", "/buckets/aw-watcher-web-chrome/events?limit=1", None) in server.calls


def test_after_a_failed_send_the_buckets_are_created_again(now):
    server = FakeServer()
    reporter = watcher.Reporter(aw.Client(send=server), "h", log=lambda _: None)
    reporter.window([Beat(A, now)])
    server.fail = True
    reporter.window([Beat(A, now + S)])
    server.fail, server.calls = False, []
    reporter.window([Beat(A, now + 2 * S)])
    assert [url for _, url, _ in server.calls][:2] == [
        "/buckets/aw-watcher-window_h",
        "/buckets/aw-watcher-afk_h",
    ]


# --- Lines ------------------------------------------------------------------------------------


def test_lines_are_whole_lines_and_an_end_of_file_is_an_error():
    read_fd, write_fd = os.pipe()
    lines = watcher.Lines(read_fd, "swayidle")
    os.write(write_fd, b"idle\nact")
    assert list(lines.read()) == ["idle"]
    os.write(write_fd, b"ive\n")
    assert list(lines.read()) == ["active"]
    os.close(write_fd)
    with pytest.raises(watcher.WatchError, match="swayidle stopped"):
        list(lines.read())
    os.close(read_fd)


# --- The morning brief ---------------------------------------------------------------------


class Child:
    """A started brief, running until `exit` is set."""

    def __init__(self, exit: int | None = None):
        self.exit = exit

    def poll(self):
        return self.exit


class Starts:
    """Stands in for starting `overview morning` and counts the starts.

    Each start returns the next child given (None: the brief could not start), and after
    those a brief that already ended well.
    """

    def __init__(self, *children):
        self.count = 0
        self.children = list(children)

    def __call__(self):
        self.count += 1
        return self.children.pop(0) if self.children else Child(0)


def unlocked() -> bool:
    return False


def not_asked() -> bool:
    raise AssertionError("the lock screen was asked about without need")


def test_the_brief_starts_once_a_lived_day_at_the_first_input_after_the_warmup(now):
    starts = Starts()
    morning = Morning(starts, UTC)
    morning.step(now, True, not_asked)
    morning.step(now + Morning.WARMUP - MS, True, not_asked)
    assert starts.count == 0
    morning.step(now + Morning.WARMUP, True, unlocked)
    morning.step(now + Morning.WARMUP + 5 * S, True, not_asked)
    assert starts.count == 1
    morning.step(datetime(2026, 12, 5, 3, 59, tzinfo=UTC), True, not_asked)
    assert starts.count == 1
    morning.step(datetime(2026, 12, 5, 4, 0, tzinfo=UTC), True, unlocked)
    assert starts.count == 2


def test_no_brief_while_away_or_behind_the_lock_screen(now):
    starts = Starts()
    morning = Morning(starts, UTC)
    morning.step(now, True, not_asked)
    later = now + Morning.WARMUP
    morning.step(later, False, not_asked)
    morning.step(later + 5 * S, True, lambda: True)
    assert starts.count == 0
    morning.step(later + 10 * S, True, unlocked)
    assert starts.count == 1


def test_a_finished_brief_process_is_let_go(now):
    child = Child()
    morning = Morning(Starts(child), UTC)
    morning.step(now, True, unlocked)
    morning.step(now + Morning.WARMUP, True, unlocked)
    morning.step(now + Morning.WARMUP + 5 * S, True, unlocked)
    assert morning.child is child
    child.exit = 0
    morning.step(now + Morning.WARMUP + 10 * S, True, unlocked)
    assert morning.child is None


def test_a_brief_that_was_not_shown_is_tried_again_later(now):
    failed = Child()
    starts = Starts(failed)
    morning = Morning(starts, UTC)
    morning.step(now, True, not_asked)
    shown = now + Morning.WARMUP
    morning.step(shown, True, unlocked)
    failed.exit = 1
    morning.step(shown + 5 * S, True, not_asked)
    morning.step(shown + 5 * S + Morning.RETRY - MS, True, not_asked)
    assert starts.count == 1
    morning.step(shown + 5 * S + Morning.RETRY, True, unlocked)
    assert starts.count == 2


def test_a_brief_that_could_not_start_is_tried_again_later(now):
    starts = Starts(None)
    morning = Morning(starts, UTC)
    morning.step(now, True, not_asked)
    morning.step(now + Morning.WARMUP, True, unlocked)
    morning.step(now + Morning.WARMUP + Morning.RETRY - MS, True, not_asked)
    assert starts.count == 1
    morning.step(now + Morning.WARMUP + Morning.RETRY, True, unlocked)
    assert starts.count == 2


def test_the_morning_runs_with_the_watchers_own_python_and_import_path(monkeypatch):
    calls = []
    monkeypatch.setattr(
        watcher.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)) or "child"
    )
    assert watcher.start_morning() == "child"
    assert calls == [
        (
            [sys.executable, "-P", "-m", "overview.cli", "morning"],
            {"stdin": subprocess.DEVNULL},
        )
    ]


def test_a_morning_that_cannot_start_never_stops_the_watcher(monkeypatch, capsys):
    def cannot_start(argv, **kw):
        raise OSError(8, "Exec format error")

    monkeypatch.setattr(watcher.subprocess, "Popen", cannot_start)
    assert watcher.start_morning() is None
    assert "watcher: cannot start `overview morning`" in capsys.readouterr().err


# --- Notify rounds ------------------------------------------------------------------------


def test_rounds_wait_for_the_warmup_then_start_when_present_and_unlocked(now):
    starts = Starts()
    rounds = Rounds(starts)
    rounds.step(now, True, not_asked)
    rounds.step(now + Morning.WARMUP - MS, True, not_asked)
    assert starts.count == 0
    rounds.step(now + Morning.WARMUP, True, unlocked)
    assert starts.count == 1


def test_rounds_skip_while_away_or_locked_without_asking_lock_when_away(now):
    starts = Starts()
    rounds = Rounds(starts)
    rounds.step(now, True, not_asked)
    later = now + Morning.WARMUP
    rounds.step(later, False, not_asked)
    rounds.step(later + 5 * S, True, lambda: True)
    assert starts.count == 0
    rounds.step(later + 10 * S, True, unlocked)
    assert starts.count == 1


def test_rounds_wait_for_the_running_child_and_space_starts_by_every(now):
    child = Child(None)
    starts = Starts(child)
    rounds = Rounds(starts)
    rounds.step(now, True, not_asked)
    first = now + Morning.WARMUP
    rounds.step(first, True, unlocked)
    assert starts.count == 1

    rounds.step(first + Rounds.EVERY, True, not_asked)
    assert starts.count == 1

    child.exit = 0
    second = first + Rounds.EVERY + S
    rounds.step(second, True, unlocked)
    assert starts.count == 2
    rounds.step(second + Rounds.EVERY - MS, True, not_asked)
    assert starts.count == 2
    rounds.step(second + Rounds.EVERY, True, unlocked)
    assert starts.count == 3
