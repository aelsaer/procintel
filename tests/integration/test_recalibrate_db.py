"""The nightly recalibration on a real database: each measurement runs on a
period that moves with the loaded data, is stored with that period, is used
by the answering modules and shown on the help page; a much smaller sample is
refused, a failing measurement does not stop the others, and a stored one is
not repeated before it is due."""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import (
    act_cpv_codes,
    act_parties,
    analytics_calibrations,
    entities,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.analytics import calibrations, coming_up, direct_award, recalibrate
from services.analytics.backtests import coming_up as coming_up_backtest
from services.analytics.recalibrate import Loaded, loaded_history, recalibrate_due

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")

TODAY = date(2026, 12, 20)
FIRST_MONTH = date(2025, 7, 1)
MONTHS = 18   # July 2025 to December 2026
# Contracts a month. A month counts as loaded from a quarter of the busiest
# month's awards; six keep the fixture's months covered next to the few
# awards other tests may leave in the shared database.
PER_MONTH = 6


def _month(n: int) -> date:
    index = FIRST_MONTH.year * 12 + FIRST_MONTH.month - 1 + n
    return date(index // 12, index % 12 + 1, 15)


async def test_the_figures_are_measured_again_stored_used_and_shown(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    source, buyer = uuid.uuid4(), uuid.uuid4()
    suppliers = [uuid.uuid4() for _ in range(3)]
    processes: list[uuid.UUID] = []
    acts: list[uuid.UUID] = []
    started = datetime.now(timezone.utc)
    calibrations.forget()

    async def act(conn, process: uuid.UUID, act_type: str, on: date, procedure: str, supplier: uuid.UUID | None) -> None:
        act_id = uuid.uuid4()
        acts.append(act_id)
        await conn.execute(procurement_acts.insert().values(
            id=act_id, process_id=process, act_type=act_type, title="Συντήρηση πληροφοριακού συστήματος",
            source_record_id=source, submission_date=on, publication_date=on, amount_net=Decimal("10000"),
            end_date=on + timedelta(days=365) if act_type == "CONTRACT" else None, procedure_type=procedure,
            source_details={"contract_type": "Υπηρεσίες"} if act_type == "CONTRACT" else {},
        ))
        await conn.execute(act_cpv_codes.insert().values(act_id=act_id, cpv_code="72500000", is_primary=True,
                                                         source_record_id=source))
        await conn.execute(act_parties.insert().values(id=uuid.uuid4(), act_id=act_id, entity_id=buyer,
                                                       party_role="BUYER", source_record_id=source))
        if supplier is not None:
            await conn.execute(act_parties.insert().values(id=uuid.uuid4(), act_id=act_id, entity_id=supplier,
                                                           party_role="SUPPLIER", source_record_id=source))

    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source, source_system="TEST", resource_type="contract", source_native_id=str(source),
                content_sha256=uuid.uuid4().hex, payload_uri=f"test://{source}",
                fetched_at=datetime.now(timezone.utc), parse_status="PARSED",
            ))
            await conn.execute(entities.insert(), [
                {"id": buyer, "entity_type": "PUBLIC_BODY", "canonical_name": "Φορέας Μετρήσεων",
                 "normalized_name": "φορεας μετρησεων"},
                *({"id": s, "entity_type": "COMPANY", "canonical_name": f"Ανάδοχος Μετρήσεων {n}",
                   "normalized_name": f"αναδοχος μετρησεων {n}"} for n, s in enumerate(suppliers)),
            ])
            # PER_MONTH contracts a month from July 2025, the last on 15 December
            # 2026; from 2026 on, one of them is a direct award a request preceded.
            for n in range(MONTHS):
                for k in range(PER_MONTH):
                    process = uuid.uuid4()
                    processes.append(process)
                    await conn.execute(procurement_processes.insert().values(
                        id=process, public_id=f"recal-{process}", title="Μετρήσεις", buyer_entity_id=buyer))
                    signed = _month(n) - timedelta(days=k)
                    direct = k == 1 and signed.year == 2026
                    procedure = "Απευθείας ανάθεση" if direct else "Ανοικτή διαδικασία"
                    if direct:
                        await act(conn, process, "REQUEST", signed - timedelta(days=20), procedure, None)
                    await act(conn, process, "CONTRACT", signed, procedure, suppliers[(n + k) % 3])
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))

        async with engine.connect() as conn:
            loaded = await loaded_history(conn, TODAY)
        assert loaded == Loaded(last_award=date(2026, 12, 15), history_from=FIRST_MONTH)

        # Measured on this small fixture, every sample is far under the shipped
        # one's: nothing is stored, the shipped figures stay in use.
        lines: list[str] = []
        outcome = await recalibrate_due(engine, today=TODAY, only=("direct_award", "odds"), log=lines.append)
        assert outcome["direct_award"].startswith("kept the last one -> sample ")
        assert outcome["odds"] == "kept the last one -> nothing could be measured again"
        assert any(line.startswith("recalibration odds COMPETITIVE: kept the last one -> sample ") for line in lines)
        assert calibrations.in_use("direct_award").source == calibrations.FILE
        assert calibrations.in_use("odds").source == calibrations.FILE

        # A measurement that fails does not stop the next one.
        monkeypatch.setattr(recalibrate, "MIN_SAMPLE_SHARE", 0.0)

        async def broken(*args, **kwargs):
            raise RuntimeError("disk full")

        monkeypatch.setattr(coming_up_backtest, "calibration", broken)
        outcome = await recalibrate_due(engine, today=TODAY, only=("coming_up", "payment_record"), log=lambda _: None)
        assert outcome["coming_up"] == "FAILED -> RuntimeError: disk full"
        assert outcome["payment_record"].startswith("stored (2025-07-01..2026-12-20")
        monkeypatch.undo()
        monkeypatch.setattr(recalibrate, "MIN_SAMPLE_SHARE", 0.0)

        lines: list[str] = []
        outcome = await recalibrate_due(engine, today=TODAY, log=lines.append)
        assert outcome["payment_record"].startswith("not due")
        assert outcome["direct_award"].startswith("stored (2026-05-19..2026-08-17")
        assert outcome["repeat_purchase"].startswith("stored (2026-07-03..2026-08-17")
        assert outcome["coming_up"].startswith("stored (2025-07-01..2025-11-15")
        assert outcome["odds"].startswith("stored (2026-07-01..2026-12-15")
        assert any(line.startswith("recalibration coming_up: stored") for line in lines)

        async with engine.connect() as conn:
            rows = {row.name: row for row in (await conn.execute(
                sa.select(analytics_calibrations).where(analytics_calibrations.c.computed_at >= started))).all()}
            await calibrations.refresh_if_stale(conn)
        assert set(rows) == {"payment_record", "direct_award", "repeat_purchase", "coming_up", "odds"}
        assert (rows["coming_up"].period_from, rows["coming_up"].period_to) == (date(2025, 7, 1), date(2025, 11, 15))
        assert rows["payment_record"].data["record"]["contracts"] == PER_MONTH * MONTHS

        # The answering modules use what was stored, not the shipped files.
        stored = coming_up.load_calibration()
        assert stored["anchors"] == {"since": "2025-07-01", "until": "2025-11-15"}
        # July to November 2025: one-year service contracts, each signed again a year later.
        assert stored["kinds"]["SERVICES/YEAR"]["contracts"] == 5 * PER_MONTH
        assert stored["kinds"]["SERVICES/YEAR"]["year_pct"] == 100.0
        assert coming_up.timed_groups() == {}   # the shipped figures show yearly services
        assert direct_award.load_calibration()["requests"] == {"since": "2026-05-19", "until": "2026-08-17"}
        assert direct_award.likely_direct_award(Decimal("10000")) is None  # too few requests to rely on
        # The odds keep the shipped entries for shallow history and replace the
        # full-history ones of each procedures group.
        entries = rows["odds"].data["entries"]
        assert sorted((e["procedures"], e["min_history_months"]) for e in entries) == [
            ("COMPETITIVE", 3), ("COMPETITIVE", 12), ("DIRECT", 3), ("DIRECT", 12)]
        renewed = [e for e in entries if e["min_history_months"] == 12]
        assert all(e["awarded_from"] == "2026-07-01" and "sampled_history_months" in e for e in renewed)
        assert all(set(e["verdicts"]) <= {"GO", "GO_WITH_PARTNER", "CONSIDER", "SKIP"} and e["rules"] for e in renewed)

        # Measured again only when due.
        outcome = await recalibrate_due(engine, today=TODAY, log=lambda _: None)
        assert {name: text.split(" (")[0] for name, text in outcome.items()} == {
            name: "not due" for name in calibrations.NAMES}

        # Shown on the help page, with the period, the date and the next measurement.
        calibrations.forget()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/v1/help/figures")
        assert response.status_code == 200, response.text
        shown = {item["name"]: item for item in response.json()}
        item = shown["coming_up"]
        assert (item["source"], item["period_from"], item["period_to"], item["runs"]) == (
            "DATABASE", "2025-07-01", "2025-11-15", 1)
        measured = datetime.fromisoformat(item["measured_on"]).astimezone(recalibrate.TIMEZONE).date()
        assert date.fromisoformat(item["next_measurement"]) == measured + timedelta(days=7)
        # Bought every month, so the anniversary is no signal: the stored figures say so.
        assert item["lines"] == ["Καμία ομάδα συμβάσεων δεν υπογράφεται ξανά γύρω από την επέτειο πιο συχνά "
                                 "απ' ό,τι σε άλλους μήνες."]
        assert shown["odds"]["source"] == "DATABASE"
        assert date.fromisoformat(shown["odds"]["next_measurement"]) == (
            datetime.fromisoformat(shown["odds"]["measured_on"]).astimezone(recalibrate.TIMEZONE).date()
            + timedelta(days=28))
    finally:
        calibrations.forget()
        async with engine.begin() as conn:
            await conn.execute(analytics_calibrations.delete().where(analytics_calibrations.c.computed_at >= started))
            for table in (act_parties, act_cpv_codes):
                await conn.execute(table.delete().where(table.c.act_id.in_(acts)))
            await conn.execute(procurement_acts.delete().where(procurement_acts.c.id.in_(acts)))
            await conn.execute(procurement_processes.delete().where(procurement_processes.c.id.in_(processes)))
            await conn.execute(sa.text("DELETE FROM buyer_payment_records WHERE buyer_entity_id = :id"), {"id": buyer})
            await conn.execute(entities.delete().where(entities.c.id.in_([buyer, *suppliers])))
            await conn.execute(source_records.delete().where(source_records.c.id == source))
            await conn.execute(sa.text("REFRESH MATERIALIZED VIEW process_rollups"))
        await engine.dispose()


async def test_a_failed_read_keeps_the_figures_and_the_callers_transaction(monkeypatch) -> None:
    engine = create_async_engine((DATABASE_URL or "").replace("postgresql://", "postgresql+asyncpg://", 1))
    calibrations.forget()
    monkeypatch.setattr(calibrations, "_LATEST", sa.text("SELECT name FROM analytics_calibrations_missing"))
    try:
        async with engine.connect() as conn:
            async with conn.begin():
                assert (await conn.execute(sa.text("SELECT 1"))).scalar() == 1
                await calibrations.refresh_if_stale(conn)
                # The savepoint was rolled back; the transaction goes on.
                assert (await conn.execute(sa.text("SELECT 2"))).scalar() == 2
        assert calibrations.in_use("coming_up").source == calibrations.FILE
        # Checked again only after CHECK_SECONDS.
        monkeypatch.undo()
        async with engine.connect() as conn:
            await calibrations.refresh_if_stale(conn)
            assert calibrations._loaded == {}
            await calibrations.refresh_if_stale(conn, max_age=0)
    finally:
        calibrations.forget()
        await engine.dispose()
