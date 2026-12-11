import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest

from overview.cli_inputs import Io, add_to_config, connect, mail_name
from overview.config import ConfigError, load_config

START = '# my config\ngit_authors = ["dev@example.com"]\n'
KEPT = datetime(2027, 3, 1, tzinfo=UTC)


SCHOOL = "https://i4.example.cz/"


class Script:
    """Answers prompts in order and remembers what was asked."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0)


def _no_window(cfg):
    raise AssertionError("no sign-in window was expected")


@pytest.fixture
def config(tmp_path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(START, encoding="utf-8")
    path.chmod(0o644)
    return path


def _run(config, visible, hidden, keyring, signed_in=None, sign_in=_no_window):
    said: list[str] = []
    ask, ask_hidden = Script(*visible), Script(*hidden)
    io = Io(
        ask=ask,
        ask_hidden=ask_hidden,
        say=said.append,
        store=keyring.__setitem__,
        lookup=keyring.get,
        signed_in=lambda cfg: signed_in,
        sign_in=sign_in,
    )
    cfg = connect(config, config.parent / "data", io)
    assert (ask.answers, ask_hidden.answers) == ([], []), "every scripted answer was asked for"
    return cfg, said, ask.prompts + ask_hidden.prompts


@pytest.mark.posix_only
def test_first_run_stores_every_login_and_adds_the_addresses_to_the_config(config):
    keyring: dict[str, str] = {}
    logins = [
        "https://calendar.example/ical/private-a1b2/basic.ics",
        "abcd efgh ijkl mnop",
        "qrst uvwx yzab cdef",
        "i4 pass",
    ]
    cfg, said, prompts = _run(
        config,
        visible=["me@gmail.com", "me@work.example", "", SCHOOL, "novak.ja21", "n"],
        hidden=list(logins),
        keyring=keyring,
    )

    assert keyring == {
        "calendar": "https://calendar.example/ical/private-a1b2/basic.ics",
        "mail-gmail": "abcdefghijklmnop",
        "mail-work": "qrstuvwxyzabcdef",
        "i4": "i4 pass",
    }
    saved = load_config(config, config.parent / "data")
    assert [(a.name, a.address, a.host) for a in saved.mail_accounts] == [
        ("gmail", "me@gmail.com", "imap.gmail.com"),
        ("work", "me@work.example", "imap.gmail.com"),
    ]
    assert (saved.i4_user, cfg.i4_user) == ("novak.ja21", "novak.ja21")
    assert config.read_text(encoding="utf-8").startswith(START)
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert not list(config.parent.glob("*.part"))
    shown = "\n".join(said + prompts)
    assert not [v for v in logins + list(keyring.values()) if v in shown], "a login was shown"


@pytest.mark.posix_only
def test_enter_everywhere_changes_nothing(config):
    keyring: dict[str, str] = {}
    _run(config, visible=["", "", "n"], hidden=[""], keyring=keyring)

    assert keyring == {}
    assert config.read_text(encoding="utf-8") == START
    assert stat.S_IMODE(config.stat().st_mode) == 0o644


def test_a_second_run_offers_each_stored_login_and_enter_keeps_it(config):
    config.write_text(
        START + '\n[[mail_accounts]]\nname = "gmail"\naddress = "me@gmail.com"\n'
        '\n[i4]\nuser = "novak.ja21"\nurl = "https://i4.example.cz/"\n',
        encoding="utf-8",
    )
    keyring = {"calendar": "https://old.example", "mail-gmail": "oldpassword", "i4": "old i4"}
    before = dict(keyring)

    _, said, prompts = _run(
        config, visible=[""], hidden=["", "", ""], keyring=keyring, signed_in=KEPT
    )

    assert keyring == before
    hidden_prompts = [p for p in prompts if "not shown" in p]
    assert len(hidden_prompts) == 3
    assert all("one is stored" in p for p in hidden_prompts)
    assert "  already signed in" in said


def test_an_i4_username_that_does_not_fit_is_asked_again(config):
    keyring: dict[str, str] = {}
    cfg, said, _ = _run(
        config,
        visible=["", SCHOOL, "Novak Jan", "novak.ja21", "n"],
        hidden=["", "pw"],
        keyring=keyring,
    )

    assert cfg.i4_user == "novak.ja21"
    assert keyring == {"i4": "pw"}
    assert any("i4.user must be" in line for line in said)


def test_teams_opens_the_sign_in_window_when_not_signed_in(config):
    windows = []

    def sign_in(cfg):
        windows.append(cfg)
        return KEPT

    _, said, _ = _run(config, visible=["", "", ""], hidden=[""], keyring={}, sign_in=sign_in)

    assert len(windows) == 1
    assert said[-1] == "  signed in"


def test_inputs_that_cannot_work_are_skipped_with_the_reason(config):
    keyring: dict[str, str] = {}
    _, said, _ = _run(
        config,
        visible=["not-an-address", "me@gmail.com", "", "", "n"],
        hidden=["webcal://calendar.example/basic.ics", "  "],
        keyring=keyring,
    )

    assert keyring == {}
    assert config.read_text(encoding="utf-8") == START
    for reason in (
        "  skipped: the address starts with https://",
        "  not a mail address",
        "  skipped: no app password",
    ):
        assert reason in said


def test_an_inbox_already_in_the_config_is_not_added_twice(config):
    with_gmail = START + '\n[[mail_accounts]]\nname = "gmail"\naddress = "me@gmail.com"\n'
    config.write_text(with_gmail, encoding="utf-8")

    _, said, _ = _run(config, visible=["ME@gmail.com", "", "", "n"], hidden=["", ""], keyring={})

    assert "  already added" in said
    assert config.read_text(encoding="utf-8") == with_gmail


def test_a_config_change_that_would_break_the_file_is_not_saved(config):
    with pytest.raises(ConfigError, match="i4.user"):
        add_to_config(config, config.parent, '[i4]\nuser = "Novak Jan"\n')
    assert config.read_text(encoding="utf-8") == START

    with_i4 = START + '\n[i4]\nurl = "https://i4.example"\n'
    config.write_text(with_i4, encoding="utf-8")
    with pytest.raises(ConfigError, match="unreadable"):
        add_to_config(config, config.parent, '[i4]\nuser = "novak.ja21"\n')
    assert config.read_text(encoding="utf-8") == with_i4
    assert not list(config.parent.glob("*.part"))


@pytest.mark.parametrize(
    ("address", "taken", "name"),
    [
        ("me@gmail.com", set(), "gmail"),
        ("other@gmail.com", {"gmail"}, "gmail-2"),
        ("me@Next_App.cz", set(), "next-app"),
        ("me@example", {"example", "example-2"}, "example-3"),
        ("me@.com", set(), "mail"),
    ],
)
def test_a_new_inbox_is_named_after_its_domain(address, taken, name):
    assert mail_name(address, taken) == name
