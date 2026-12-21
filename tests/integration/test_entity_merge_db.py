"""Merging a company recorded under a mistyped ΑΦΜ into the real one moves its
records, keeps the typo as an alias, and can be undone exactly."""

from __future__ import annotations

import os
import random
import uuid
from datetime import date, datetime, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.domain.tables import (
    act_parties,
    company_filings,
    entities,
    entity_contacts,
    entity_identifiers,
    entity_merge_log,
    procurement_acts,
    procurement_processes,
    source_records,
)
from services.entity_resolution.merge import MergeError, merge_entities, move_leftovers, undo_merge
from services.entity_resolution.resolve import find_or_create_entity_by_afm
from services.ingestion.connectors.khmdhs.afm import valid_greek_afm

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL is not set")


def _url() -> str:
    return "postgresql+asyncpg://" + DATABASE_URL.split("://", 1)[1]


def valid_afm() -> str:
    while True:
        head = "".join(random.choice("0123456789") for _ in range(8))
        total = sum(int(digit) * 2 ** (8 - index) for index, digit in enumerate(head))
        number = head + str(total % 11 % 10)
        if valid_greek_afm(number):
            return number


def typo_of(number: str) -> str:
    for index in range(1, 9):
        for digit in "0123456789":
            typo = number[:index] + digit + number[index + 1:]
            if typo != number and not valid_greek_afm(typo):
                return typo
    raise AssertionError("no failing typo")


class World:
    """One buyer, the real company, its mistyped duplicate and their records."""

    def __init__(self) -> None:
        self.token = uuid.uuid4().hex[:8]
        self.source, self.buyer, self.process = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        self.real, self.duplicate = uuid.uuid4(), uuid.uuid4()
        self.afm = valid_afm()
        self.typo = typo_of(self.afm)
        self.award, self.contract, self.payment = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    async def create(self, conn, *, real_name: str, duplicate_name: str) -> None:
        now = datetime.now(timezone.utc)
        await conn.execute(source_records.insert().values(
            id=self.source, source_system="KHMDHS", resource_type="contract", source_native_id=self.token,
            content_sha256=uuid.uuid4().hex * 2, payload_uri=f"test://{self.token}", fetched_at=now,
            license_code="TEST", attribution_text="Merge fixture", parse_status="PARSED",
        ))
        await conn.execute(entities.insert(), [
            {"id": self.buyer, "entity_type": "PUBLIC_BODY", "canonical_name": f"ΔΗΜΟΣ {self.token}",
             "normalized_name": f"ΔΗΜΟΣ {self.token}"},
            {"id": self.real, "entity_type": "COMPANY", "canonical_name": real_name, "normalized_name": real_name},
            {"id": self.duplicate, "entity_type": "COMPANY", "canonical_name": duplicate_name,
             "normalized_name": duplicate_name},
        ])
        await conn.execute(entity_identifiers.insert(), [
            {"id": uuid.uuid4(), "entity_id": self.real, "scheme": "AFM", "value_raw": self.afm,
             "value_normalized": self.afm, "country_code": "GR", "confidence": 1, "identifier_valid": True,
             "match_eligibility": "ELIGIBLE"},
            {"id": uuid.uuid4(), "entity_id": self.duplicate, "scheme": "AFM", "value_raw": self.typo,
             "value_normalized": self.typo, "country_code": "GR", "confidence": 1, "identifier_valid": False,
             "match_eligibility": "RESTRICTED"},
        ])
        await conn.execute(procurement_processes.insert().values(
            id=self.process, public_id=f"merge-{self.token}", title=f"merge {self.token}", buyer_entity_id=self.buyer,
        ))
        await conn.execute(procurement_acts.insert(), [
            {"id": act_id, "process_id": self.process, "act_type": act_type, "title": f"{act_type} {self.token}",
             "submission_date": date(2026, 3, 1), "publication_date": date(2026, 3, 1), "source_record_id": self.source}
            for act_id, act_type in ((self.award, "AWARD"), (self.contract, "CONTRACT"), (self.payment, "PAYMENT"))
        ])
        await conn.execute(act_parties.insert(), [
            {"id": uuid.uuid4(), "act_id": self.award, "entity_id": self.duplicate, "party_role": "SUPPLIER", "amount": 1000},
            {"id": uuid.uuid4(), "act_id": self.contract, "entity_id": self.duplicate, "party_role": "SUPPLIER", "amount": 1000},
            {"id": uuid.uuid4(), "act_id": self.payment, "entity_id": self.real, "party_role": "SUPPLIER", "amount": 400},
        ])

    async def delete(self, conn) -> None:
        ids = [self.real, self.duplicate, self.buyer]
        logs = sa.select(entity_merge_log.c.id).where(
            sa.or_(entity_merge_log.c.merged_entity_id.in_(ids), entity_merge_log.c.surviving_entity_id.in_(ids)))
        await conn.execute(sa.text("DELETE FROM entity_merge_moves WHERE merge_log_id IN (SELECT id FROM entity_merge_log "
                                   "WHERE merged_entity_id = ANY(:ids) OR surviving_entity_id = ANY(:ids))"), {"ids": ids})
        await conn.execute(entity_merge_log.delete().where(entity_merge_log.c.id.in_(logs)))
        await conn.execute(act_parties.delete().where(act_parties.c.act_id.in_([self.award, self.contract, self.payment])))
        await conn.execute(procurement_acts.delete().where(procurement_acts.c.process_id == self.process))
        await conn.execute(procurement_processes.delete().where(procurement_processes.c.id == self.process))
        await conn.execute(company_filings.delete().where(company_filings.c.entity_id.in_(ids)))
        await conn.execute(entity_contacts.delete().where(entity_contacts.c.entity_id.in_(ids)))
        await conn.execute(entity_identifiers.delete().where(entity_identifiers.c.entity_id.in_(ids)))
        await conn.execute(entities.update().where(entities.c.id.in_(ids)).values(merged_into_id=None))
        await conn.execute(entities.delete().where(entities.c.id.in_(ids)))
        await conn.execute(source_records.delete().where(source_records.c.id == self.source))


