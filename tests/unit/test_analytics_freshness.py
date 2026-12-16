from datetime import date, datetime, timezone
from unittest.mock import AsyncMock

import pytest

from apps.api.routers.analytics import data_freshness


class _Result:
    def __init__(self, row: dict):
        self._row = row

    def mappings(self):
        return self

    def one(self):
        return self._row


@pytest.mark.asyncio
async def test_data_freshness_reports_procurement_and_ingestion_dates():
    fetched_at = datetime(2026, 8, 13, 20, 7, tzinfo=timezone.utc)
    conn = AsyncMock()
    conn.execute.return_value = _Result(
        {
            "latest_procurement_date": date(2026, 8, 13),
            "latest_ingestion_at": fetched_at,
        }
    )

    result = await data_freshness(conn)

    assert result.latest_procurement_date == date(2026, 8, 13)
    assert result.latest_ingestion_at == fetched_at
    query = str(conn.execute.await_args.args[0])
    assert "publication_date <= CURRENT_DATE" in query
    assert "decision_date <= CURRENT_DATE" in query
    assert "submission_date <= CURRENT_DATE" in query
