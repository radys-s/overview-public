from datetime import timedelta
from pathlib import Path

import pytest

from overview import cli, timer
from overview.release import Launch

LAUNCH = Launch(Path("/usr/bin/python"), Path("/data"))


class FakeSystemctl:
    def __init__(self):
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))


@pytest.mark.posix_only
def test_service_runs_collect_from_the_deployed_copy():
    files = timer.unit_files(Launch(Path("/opt/my app/.venv/bin/python"), Path("/d")), 15)
    service = files["overview-collect.service"]
    assert 'ExecStart="/opt/my app/.venv/bin/python" -P -m overview.cli collect' in service
    assert 'Environment="PYTHONPATH=/d/releases/current/src"' in service
    assert "Type=oneshot" in service


def test_timer_repeats_at_the_given_interval():
    text = timer.unit_files(LAUNCH, 20)["overview-collect.timer"]
    assert "OnCalendar=*:0/20" in text
    assert "OnUnitActive" not in text
    assert "WantedBy=timers.target" in text


@pytest.mark.parametrize("minutes", [0, -5, 60])
def test_an_interval_outside_one_to_59_minutes_is_refused(minutes):
    with pytest.raises(timer.TimerError, match="between 1 and 59"):
        timer.unit_files(LAUNCH, minutes)


def test_install_writes_the_units_before_it_enables_the_timer(tmp_path):
    seen = []

    def run(args):
        seen.append((list(args), sorted(p.name for p in tmp_path.iterdir())))

    written = timer.install(LAUNCH, 15, tmp_path, run)
    assert [p.name for p in written] == ["overview-collect.service", "overview-collect.timer"]
    both = ["overview-collect.service", "overview-collect.timer"]
    assert seen == [
        (["daemon-reload"], both),
        (["enable", "overview-collect.timer"], both),
        (["restart", "overview-collect.timer"], both),
    ]


def test_installing_again_replaces_the_interval(tmp_path):
    run = FakeSystemctl()
    timer.install(LAUNCH, 15, tmp_path, run)
    timer.install(LAUNCH, 5, tmp_path, run)
    text = (tmp_path / "overview-collect.timer").read_text()
    assert "OnCalendar=*:0/5\n" in text
    assert "0/15" not in text


def test_remove_stops_the_timer_and_deletes_the_units(tmp_path):
    run = FakeSystemctl()
    timer.install(LAUNCH, 15, tmp_path, run)
    run.calls.clear()
    removed = timer.remove(tmp_path, run)
    assert len(removed) == 2
    assert list(tmp_path.iterdir()) == []
    assert run.calls == [["disable", "--now", "overview-collect.timer"], ["daemon-reload"]]


def test_remove_without_units_does_nothing(tmp_path):
    run = FakeSystemctl()
    assert timer.remove(tmp_path, run) == []
    assert run.calls == []


@pytest.mark.parametrize(
    ("delta", "text"),
    [
        (timedelta(seconds=20), "just now"),
        (timedelta(minutes=12), "12 min ago"),
        (timedelta(hours=3, minutes=40), "3 h ago"),
        (timedelta(days=2, hours=5), "2 d ago"),
    ],
)
def test_age_of_the_last_run_is_readable(now, delta, text):
    started = (now - delta).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert cli.ago(started, now) == text


def test_the_installed_interval_is_read_back(tmp_path):
    assert timer.installed_interval(tmp_path) is None
    timer.install(LAUNCH, 20, tmp_path, FakeSystemctl())
    assert timer.installed_interval(tmp_path) == 20