async def suppliers(conn, entity_id) -> int:
    return (await conn.execute(sa.select(sa.func.count()).select_from(act_parties).where(
        act_parties.c.entity_id == entity_id, act_parties.c.party_role == "SUPPLIER"))).scalar_one()


async def test_a_merge_moves_records_keeps_the_typo_as_an_alias_and_undoes_exactly() -> None:
    engine = create_async_engine(_url())
    world = World()
    try:
        async with engine.begin() as conn:
            await world.create(conn, real_name="ΚΑΛΤΕΚ ΜΟΝ. Α.Ε.", duplicate_name="ΚΑΛΤΕΚ Α.Ε.")
            await conn.execute(company_filings.insert(), [
                # The same filing on both: it stays on the duplicate, the real company has it.
                {"id": uuid.uuid4(), "entity_id": world.real, "source": "GEMI", "reference": f"{world.token}-1", "kind": "FINANCIAL_STATEMENTS"},
                {"id": uuid.uuid4(), "entity_id": world.duplicate, "source": "GEMI", "reference": f"{world.token}-1", "kind": "FINANCIAL_STATEMENTS"},
                {"id": uuid.uuid4(), "entity_id": world.duplicate, "source": "GEMI", "reference": f"{world.token}-2", "kind": "FINANCIAL_STATEMENTS"},
            ])
            await conn.execute(entity_contacts.insert().values(
                id=uuid.uuid4(), entity_id=world.duplicate, contact_type="EMAIL", value_raw="info@example.test",
                value_normalized="info@example.test",
            ))

        async with engine.begin() as conn:
            merge_id, moved = await merge_entities(
                conn, merged_id=world.duplicate, surviving_id=world.real, reason="test", evidence={"t": world.token},
                performed_by="test",
            )
        assert moved["act_parties.entity_id"] == 2
        assert moved["company_filings.entity_id"] == 1
        assert moved["entity_contacts.entity_id"] == 1
        async with engine.connect() as conn:
            assert await suppliers(conn, world.real) == 3
            assert await suppliers(conn, world.duplicate) == 0
            left = (await conn.execute(sa.select(company_filings.c.reference).where(
                company_filings.c.entity_id == world.duplicate))).scalars().all()
            assert left == [f"{world.token}-1"]
            status = (await conn.execute(sa.select(entities.c.status, entities.c.merged_into_id).where(
                entities.c.id == world.duplicate))).one()
            assert tuple(status) == ("MERGED", world.real)
            schemes = dict((await conn.execute(sa.select(entity_identifiers.c.value_normalized, entity_identifiers.c.scheme)
                                               .where(entity_identifiers.c.entity_id == world.real))).all())
            assert schemes == {world.afm: "AFM", world.typo: "AFM_ALIAS"}

        # A later record with the same typo goes to the real company.
        async with engine.begin() as conn:
            found = await find_or_create_entity_by_afm(
                conn, afm_raw=world.typo, afm_normalized=world.typo, afm_checksum_valid=False,
                name="ΚΑΛΤΕΚ Α.Ε.", entity_type="COMPANY", source_record_id=None,
            )
            assert found == world.real
            await conn.execute(act_parties.insert().values(
                id=uuid.uuid4(), act_id=world.award, entity_id=world.real, party_role="SUPPLIER", amount=5,
            ))
            with pytest.raises(MergeError):
                await merge_entities(conn, merged_id=world.duplicate, surviving_id=world.real, reason="again",
                                     evidence={}, performed_by="test")

        # A record the collector matched to the duplicate just before the merge committed.
        async with engine.begin() as conn:
            await conn.execute(act_parties.insert().values(
                id=uuid.uuid4(), act_id=world.contract, entity_id=world.duplicate, party_role="SUPPLIER", amount=7,
            ))
        async with engine.begin() as conn:
            assert await move_leftovers(conn, merge_id) == {"act_parties.entity_id": 1}
            assert await move_leftovers(conn, merge_id) == {}
        async with engine.connect() as conn:
            assert await suppliers(conn, world.duplicate) == 0

        async with engine.begin() as conn:
            restored = await undo_merge(conn, merge_id, reverted_by="test")
        assert restored["act_parties.entity_id"] == 3
        async with engine.begin() as conn:
            assert await move_leftovers(conn, merge_id) == {}  # undone merges are left alone
        async with engine.connect() as conn:
            assert await suppliers(conn, world.duplicate) == 3  # its two and the one swept after the merge
            assert await suppliers(conn, world.real) == 2  # its own payment and the record that came after the merge
            status = (await conn.execute(sa.select(entities.c.status, entities.c.merged_into_id).where(
                entities.c.id == world.duplicate))).one()
            assert tuple(status) == ("ACTIVE", None)
            typo = (await conn.execute(sa.select(entity_identifiers.c.entity_id, entity_identifiers.c.scheme).where(
                entity_identifiers.c.value_normalized == world.typo))).one()
            assert tuple(typo) == (world.duplicate, "AFM")
            filings = (await conn.execute(sa.select(sa.func.count()).select_from(company_filings).where(
                company_filings.c.entity_id == world.duplicate))).scalar_one()
            assert filings == 2
        async with engine.begin() as conn:
            with pytest.raises(MergeError):
                await undo_merge(conn, merge_id, reverted_by="test")
    finally:
        async with engine.begin() as conn:
            await world.delete(conn)
        await engine.dispose()


