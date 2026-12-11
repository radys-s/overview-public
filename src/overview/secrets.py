"""Secrets in the desktop keyring: libsecret's `secret-tool` on Linux, the `keyring`
library (Keychain, Windows Credential Locker) on macOS and Windows.

Each secret is stored under the attributes service=overview and name=<name>. A value goes
in through stdin, never the command line, so it does not show in the process list, and
nothing here prints a value or puts one into an error message. The keyring is unlocked
with the session, so the timer and the watcher can read it too.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence

from overview import system

SERVICE = "overview"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
# A locked keyring with nobody to answer its prompt would otherwise wait forever.
TIMEOUT = 15

Run = Callable[..., subprocess.CompletedProcess]


class SecretError(RuntimeError):
    """The keyring could not be reached or refused the request."""


def _name(name: str) -> str:
    if not NAME.fullmatch(name):
        raise SecretError(f"bad secret name {name!r}: use lowercase letters, digits and -")
    return name


def _call(args: Sequence[str], run: Run, value: str | None = None) -> subprocess.CompletedProcess:
    try:
        result = run(
            list(args), input=value, capture_output=True, text=True, timeout=TIMEOUT, check=False
        )
    except FileNotFoundError:
        raise SecretError("secret-tool is missing: install libsecret") from None
    except subprocess.TimeoutExpired:
        raise SecretError("the keyring did not answer: is it unlocked?") from None
    if result.returncode != 0 and result.stderr.strip():
        raise SecretError(f"keyring: {result.stderr.strip().splitlines()[0]}")
    return result


def _keyring():
    """The `keyring` module, for the platforms without secret-tool. A runner passed in by
    the caller always means secret-tool, so tests drive the same path everywhere."""
    import keyring  # noqa: PLC0415 - installed on macOS and Windows only
    import keyring.errors  # noqa: PLC0415

    return keyring


def _native(run: Run | None) -> bool:
    return run is None and system.current() != "linux"


def _keyring_call(action: Callable[[], str | None]) -> str | None:
    try:
        return action()
    except Exception as exc:  # keyring raises its own and backend-specific errors
        raise SecretError(f"keyring: {type(exc).__name__}") from None


def lookup(name: str, run: Run | None = None) -> str | None:
    """The stored value, or None when nothing is stored under this name."""
    if _native(run):
        key, ring = _name(name), _keyring()
        return _keyring_call(lambda: ring.get_password(SERVICE, key)) or None
    run = run or subprocess.run
    result = _call(["secret-tool", "lookup", "service", SERVICE, "name", _name(name)], run)
    if result.returncode != 0 or not result.stdout:
        return None
    return result.stdout


def store(name: str, value: str, run: Run | None = None) -> None:
    if not value:
        raise SecretError(f"nothing to store for {name}: the value is empty")
    if _native(run):
        key, ring = _name(name), _keyring()
        _keyring_call(lambda: ring.set_password(SERVICE, key, value))
        return
    run = run or subprocess.run
    label = f"Overview: {_name(name)}"
    result = _call(
        ["secret-tool", "store", f"--label={label}", "service", SERVICE, "name", name], run, value
    )
    if result.returncode != 0:
        raise SecretError(f"the keyring did not store {name}")


def forget(name: str, run: Run | None = None) -> None:
    """Remove a secret. Removing one that is not stored is not an error."""
    if _native(run):
        key, ring = _name(name), _keyring()

        def delete() -> None:
            try:
                ring.delete_password(SERVICE, key)
            except ring.errors.PasswordDeleteError:
                pass

        _keyring_call(delete)
        return
    run = run or subprocess.run
    _call(["secret-tool", "clear", "service", SERVICE, "name", _name(name)], run)
