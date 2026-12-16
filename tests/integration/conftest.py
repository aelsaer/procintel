from __future__ import annotations

import os
from urllib.parse import urlparse

import pytest


def pytest_configure() -> None:
    """Refuse to run mutating integration tests against a serving database."""
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        return
    database_name = urlparse(database_url.replace("postgresql+asyncpg://", "postgresql://", 1)).path.lstrip("/")
    explicitly_allowed = os.environ.get("PROCINTEL_ALLOW_LIVE_DB_TESTS", "").lower() in {
        "1", "true", "yes",
    }
    if "test" in database_name.lower() or os.environ.get("CI") or explicitly_allowed:
        return
    raise pytest.UsageError(
        "Integration tests mutate data. Point DATABASE_URL to a database whose "
        "name contains 'test', or set PROCINTEL_ALLOW_LIVE_DB_TESTS=true only "
        "for an isolated disposable database."
    )
