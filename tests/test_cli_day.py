import argparse
import sys
from datetime import UTC, datetime

import pytest

from overview import cli, cli_day, db, projects, tasks

NOW = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A config and a database of our own, and a fixed clock."""
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("OVERVIEW_CONFIG", str(config))
    monkeypatch.setenv("OVERVIEW_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cli_day, "_now", lambda: NOW)
    conn = db.open(tmp_path / "data" / "overview.sqlite")
    projects.add_project(conn, slug="alpha", name="Alpha", area="personal")
    yield conn
    conn.close()


def test_tasks_can_be_run_through_from_the_terminal(home, capsys):
    assert cli.main(["task", "add", "Fix", "the", "login", "#alpha", "@today"]) == 0
    assert cli.main(["task", "add", "Water plants @daily"]) == 0
    assert cli.main(["task", "add", "Someday idea"]) == 0
    assert "task 1: Fix the login  #alpha  Fri 4 Dec" in capsys.readouterr().out

    assert cli.main(["task", "done", "2"]) == 0
    assert "next one is task 4" in capsys.readouterr().out
    assert cli.main(["task", "move", "3", "mon"]) == 0
    assert cli.main(["task", "list"]) == 0
    out = capsys.readouterr().out
    assert out.index("Today") < out.index("Fix the login") < out.index("Later")
    assert "Water plants  Sat 5 Dec  (daily)" in out
    assert "Someday idea  Mon 7 Dec" in out
    assert "Done today" in out

    assert cli.main(["task", "drop", "1"]) == 0
    assert [t["id"] for t in tasks.open_tasks(home, NOW.date())] == [4, 3]


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["task", "done", "99"], "no task 99"),
        (["task", "add", "x", "#missing"], "no project with the slug"),
        (["task", "move", "1", "soon"], "is not a day"),
        (["task", "add", "@fri"], "has no text"),
    ],
)
def test_a_task_command_that_cannot_work_says_why(home, capsys, argv, message):
    assert cli.main(["task", "add", "one"]) == 0
    assert cli.main(argv) == 2
    assert message in capsys.readouterr().err


class FakeRun:
    def __init__(self, answer: tuple[int, str]):
        self.answer = answer
        self.calls = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        return self.answer if argv[0] == "zenity" else (0, "")


def test_the_hotkey_adds_the_typed_task_and_says_so(home):
    run = FakeRun((0, "Call Alex #alpha @tomorrow\n"))

    assert cli_day.cmd_task_quick(None, run) == 0

    (task,) = tasks.open_tasks(home, NOW.date())
    assert (task["title"], task["project"], task["due_day"]) == (
        "Call Alex",
        "alpha",
        "2026-12-05",
    )
    assert run.calls[1] == [
        "notify-send",
        "--app-name=Overview",
        "Overview",
        "Task 1: Call Alex  #alpha  Sat 5 Dec",
    ]


@pytest.mark.parametrize("answer", [(1, ""), (0, "   \n")])
def test_closing_the_hotkey_window_adds_nothing_and_stays_quiet(home, answer):
    run = FakeRun(answer)
    assert cli_day.cmd_task_quick(None, run) == 0
    assert tasks.open_tasks(home, NOW.date()) == []
    assert [c[0] for c in run.calls] == ["zenity"]


def test_a_hotkey_task_that_cannot_be_stored_is_reported_in_the_notification(home):
    run = FakeRun((0, "Call #nobody"))
    cli_day.cmd_task_quick(None, run)
    assert run.calls[1][-1].startswith("Not added: no project with the slug 'nobody'")


def test_a_challenge_and_its_habit_can_be_run_from_the_terminal(home, capsys):
    assert cli.main(["challenge", "start", "90-day challenge", "--day", "yesterday"]) == 0
    assert "day 1 is Thu 3 Dec, day 90 is Tue 2 Mar" in capsys.readouterr().out
    assert (
        cli.main(
            ["habit", "add", "No scrolling", "--challenge", "90-day challenge"]
            + ["--watch", "instagram.com", "--watch", "youtube.com/shorts"]
        )
        == 0
    )
    assert "laptop: more than 5 min a day on instagram.com, youtube.com/shorts" in (
        capsys.readouterr().out
    )

    assert cli.main(["check", "--day", "yesterday"]) == 0
    assert "No scrolling, Thu 3 Dec: kept ✓   streak 1" in capsys.readouterr().out
    assert cli.main(["check", "no scr", "--no"]) == 0
    assert "Fri 4 Dec: broken ✗   streak 0" in capsys.readouterr().out
    assert cli.main(["habit", "list"]) == 0
    out = capsys.readouterr().out
    assert "No scrolling  (avoid, 90-day challenge: day 2 of 90)" in out
    assert "  ✓ ✗" in out

    assert cli.main(["check", "--day", "mon"]) == 2
    assert "outside the days" in capsys.readouterr().err
    assert cli.main(["habit", "remove", "No scrolling"]) == 0
    assert cli.main(["habit", "list"]) == 0
    assert "no habits" in capsys.readouterr().out


# --- The day -------------------------------------------------------------------------------


def notify(answer: tuple[int, str] = (0, "")):
    calls: list[list[str]] = []

    def run(argv):
        calls.append(list(argv))
        return answer

    return run, calls


def test_the_brief_is_printed_on_request(home, capsys):
    assert cli.main(["brief"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Friday 4 December",
        "Yesterday: nothing tracked.",
        "Tasks: nothing due today.",
    ]


def test_the_brief_notification_shows_once_a_day_for_as_long_as_the_shell_allows(home):
    run, calls = notify()
    args = argparse.Namespace(notify=True)
    assert cli_day.cmd_brief(args, run) == 0
    assert cli_day.cmd_brief(args, run) == 0
    assert calls == [
        [
            "notify-send",
            "--app-name=Overview",
            "--expire-time=30000",
            "Friday 4 December",
            "Yesterday: nothing tracked.\nTasks: nothing due today.",
        ]
    ]


def test_a_failed_brief_notification_is_given_back_for_the_next_try(home, capsys):
    failing, _ = notify((1, "Cannot autolaunch D-Bus without X11 $DISPLAY\n"))
    args = argparse.Namespace(notify=True)
    assert cli_day.cmd_brief(args, failing) == 1
    assert "the notification failed: Cannot autolaunch D-Bus" in capsys.readouterr().err
    run, calls = notify()
    assert cli_day.cmd_brief(args, run) == 0
    assert len(calls) == 1


def test_today_shows_open_habits_tasks_due_and_the_numbers_so_far(home, capsys):
    assert cli.main(["challenge", "start", "90-day challenge", "--day", "yesterday"]) == 0
    assert cli.main(["habit", "add", "Talk to someone", "--challenge", "90-day challenge"]) == 0
    assert cli.main(["task", "add", "Send invoice @today"]) == 0
    assert cli.main(["task", "add", "Someday idea"]) == 0
    capsys.readouterr()

    assert cli.main(["today"]) == 0
    assert [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()] == [
        "Friday 4 December · 90-day challenge: day 2 of 90",
        "",
        "Habits",
        "○ Talk to someone open streak 0",
        "",
        "Tasks",
        "today 1 Send invoice Fri 4 Dec",
        "",
        "So far: nothing tracked.",
    ]


def test_evening_runs_in_the_terminal_until_input_ends(home, monkeypatch, capsys):
    def closed_terminal(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", closed_terminal)
    assert cli.main(["evening"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "Closing Friday 4 December."
    assert out[-1].startswith("Day closed: 0 habit answer(s)")


@pytest.mark.posix_only
def test_the_hotkey_command_runs_the_deployed_copy(home, tmp_path, capsys):
    assert cli.main(["hotkey"]) == 0
    src = tmp_path / "data" / "releases" / "current" / "src"
    assert capsys.readouterr().out == (
        f"env PYTHONPATH={src} {sys.executable} -P -m overview.cli task quick\n"
    )


def test_a_new_habit_is_shown_by_the_id_it_was_stored_under(home, capsys):
    assert cli.main(["habit", "add", "Read"]) == 0
    capsys.readouterr()
    assert cli.main(["habit", "add", "1"]) == 0
    assert capsys.readouterr().out.startswith("1  (")
    assert cli.main(["habit", "add", "No  scrolling"]) == 0
    assert capsys.readouterr().out.startswith("No scrolling  (")
