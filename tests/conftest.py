import os
import sys
from datetime import UTC, datetime

import pytest

from overview import db, system


def pytest_collection_modifyitems(items):
    """posix_only: POSIX paths and permissions (unit files, key binds, chmod), which
    Windows does not have. linux_only: /proc."""
    skip = {
        "posix_only": os.name == "nt",
        "linux_only": not sys.platform.startswith("linux"),
    }
    for item in items:
        for name, missing in skip.items():
            if missing and item.get_closest_marker(name):
                item.add_marker(pytest.mark.skip(reason=f"{name}: not on {sys.platform}"))


@pytest.fixture(autouse=True)
def no_real_keyring(monkeypatch):
    """secret-tool finds no session bus, so no test can read or change the real keyring."""
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent")


@pytest.fixture(autouse=True)
def on_linux(request, monkeypatch):
    """Tests describe the Linux behaviour unless they pick another system themselves, so
    the suite means the same on every machine that runs it."""
    if request.module.__name__ != "test_system":
        monkeypatch.setattr(system, "current", lambda platform=None: "linux")


@pytest.fixture
def conn():
    """A migrated in-memory database."""
    connection = db.connect(":memory:")
    db.migrate(connection)
    yield connection
    connection.close()


@pytest.fixture
def now():
    """A pinned clock. Tests never read the real time."""
    return datetime(2026, 12, 4, 15, 0, 0, tzinfo=UTC)
