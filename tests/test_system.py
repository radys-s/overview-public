from pathlib import Path

from overview import system
from overview.config import default_config_path, default_data_dir


def test_the_platform_names_the_three_systems():
    assert system.current("linux") == "linux"
    assert system.current("darwin") == "macos"
    assert system.current("win32") == "windows"


def test_linux_keeps_the_xdg_folders():
    env = {"XDG_CONFIG_HOME": "/c", "XDG_DATA_HOME": "/d"}
    assert system.config_base(env, "linux") == Path("/c")
    assert system.data_base(env, "linux") == Path("/d")


def test_windows_uses_appdata_for_config_and_localappdata_for_data():
    env = {"APPDATA": r"C:\Users\a\AppData\Roaming", "LOCALAPPDATA": r"C:\Users\a\AppData\Local"}
    assert system.config_base(env, "windows") == Path(env["APPDATA"])
    assert system.data_base(env, "windows") == Path(env["LOCALAPPDATA"])


def test_macos_uses_application_support():
    support = Path.home() / "Library" / "Application Support"
    assert system.config_base({}, "macos") == support
    assert system.data_base({}, "macos") == support


def test_the_overview_variables_still_win():
    env = {"OVERVIEW_CONFIG": "/x/config.toml", "OVERVIEW_DATA_DIR": "/x/data"}
    assert default_config_path(env) == Path("/x/config.toml")
    assert default_data_dir(env) == Path("/x/data")


def test_linux_notifies_with_notify_send():
    argv = system.notify_argv("T", "B", expire_ms=30000, os_name="linux")
    assert argv == ["notify-send", "--app-name=Overview", "--expire-time=30000", "T", "B"]


def test_macos_quotes_the_text_for_applescript():
    argv = system.notify_argv('Say "hi"', "a\\b", os_name="macos")
    assert argv == ["osascript", "-e", 'display notification "a\\\\b" with title "Say \\"hi\\""']


def test_windows_quotes_the_text_for_powershell():
    argv = system.notify_argv("It's", "done", os_name="windows")
    assert argv[:4] == ["powershell", "-NoProfile", "-NonInteractive", "-Command"]
    assert "CreateTextNode('It''s')" in argv[4]
    assert "CreateTextNode('done')" in argv[4]
