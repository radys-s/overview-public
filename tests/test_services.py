import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from overview import services
from overview.release import Launch

LAUNCH = Launch(Path("/usr/bin/python"), Path("/data"))


class FakeSystemctl:
    def __init__(self):
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))


@pytest.mark.posix_only
def test_unit_files_escape_percent_and_quote_paths_with_spaces():
    files = services.unit_files(
        Launch(Path("/opt/my app/100%/bin/python"), Path("/data")),
        Path("/opt/aw server/50%/aw-server"),
    )
    aw = files[services.ACTIVITYWATCH]
    watcher = files[services.WATCHER]
    assert (
        'ExecStart="/opt/aw server/50%%/aw-server" --host 127.0.0.1 --port 5600 --no-legacy-import'
        in aw
    )
    assert 'ExecStart="/opt/my app/100%%/bin/python" -P -m overview.cli watcher run' in watcher
    assert 'Environment="PYTHONPATH=/data/releases/current/src"' in watcher


def test_unit_files_include_wanted_by_and_part_of():
    files = services.unit_files(LAUNCH, Path("/usr/bin/aw-server"))
    aw = files[services.ACTIVITYWATCH]
    watcher = files[services.WATCHER]
    assert "WantedBy=default.target" in aw
    assert "PartOf=graphical-session.target" in watcher
    assert f"After=graphical-session.target {services.ACTIVITYWATCH}" in watcher
    assert f"Wants={services.ACTIVITYWATCH}" in watcher
    assert "WantedBy=graphical-session.target" in watcher


@pytest.mark.posix_only
def test_the_web_service_serves_the_deployed_copy_from_login_on():
    web = services.unit_files(LAUNCH, Path("/usr/bin/aw-server"))[services.WEB]
    assert 'ExecStart="/usr/bin/python" -P -m overview.cli serve' in web
    assert 'Environment="PYTHONPATH=/data/releases/current/src"' in web
    assert "Restart=on-failure" in web
    # Not tied to the graphical session: the pages answer before and after it.
    assert "WantedBy=default.target" in web
    assert "graphical-session" not in web


def test_install_writes_all_files_before_first_systemctl_call_and_in_exact_order(tmp_path):
    units = tmp_path / "units"
    autostart = tmp_path / "autostart"
    seen = []

    def snapshot():
        return (
            sorted(p.name for p in units.iterdir()),
            sorted(p.name for p in autostart.iterdir()),
        )

    def run(args):
        seen.append(("run", list(args), snapshot()))

    def run_quiet(args):
        seen.append(("quiet", list(args), snapshot()))

    written = services.install(
        LAUNCH,
        Path("/usr/bin/aw-server"),
        units,
        autostart,
        run=run,
        run_quiet=run_quiet,
    )
    units_written = [services.ACTIVITYWATCH, services.WATCHER, services.WEB]
    assert [p.name for p in written] == [*units_written, services.AUTOSTART_FILE]
    all_files = (units_written, [services.AUTOSTART_FILE])
    assert seen == [
        ("run", ["daemon-reload"], all_files),
        ("quiet", ["stop", r"app-aw\x2dqt@autostart.service"], all_files),
        ("run", ["enable", *units_written], all_files),
        ("run", ["restart", *units_written], all_files),
    ]


def test_install_leaves_foreign_autostart_override_unchanged(tmp_path):
    units = tmp_path / "units"
    autostart = tmp_path / "autostart"
    autostart.mkdir()
    foreign = autostart / services.AUTOSTART_FILE
    foreign_text = "[Desktop Entry]\nExec=/usr/local/bin/custom-aw-qt\n"
    foreign.write_text(foreign_text, encoding="utf-8")

    run = FakeSystemctl()
    written = services.install(
        LAUNCH,
        Path("/usr/bin/aw-server"),
        units,
        autostart,
        run=run,
        run_quiet=run,
    )
    assert [p.name for p in written] == [services.ACTIVITYWATCH, services.WATCHER, services.WEB]
    assert foreign.read_text(encoding="utf-8") == foreign_text


def test_reinstall_keeps_one_override(tmp_path):
    units = tmp_path / "units"
    autostart = tmp_path / "autostart"
    run = FakeSystemctl()

    services.install(
        LAUNCH,
        Path("/usr/bin/aw-server"),
        units,
        autostart,
        run=run,
        run_quiet=run,
    )
    services.install(
        LAUNCH,
        Path("/usr/bin/aw-server"),
        units,
        autostart,
        run=run,
        run_quiet=run,
    )
    assert sorted(p.name for p in autostart.iterdir()) == [services.AUTOSTART_FILE]
    assert (autostart / services.AUTOSTART_FILE).read_text(
        encoding="utf-8"
    ) == services.AUTOSTART_CONTENT