async def test_the_fix_script_merges_typos_and_registered_names_but_not_people(tmp_path) -> None:
    import csv

    from scripts.fix_mistyped_afm import plan_and_apply, undo_all

    engine = create_async_engine(_url())
    typo, person = World(), World()
    try:
        async with engine.begin() as conn:
            await typo.create(conn, real_name=f"ΔΟΚΙΜΗ{typo.token.upper()} ΜΟΝ. Α.Ε.",
                              duplicate_name=f"ΔΟΚΙΜΗ{typo.token.upper()} Α.Ε.")
            # A person's name with an unrelated invalid ΑΦΜ: people share names, so it stays apart.
            await person.create(conn, real_name=f"ΠΑΠΑΔΟΠΟΥΛΟΣ{person.token.upper()} ΓΕΩΡΓΙΟΣ",
                                duplicate_name=f"ΠΑΠΑΔΟΠΟΥΛΟΣ{person.token.upper()} ΓΕΩΡΓΙΟΣ")
            await conn.execute(entity_identifiers.update().where(
                entity_identifiers.c.entity_id == person.duplicate).values(
                value_raw="12345678", value_normalized=f"1{person.token[:7].translate(str.maketrans('abcdef', '123456'))}"))

        plan = tmp_path / "plan.csv"
        result = await plan_and_apply(DATABASE_URL, str(plan), apply=True)
        assert result["merged (TYPO)"] >= 1
        rows = {row["entity_id"]: row for row in csv.DictReader(open(plan, encoding="utf-8-sig"))}
        assert rows[str(typo.duplicate)]["action"] == "merge (TYPO)"
        assert rows[str(person.duplicate)]["action"] == "keep apart"
        async with engine.connect() as conn:
            assert await suppliers(conn, typo.real) == 3
            assert await suppliers(conn, person.duplicate) == 2

        undone = await undo_all(DATABASE_URL)
        assert undone["undone"] >= 1
        async with engine.connect() as conn:
            assert await suppliers(conn, typo.duplicate) == 2
    finally:
        async with engine.begin() as conn:
            await typo.delete(conn)
            await person.delete(conn)
        await engine.dispose()


# Columns that point at a company but are not moved by a merge, and why.
NOT_MOVED = {
    ("entity_identifiers", "entity_id"): "moved separately, the ΑΦΜ kept as an alias",
    ("entity_merge_log", "surviving_entity_id"): "the merge record itself",
    ("entity_merge_log", "merged_entity_id"): "the merge record itself",
    ("entity_match_candidates", "entity_a_id"): "review history",
    ("entity_match_candidates", "entity_b_id"): "review history",
    ("buyer_payment_records", "buyer_entity_id"): "a daily cache; the survivor's record is measured again",
}


async def test_every_column_that_points_at_a_company_is_moved_or_left_on_purpose() -> None:
    from services.entity_resolution.merge import MOVES

    engine = create_async_engine(_url())
    try:
        async with engine.connect() as conn:
            columns = set((await conn.execute(sa.text(
                """
                SELECT source.relname, attribute.attname
                FROM pg_constraint constraint_
                JOIN pg_class source ON source.oid = constraint_.conrelid
                JOIN pg_attribute attribute
                  ON attribute.attrelid = constraint_.conrelid AND attribute.attnum = ANY(constraint_.conkey)
                WHERE constraint_.contype = 'f' AND constraint_.confrelid = 'entities'::regclass
                """
            ))).all())
    finally:
        await engine.dispose()
    moved = {(move.table, move.column) for move in MOVES}
    left = columns - moved - set(NOT_MOVED)
    assert not left, f"add these to MOVES or NOT_MOVED: {sorted(left)}"
