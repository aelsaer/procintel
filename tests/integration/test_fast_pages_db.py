"""Fast tender pages (0.2): what the verdict no longer reads on every page.

- The market's awards per month are kept until process_rollups is rebuilt.
- The lookups of a few companies' awards can use the index on the winner
  lists (migration 86) instead of reading the whole view.

Correctness of the narrowed lookups (same newcomer counts as before) is
covered by test_bid_signals_db.py and test_cpv_market_db.py.

Skipped automatically unless $DATABASE_URL is set.
"""

import os
import uuid
from datetime import date
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from services.analytics import bid_signals

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL not set — see module docstring")

MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "86_process_rollups_supplier_index.sql"


def _asyncpg_url() -> str:
    url = DATABASE_URL
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://") :]
    return url


async def test_monthly_awards_are_kept_until_the_view_is_rebuilt():
    engine = create_async_engine(_asyncpg_url())
    try:
        async with engine.connect() as conn:
            direct = {
                row.month: row.awards
                for row in (await conn.execute(bid_signals._MONTHLY_AWARDS_SQL)).all()
            }
            assert await bid_signals.monthly_awards(conn) == direct
            version = (await conn.execute(bid_signals._ROLLUPS_VERSION_SQL)).scalar_one()
            assert bid_signals._monthly_awards_cache[0] == version

            # Served from memory while the view is unchanged: a planted value
            # under the current version comes back as is.
            bid_signals._monthly_awards_cache = (version, {date(1999, 1, 1): 7})
            assert await bid_signals.monthly_awards(conn) == {date(1999, 1, 1): 7}

            # A rebuild (the nightly refresh) writes a new file: counted again.
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
            await conn.commit()
            assert await bid_signals.monthly_awards(conn) == direct
            assert bid_signals._monthly_awards_cache[0] != version
            await conn.commit()
    finally:
        bid_signals._monthly_awards_cache = None
        await engine.dispose()


async def test_company_award_lookups_can_use_the_winner_list_index():
    engine = create_async_engine(_asyncpg_url())
    ids = [uuid.uuid4(), uuid.uuid4()]
    try:
        async with engine.connect() as conn:
            indexdef = (
                await conn.execute(
                    sa.text(
                        "SELECT indexdef FROM pg_indexes "
                        "WHERE tablename = 'process_rollups' AND indexname = 'ix_process_rollups_suppliers'"
                    )
                )
            ).scalar_one()
            assert "USING gin (supplier_entity_ids)" in indexdef

            # The migration is safe to run on a database that already has it.
            await conn.exec_driver_sql(MIGRATION.read_text())
            await conn.commit()

            # With sequential scans off, a plan that can use the index must;
            # a predicate the index cannot serve would still scan the view.
            await conn.execute(sa.text("SET enable_seqscan = off"))
            plan = "\n".join(
                row[0]
                for row in (
                    await conn.execute(
                        sa.text("EXPLAIN " + bid_signals._COMPETITOR_AWARDS_SQL.text),
                        {
                            "ids": ids,
                            "nuts2": "EL30",
                            "as_of": date(2026, 12, 31),
                            "period_from": date(2025, 1, 1),
                        },
                    )
                ).all()
            )
            assert "ix_process_rollups_suppliers" in plan, plan
            await conn.execute(sa.text("RESET enable_seqscan"))
            await conn.commit()
    finally:
        await engine.dispose()
