"""Read award decisions for bidder lists and store who made an offer.

    python -m services.competitors.bidder_scan --limit 5000

Only documents whose tender has an official winner with an ΑΦΜ are read: the
winner is what proves that a list belongs to the tender. Documents of acts
not linked to a tender yet wait for the next run. Safe to run again; a new
EXTRACTOR_VERSION replaces what the previous one stored for a document.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections import Counter

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from services.documents.bidders import EXTRACTOR_VERSION, extract_bidders

from .bidder_lists import BIDDER, Company, CompanyIndex, list_key, tender_bidders
from .participation import record_participation

AWARD_DOCUMENT_TYPES = ("KHMDHS_AUCTION_PDF", "DIAVGEIA_DECISION_PDF")
OCR_FACTOR = 0.9  # text read from a scan: names are right less often


async def load_company_index(conn: AsyncConnection) -> CompanyIndex:
    rows = await conn.execute(sa.text(
        """
        SELECT e.id, i.value_normalized AS afm, e.canonical_name, COALESCE(used.acts, 0) AS acts,
               EXISTS (SELECT 1 FROM entity_company_snapshots s WHERE s.entity_id = e.id AND s.is_current) AS registered,
               (SELECT array_agg(DISTINCT n) FROM entity_company_snapshots s, unnest(ARRAY[s.official_name, s.trade_name]) n
                 WHERE s.entity_id = e.id AND s.is_current AND n IS NOT NULL) AS registry_names,
               (SELECT array_agg(DISTINCT en.name) FROM entity_names en WHERE en.entity_id = e.id) AS seen_names
        FROM entities e
        JOIN entity_identifiers i ON i.entity_id = e.id AND i.scheme = 'AFM' AND i.is_current AND i.identifier_valid
        LEFT JOIN (SELECT entity_id, count(*) AS acts FROM act_parties GROUP BY entity_id) used ON used.entity_id = e.id
        WHERE e.entity_type = 'COMPANY' AND length(i.value_normalized) = 9
        """
    ))
    return CompanyIndex(
        (Company(row.id, row.afm, row.canonical_name or "", row.acts, row.registered), row.registry_names or (), row.seen_names or ())
        for row in rows
    )


_DUE = sa.text(
    """
    SELECT d.id, d.act_id, d.source_record_id, d.text_extraction_status, a.process_id, buyer.canonical_name AS buyer_name
    FROM documents d
    JOIN procurement_acts a ON a.id = d.act_id AND a.process_id IS NOT NULL
    JOIN procurement_processes p ON p.id = a.process_id
    LEFT JOIN entities buyer ON buyer.id = p.buyer_entity_id
    LEFT JOIN document_bidder_scans scan ON scan.document_id = d.id
    WHERE d.document_type = ANY(:types)
      AND (scan.document_id IS NULL OR scan.extractor_version <> :version OR scan.process_id <> a.process_id)
      AND EXISTS (SELECT 1 FROM document_pages page WHERE page.document_id = d.id)
      AND EXISTS (
          SELECT 1 FROM procurement_acts award
          JOIN act_parties party ON party.act_id = award.id AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
          JOIN entity_identifiers i ON i.entity_id = party.entity_id AND i.scheme = 'AFM'
          WHERE award.process_id = a.process_id AND award.act_type IN ('AWARD', 'CONTRACT')
      )
    ORDER BY d.created_at DESC, d.id
    LIMIT :limit
    """
)
_WINNERS = sa.text(
    """
    SELECT DISTINCT e.id, i.value_normalized AS afm, e.canonical_name
    FROM procurement_acts award
    JOIN act_parties party ON party.act_id = award.id AND party.party_role IN ('SUPPLIER', 'CONTRACTOR')
    JOIN entities e ON e.id = party.entity_id
    JOIN entity_identifiers i ON i.entity_id = e.id AND i.scheme = 'AFM'
    WHERE award.process_id = :process_id AND award.act_type IN ('AWARD', 'CONTRACT')
    """
)


async def scan_documents(conn: AsyncConnection, *, limit: int = 5000, index: CompanyIndex | None = None) -> Counter[str]:
    """Read up to `limit` due documents, committing after each one."""
    totals: Counter[str] = Counter()
    due = (await conn.execute(_DUE, {
        "types": list(AWARD_DOCUMENT_TYPES), "version": EXTRACTOR_VERSION, "limit": limit})).all()
    if not due:
        return totals
    index = index or await load_company_index(conn)
    for row in due:
        pages = (await conn.execute(sa.text(
            "SELECT page_number, text FROM document_pages WHERE document_id = :id ORDER BY page_number"
        ), {"id": row.id})).all()
        winners = {
            w.afm: Company(w.id, w.afm, w.canonical_name or "")
            for w in await conn.execute(_WINNERS, {"process_id": row.process_id})
        }
        mentions = extract_bidders([(page.page_number, page.text or "") for page in pages])
        bidders = tender_bidders(mentions, winners=winners, index=index, buyer_name=row.buyer_name)
        key = list_key(mentions) if bidders else None
        scale = OCR_FACTOR if str(row.text_extraction_status or "").startswith("OCR") else 1.0
        await conn.execute(sa.text(
            """
            DELETE FROM process_participations
            WHERE document_id = :id AND evidence_type = 'DOCUMENT_EXTRACTED' AND evidence->>'extractor' LIKE 'bidders-%'
            """
        ), {"id": row.id})
        for bidder in bidders:
            await record_participation(
                conn, process_id=row.process_id, act_id=row.act_id, role=bidder.role,
                evidence_type="DOCUMENT_EXTRACTED", confidence=round(bidder.confidence * scale, 4),
                entity_id=bidder.company.entity_id if bidder.company else None,
                participant_name=bidder.name[:300], participant_afm=bidder.mention.afm,
                source_record_id=row.source_record_id, document_id=row.id, source_page=bidder.mention.page,
                evidence={
                    "extractor": EXTRACTOR_VERSION, "basis": bidder.mention.basis, "quote": bidder.mention.quote,
                    "matched_by": bidder.matched_by, "rejected": bidder.rejected, "list_key": key,
                    "awarded_in_text": bidder.awarded_in_text,
                },
            )
            totals["losing bidders" if bidder.role == BIDDER else "winners confirmed"] += 1
            if bidder.role == BIDDER and bidder.company:
                totals["losing bidders linked"] += 1
        await conn.execute(sa.text(
            """
            INSERT INTO document_bidder_scans (document_id, process_id, extractor_version, bidders_found)
            VALUES (:id, :process_id, :version, :found)
            ON CONFLICT (document_id) DO UPDATE SET process_id = EXCLUDED.process_id,
                extractor_version = EXCLUDED.extractor_version, bidders_found = EXCLUDED.bidders_found, scanned_at = now()
            """
        ), {"id": row.id, "process_id": row.process_id, "version": EXTRACTOR_VERSION, "found": len(bidders)})
        await conn.commit()
        totals["documents read"] += 1
        totals["documents with a bidder list"] += bool(bidders)
    return totals


async def _main(database_url: str, limit: int) -> None:
    engine = create_async_engine(database_url.replace("postgresql://", "postgresql+asyncpg://", 1))
    try:
        async with engine.connect() as conn:
            totals = await scan_documents(conn, limit=limit)
        print("bidder lists: " + (", ".join(f"{key}={value}" for key, value in sorted(totals.items())) or "nothing new"))
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--limit", type=int, default=5000)
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url or $DATABASE_URL is required")
    asyncio.run(_main(args.database_url, args.limit))


if __name__ == "__main__":
    main()
