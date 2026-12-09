import subprocess

import pytest

from overview import secrets
from overview.secrets import SecretError

VALUE = "app-password-value"


class FakeTool:
    """Stands in for secret-tool: one stored value, the calls it saw."""

    def __init__(self, stored: str | None = None, stderr: str = "", raises=None) -> None:
        self.stored = stored
        self.stderr = stderr
        self.raises = raises
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, args, input=None, **kwargs):
        self.calls.append((args, input))
        if self.raises:
            raise self.raises
        if self.stderr:
            return subprocess.CompletedProcess(args, 1, "", self.stderr)
        action = args[1]
        if action == "store":
            self.stored = input
            return subprocess.CompletedProcess(args, 0, "", "")
        if action == "clear":
            self.stored = None
            return subprocess.CompletedProcess(args, 0, "", "")
        if self.stored is None:
            return subprocess.CompletedProcess(args, 1, "", "")
        return subprocess.CompletedProcess(args, 0, self.stored, "")


def test_store_sends_the_value_on_stdin_and_lookup_returns_it():
    tool = FakeTool()
    secrets.store("mail-personal", VALUE, run=tool)
    assert secrets.lookup("mail-personal", run=tool) == VALUE
    for args, _ in tool.calls:
        assert VALUE not in " ".join(args)
        assert args[-4:] == ["service", "overview", "name", "mail-personal"]
    assert tool.calls[0][1] == VALUE


def test_lookup_of_a_missing_secret_is_none_and_forget_removes_it():
    tool = FakeTool(stored=VALUE)
    secrets.forget("i4", run=tool)
    assert secrets.lookup("i4", run=tool) is None


def test_keyring_errors_name_the_problem_never_the_value():
    with pytest.raises(SecretError, match="Cannot autolaunch D-Bus"):
        secrets.lookup("i4", run=FakeTool(stderr="secret-tool: Cannot autolaunch D-Bus\nmore"))
    with pytest.raises(SecretError, match="unlocked"):
        secrets.lookup("i4", run=FakeTool(raises=subprocess.TimeoutExpired("secret-tool", 15)))
    with pytest.raises(SecretError, match="install libsecret"):
        secrets.store("i4", VALUE, run=FakeTool(raises=FileNotFoundError()))
    with pytest.raises(SecretError) as caught:
        secrets.store("i4", VALUE, run=FakeTool(stderr="secret-tool: write failed"))
    assert VALUE not in str(caught.value)


@pytest.mark.parametrize("name", ["", "I4", "mail personal", "a" * 42, "-x", "../x"])
def test_names_are_plain_lowercase_words(name):
    with pytest.raises(SecretError, match="bad secret name"):
        secrets.lookup(name, run=FakeTool())


def test_an_empty_value_is_refused():
    tool = FakeTool()
    with pytest.raises(SecretError, match="empty"):
        secrets.store("calendar", "", run=tool)
    assert tool.calls == []


def test_secret_set_reads_stdin_and_never_prints_the_value(monkeypatch, capsys):
    import io

    from overview import cli

    stored = {}
    monkeypatch.setattr(secrets, "store", lambda name, value: stored.update({name: value}))
    monkeypatch.setattr("sys.stdin", io.StringIO(VALUE + "\n"))
    assert cli.main(["secret", "set", "mail-personal"]) == 0
    assert stored == {"mail-personal": VALUE}
    out = capsys.readouterr()
    assert VALUE not in out.out + out.err
