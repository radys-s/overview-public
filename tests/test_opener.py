import argparse
import json
import subprocess
import urllib.error
from datetime import UTC, datetime

import pytest

from overview import cli, cli_day, cli_open, daily, db, opener

NOW = datetime(2026, 12, 7, 6, 30, tzinfo=UTC)
CHROME_APP = {"class": "chrome-127.0.0.1__-Default", "address": "0xabc"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("OVERVIEW_CONFIG", str(config))
    monkeypatch.setenv("OVERVIEW_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cli_day, "_now", lambda: NOW)
    conn = db.open(tmp_path / "data" / "overview.sqlite")
    yield conn
    conn.close()


class Calls:
    def __init__(self, result=(0, "")):
        self.argv, self.result = [], result

    def __call__(self, argv):
        self.argv.append(list(argv))
        return self.result


def test_the_window_is_found_by_its_class_or_its_first_class():
    assert opener.find_window([{"class": "Alacritty", "address": "0x1"}, CHROME_APP]) == "0xabc"
    renamed = {"class": "", "initialClass": "chrome-127.0.0.1__-Default", "address": "0x2"}
    assert opener.find_window([renamed]) == "0x2"
    assert opener.find_window([{"class": "chrome-github.com__-Default", "address": "0x3"}]) is None
    assert opener.find_window([{"class": "chrome-127.0.0.1__-Default"}]) is None


def test_an_open_window_is_focused_instead_of_opening_another():
    focused, started = [], []
    assert opener.open_window(
        lambda: [CHROME_APP], lambda a: focused.append(a) or True, lambda: started.append(1)
    )
    assert focused == ["0xabc"] and started == []


def test_a_window_that_cannot_be_focused_or_is_missing_gets_a_new_one():
    assert opener.open_window(lambda: [CHROME_APP], lambda a: False, lambda: True)
    assert opener.open_window(lambda: [], lambda a: pytest.fail("nothing to focus"), lambda: True)
    assert not opener.open_window(lambda: [], lambda a: False, lambda: False)


class FakeHyprland:
    """hyprctl for the focus tests: which calls it understands, and what is focused."""

    def __init__(self, understands, moves=True):
        self.understands, self.moves = understands, moves
        self.sent, self.focused = [], "0xother"

    def __call__(self, argv, **kw):
        if argv[1] == "activewindow":
            return subprocess.CompletedProcess(argv, 0, json.dumps({"address": self.focused}))
        self.sent.append(argv[1])
        if argv[1] != self.understands:
            return subprocess.CompletedProcess(argv, 7, "")
        if self.moves:
            self.focused = argv[-1].split("address:")[1].split("'")[0]
        return subprocess.CompletedProcess(argv, 0, "ok\n")


@pytest.mark.parametrize(
    ("understands", "sent"), [("eval", ["eval"]), ("dispatch", ["eval", "dispatch"])]
)
def test_focus_speaks_the_language_of_either_hyprland(monkeypatch, understands, sent):
    hyprland = FakeHyprland(understands)
    monkeypatch.setattr(opener.subprocess, "run", hyprland)
    assert opener.focus("0xabc")
    assert hyprland.sent == sent and hyprland.focused == "0xabc"


def test_an_ok_that_leaves_the_focus_alone_is_not_trusted(monkeypatch):
    hyprland = FakeHyprland("eval", moves=False)
    monkeypatch.setattr(opener.subprocess, "run", hyprland)
    assert not opener.focus("0xabc")
    assert hyprland.sent == ["eval", "dispatch"]


def test_only_a_window_address_reaches_hyprlands_lua(monkeypatch):
    monkeypatch.setattr(opener.subprocess, "run", lambda *a, **kw: pytest.fail("ran hyprctl"))
    assert not opener.focus("0xabc' }) os.exit() --")


class FakeChild:
    def __init__(self, code):
        self.code = code

    def wait(self, timeout):
        if self.code is None:
            raise subprocess.TimeoutExpired("launcher", timeout)
        return self.code


@pytest.mark.parametrize(("code", "shown"), [(0, True), (None, True), (1, False)])
def test_a_launch_counts_as_shown_while_running_or_after_a_clean_exit(monkeypatch, code, shown):
    started = []

    def popen(argv, **kw):
        started.append((argv, kw["start_new_session"]))
        return FakeChild(code)

    monkeypatch.setattr(opener.subprocess, "Popen", popen)
    assert opener.launch(wait=0) is shown
    assert started == [(["omarchy-launch-webapp", opener.URL], True)]


def test_without_omarchys_launcher_the_page_opens_in_the_browser(monkeypatch):
    started = []

    def popen(argv, **kw):
        if argv[0] == "omarchy-launch-webapp":
            raise FileNotFoundError(argv[0])
        started.append(argv)
        return FakeChild(0)

    monkeypatch.setattr(opener.subprocess, "Popen", popen)
    assert opener.launch(wait=0)
    assert started == [["xdg-open", opener.URL]]

    def missing(argv, **kw):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(opener.subprocess, "Popen", missing)
    assert not opener.launch(wait=0)


def test_the_server_is_up_only_when_health_answers(monkeypatch):
    class Answer:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(opener.urllib.request, "urlopen", lambda url, timeout: Answer())
    assert opener.server_up()

    def refused(url, timeout):
        raise urllib.error.URLError(ConnectionRefusedError(111, "refused"))

    monkeypatch.setattr(opener.urllib.request, "urlopen", refused)
    assert not opener.server_up()


def test_open_explains_in_a_notification_when_the_pages_are_down(home, capsys):
    run = Calls()
    assert cli_open.cmd_open(argparse.Namespace(), run, lambda: False, lambda: True) == 1
    assert run.argv[0][:3] == ["notify-send", "--app-name=Overview", "Overview is not running"]
    assert "overview watcher install" in capsys.readouterr().err


def test_open_shows_the_window_when_the_pages_answer(home):
    run = Calls()
    assert cli_open.cmd_open(argparse.Namespace(), run, lambda: True, lambda: True) == 0
    assert cli_open.cmd_open(argparse.Namespace(), run, lambda: True, lambda: False) == 1
    assert run.argv == []


def test_the_morning_opens_the_today_page_once_a_lived_day(home):
    run, opened = Calls(), []

    def window():
        opened.append(1)
        return True

    args = argparse.Namespace()
    assert cli_open.cmd_morning(args, run, lambda: True, window) == 0
    assert cli_open.cmd_morning(args, run, lambda: True, window) == 0
    assert opened == [1] and run.argv == []
    assert not daily.claim_brief(home, daily.days.lived_day(NOW), NOW)


def test_the_morning_falls_back_to_the_brief_notification(home):
    run = Calls()
    args = argparse.Namespace()
    assert cli_open.cmd_morning(args, run, lambda: False, lambda: pytest.fail("no window")) == 0
    assert run.argv[0][0] == "notify-send"
    # The notification counted as the day's morning.
    assert cli_open.cmd_morning(args, run, lambda: True, lambda: pytest.fail("shown")) == 0


def test_a_morning_that_showed_nothing_is_tried_again(home):
    failing = Calls((1, "no notification daemon"))
    args = argparse.Namespace()
    assert cli_open.cmd_morning(args, failing, lambda: True, lambda: False) == 1
    shown = []
    assert cli_open.cmd_morning(args, Calls(), lambda: True, lambda: shown.append(1) or True) == 0
    assert shown == [1]


def test_open_and_morning_are_commands():
    parser = cli.build_parser()
    assert parser.parse_args(["open"]).func is cli_open.cmd_open
    assert parser.parse_args(["morning"]).func is cli_open.cmd_morning