def test_remove_deletes_only_our_override(tmp_path):
    units = tmp_path / "units"
    autostart = tmp_path / "autostart"
    run = FakeSystemctl()

    services.install(
        LAUNCH,
        Path("/usr/bin/aw-server"),
        units,
        autostart,
        run=run,
        run_quiet=run,
    )
    run.calls.clear()
    removed = services.remove(units, autostart, run=run)
    assert len(removed) == 4
    assert list(units.iterdir()) == []
    assert list(autostart.iterdir()) == []
    assert run.calls == [
        ["disable", "--now", services.ACTIVITYWATCH, services.WATCHER, services.WEB],
        ["daemon-reload"],
    ]

    foreign = autostart / services.AUTOSTART_FILE
    foreign_text = "[Desktop Entry]\nHidden=false\n"
    foreign.write_text(foreign_text, encoding="utf-8")
    services.install(
        LAUNCH,
        Path("/usr/bin/aw-server"),
        units,
        autostart,
        run=run,
        run_quiet=run,
    )
    run.calls.clear()
    removed = services.remove(units, autostart, run=run)
    assert [p.name for p in removed] == [services.ACTIVITYWATCH, services.WATCHER, services.WEB]
    assert foreign.read_text(encoding="utf-8") == foreign_text


def test_remove_without_units_makes_no_systemctl_call(tmp_path):
    units = tmp_path / "units"
    autostart = tmp_path / "autostart"
    run = FakeSystemctl()
    assert services.remove(units, autostart, run=run) == []
    assert run.calls == []


def test_failing_quiet_stop_does_not_stop_install(tmp_path, monkeypatch):
    def failing_run(cmd, capture_output, text):
        return SimpleNamespace(returncode=5, stderr="Unit not loaded.")

    monkeypatch.setattr(subprocess, "run", failing_run)
    run = FakeSystemctl()
    written = services.install(
        LAUNCH,
        Path("/usr/bin/aw-server"),
        tmp_path / "units",
        tmp_path / "autostart",
        run=run,
        run_quiet=services.systemctl_quiet,
    )
    assert len(written) == 4
    assert run.calls == [
        ["daemon-reload"],
        ["enable", *services.UNITS],
        ["restart", *services.UNITS],
    ]


def test_systemctl_quiet_raises_when_systemctl_is_missing(monkeypatch):
    def missing_run(cmd, capture_output, text):
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(subprocess, "run", missing_run)
    with pytest.raises(services.ServiceError, match="systemctl not found"):
        services.systemctl_quiet(["stop", r"app-aw\x2dqt@autostart.service"])


def _install(units, autostart, run):
    return services.install(
        LAUNCH,
        Path("/usr/bin/aw-server"),
        units,
        autostart,
        run=run,
        run_quiet=run,
    )


def test_remove_with_one_unit_left_disables_only_that_unit(tmp_path):
    units, autostart, run = tmp_path / "units", tmp_path / "autostart", FakeSystemctl()
    _install(units, autostart, run)
    (units / services.WATCHER).unlink()
    (units / services.WEB).unlink()
    run.calls.clear()

    removed = services.remove(units, autostart, run=run)

    assert run.calls == [["disable", "--now", services.ACTIVITYWATCH], ["daemon-reload"]]
    assert services.ACTIVITYWATCH in [p.name for p in removed]
    assert list(units.iterdir()) == []


def test_an_override_that_is_not_text_is_left_alone(tmp_path):
    units, autostart, run = tmp_path / "units", tmp_path / "autostart", FakeSystemctl()
    autostart.mkdir()
    foreign = autostart / services.AUTOSTART_FILE
    foreign.write_bytes(b"\xff\xfe not utf-8 \xff")

    written = _install(units, autostart, run)
    removed = services.remove(units, autostart, run=run)

    assert foreign not in written and foreign not in removed
    assert foreign.read_bytes() == b"\xff\xfe not utf-8 \xff"


def test_a_link_at_the_override_path_is_not_written_through(tmp_path):
    units, autostart, run = tmp_path / "units", tmp_path / "autostart", FakeSystemctl()
    autostart.mkdir()
    target = tmp_path / "elsewhere.desktop"
    link = autostart / services.AUTOSTART_FILE
    link.symlink_to(target)

    written = _install(units, autostart, run)
    removed = services.remove(units, autostart, run=run)

    assert not target.exists()
    assert link.is_symlink()
    assert link not in written and link not in removed


def test_state_names_the_missing_systemctl(monkeypatch):
    def missing_run(cmd, capture_output, text):
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(subprocess, "run", missing_run)
    with pytest.raises(services.ServiceError, match="systemctl not found"):
        services.state(services.WATCHER)


def test_without_hyprland_only_the_pages_are_installed_and_aw_qt_keeps_its_autostart(tmp_path):
    calls: list[list[str]] = []
    launch = Launch(tmp_path / "python", tmp_path / "data")
    written = services.install(
        launch,
        tmp_path / "aw-server-rust",
        tmp_path / "units",
        tmp_path / "autostart",
        run=lambda a: calls.append(list(a)),
        run_quiet=lambda a: calls.append(list(a)),
        watcher=False,
    )
    assert written == [tmp_path / "units" / services.WEB]
    assert not (tmp_path / "autostart" / services.AUTOSTART_FILE).exists()
    assert calls == [["daemon-reload"], ["enable", services.WEB], ["restart", services.WEB]]
