import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

from overview import release, scheduler
from overview.release import Launch

SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture
def launch(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "_domain", lambda: "gui/501")
    return Launch(tmp_path / "bin" / "python", tmp_path / "data")


def recorder(code=0):
    calls: list[list[str]] = []

    def run(argv):
        calls.append(list(argv))
        return code

    return calls, run


def test_a_generated_launcher_runs_overview_from_the_deployed_copy(tmp_path):
    data = tmp_path / "data"
    releases = data / "releases"
    (releases / "abc").mkdir(parents=True)
    (releases / "abc" / "src").symlink_to(SRC, target_is_directory=True)
    release.switch(releases, "abc", windows=False)
    script = tmp_path / "help.pyw"
    script.write_text(scheduler.launcher(Launch(Path(sys.executable), data), "--help"))
    done = subprocess.run([sys.executable, "-P", str(script)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert "usage: overview" in done.stdout


def test_the_pages_launcher_leaves_its_process_id(launch):
    text = scheduler.launcher(launch, "serve")
    assert text.splitlines()[0] == "# from login on"
    assert repr(str(launch.data_dir / "web.pid")) in text
    assert "sys.argv = ['overview', *['serve']]" in text


def test_macos_collect_agent_runs_every_interval_and_is_bootstrapped(launch, tmp_path):
    calls, run = recorder()
    agents = tmp_path / "agents"
    written = scheduler.launchd_install(launch, "collect", "collect", 15, agents, run)
    agent = plistlib.loads((agents / "overview.collect.plist").read_bytes())
    assert agent["Label"] == "overview.collect"
    assert agent["StartInterval"] == 900
    assert "KeepAlive" not in agent
    script = launch.data_dir / "scripts" / "collect.pyw"
    assert agent["ProgramArguments"] == [str(launch.python), "-P", str(script)]
    assert written == [script, agents / "overview.collect.plist"]
    assert calls == [
        ["launchctl", "bootout", "gui/501/overview.collect"],
        ["launchctl", "bootstrap", "gui/501", str(agents / "overview.collect.plist")],
    ]
    assert scheduler.launchd_interval(agents) == 15


def test_macos_pages_agent_is_kept_alive(launch, tmp_path):
    scheduler.launchd_install(launch, "web", "serve", None, tmp_path, recorder()[1])
    agent = plistlib.loads((tmp_path / "overview.web.plist").read_bytes())
    assert agent["KeepAlive"] is True and agent["RunAtLoad"] is True
    assert "StartInterval" not in agent


def test_a_failed_bootstrap_is_an_error(launch, tmp_path):
    with pytest.raises(scheduler.SchedulerError):
        scheduler.launchd_install(launch, "web", "serve", None, tmp_path, recorder(5)[1])


def test_macos_remove_boots_out_and_deletes(launch, tmp_path):
    scheduler.launchd_install(launch, "collect", "collect", 5, tmp_path, recorder()[1])
    calls, run = recorder()
    assert scheduler.launchd_remove("collect", tmp_path, run) == [
        tmp_path / "overview.collect.plist"
    ]
    assert calls == [["launchctl", "bootout", "gui/501/overview.collect"]]
    assert scheduler.launchd_remove("collect", tmp_path, run) == []
    assert scheduler.launchd_interval(tmp_path) is None


def test_windows_collect_task_runs_the_launcher_every_interval(launch):
    pythonw = launch.python.with_name("pythonw.exe")
    pythonw.parent.mkdir(parents=True)
    pythonw.touch()
    calls, run = recorder()
    [script] = scheduler.task_install(launch, 10, run)
    assert calls == [
        ["schtasks", "/Create", "/F", "/TN", "Overview\\collect", "/SC", "MINUTE", "/MO", "10"]
        + ["/TR", f'"{pythonw}" -P "{script}"']
    ]
    assert scheduler.script_interval(launch.data_dir) == 10
    calls.clear()
    assert scheduler.task_remove(launch.data_dir, run) == [script]
    assert calls == [["schtasks", "/Delete", "/F", "/TN", "Overview\\collect"]]
    assert scheduler.script_interval(launch.data_dir) is None


def test_windows_pages_start_now_and_from_the_startup_folder(launch, tmp_path):
    started: list[list[str]] = []
    startup = tmp_path / "Startup"
    script, entry = scheduler.startup_install(launch, startup, started.append)
    assert entry.read_bytes() == f'@start "" "{launch.python}" -P "{script}"\r\n'.encode()
    assert started == [[str(launch.python), "-P", str(script)]]
    assert scheduler.startup_remove(launch.data_dir, startup) == [entry, script]


def test_stopping_the_pages_ends_the_recorded_process(tmp_path):
    killed: list[int] = []
    (tmp_path / "web.pid").write_text("4242")
    assert scheduler.stop_web(tmp_path, lambda pid, sig: killed.append(pid))
    assert killed == [4242]
    assert not (tmp_path / "web.pid").exists()
    assert not scheduler.stop_web(tmp_path, lambda pid, sig: killed.append(pid))


def test_the_startup_folder_is_under_appdata():
    folder = scheduler.startup_dir({"APPDATA": "/r"})
    assert folder == Path("/r/Microsoft/Windows/Start Menu/Programs/Startup")


@pytest.mark.skipif(os.name != "nt", reason="junctions exist only on Windows")
def test_windows_switches_releases_with_a_junction(tmp_path):
    for sha in ("one", "two"):
        (tmp_path / sha).mkdir()
        release.switch(tmp_path, sha, windows=True)
        assert (tmp_path / "current").is_junction()
        assert Path(os.readlink(tmp_path / "current")).name == sha
