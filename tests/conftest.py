from datetime import UTC, datetime

import pytest

from overview import db


@pytest.fixture(autouse=True)
def no_real_keyring(monkeypatch):
    """secret-tool finds no session bus, so no test can read or change the real keyring."""
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent")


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
