from __future__ import annotations

import asyncio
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


@pytest.fixture(autouse=True)
async def _close_api_pools():
    """Each test runs in its own event loop and the API keeps one connection
    pool per loop (apps/api/db.py). Close this test's pool when it ends, or a
    full run holds a pool per test and uses up the server's connections."""
    yield
    from apps.api import db

    loop = id(asyncio.get_running_loop())
    for key in [key for key in db._engines if key[0] == loop]:
        await db._engines.pop(key).dispose()
