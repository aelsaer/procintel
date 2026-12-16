"""Import an official TED XML file with lot-level associations.

python -m services.ingestion.connectors.ted.bulk --xml notices.xml --raw-root ./raw
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.ext.asyncio import create_async_engine

from packages.source_clients.raw_store import configured_raw_store
from .cli import _make_on_notice_upserted, _to_asyncpg_url
from .db_writer import ingest_notice_record
from .normalize import PARSER_VERSION, parse_bulk_xml_package


async def import_file(path: Path, raw_root: str, database_url: str) -> int:
    payload = path.read_bytes()
    raw_store = configured_raw_store(raw_root)
    archive = await raw_store.put(source='TED', resource='bulk_xml', partition_key='official', payload=payload)
    notices = parse_bulk_xml_package(payload)
    engine = create_async_engine(_to_asyncpg_url(database_url))
    count = 0
    try:
        for raw in notices:
            identifier = raw.get('publicationNumber') or raw.get('noticeId')
            if not identifier:
                raise ValueError('A bulk notice is missing its identifier')
            envelope = {**raw, '_bulk_xml_payload_uri': archive.payload_uri, '_parser_version': PARSER_VERSION}
            stored = await raw_store.put(source='TED', resource='notice', partition_key='bulk',
                                          payload=json.dumps(envelope, ensure_ascii=False, sort_keys=True).encode())
            async with engine.begin() as conn:
                result = await ingest_notice_record(conn, ted_notice_id=identifier, raw_body=raw,
                    raw_format='XML', payload_uri=stored.payload_uri, content_sha256=stored.content_sha256,
                    http_status=200, fetched_at=datetime.now(timezone.utc))
                if result.source_record_id:
                    await _make_on_notice_upserted(None)(conn, result)
                    count += 1
    finally:
        await engine.dispose()
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--xml', required=True, type=Path)
    parser.add_argument('--raw-root', default=os.getenv('RAW_STORE_ROOT', './raw'))
    args = parser.parse_args()
    if not os.getenv('DATABASE_URL'):
        parser.error('DATABASE_URL is required')
    print('Imported notices:', asyncio.run(import_file(args.xml, args.raw_root, os.environ['DATABASE_URL'])))


if __name__ == '__main__':
    main()
