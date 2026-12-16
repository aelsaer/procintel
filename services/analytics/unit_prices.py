"""Conservative unit-price comparisons with inspectable source evidence."""
from __future__ import annotations

import uuid
from datetime import date, timedelta
from statistics import median

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import procurement_acts, procurement_line_items


async def benchmark_line(conn: AsyncConnection, line_id: uuid.UUID, *, lookback_days: int = 730) -> dict | None:
    target = (await conn.execute(sa.select(procurement_line_items, procurement_acts.c.process_id)
                                .join(procurement_acts, procurement_acts.c.id == procurement_line_items.c.act_id)
                                .where(procurement_line_items.c.id == line_id))).mappings().first()
    if target is None:
        return None
    result = {'line_id': str(line_id), 'unit': target['unit'], 'currency': target['currency'],
              'tax_basis': target['tax_basis'], 'sample_size': 0, 'median': None,
              'minimum': None, 'maximum': None, 'difference_percent': None, 'samples': [],
              'methodology': 'Exact normalized description, CPV, unit, currency and tax basis; '
                             'one latest contract observation per other process; nominal prices, no inflation adjustment.'}
    if any(target[key] is None for key in ('unit', 'unit_price', 'currency', 'cpv_code', 'process_id')):
        return {**result, 'status': 'NOT_COMPARABLE'}
    candidates = (await conn.execute(sa.text('''
        SELECT DISTINCT ON (a.process_id) li.id, li.unit_price, li.quantity,
               a.process_id, a.publication_date, li.source_record_id, li.evidence
        FROM procurement_line_items li JOIN procurement_acts a ON a.id = li.act_id
        WHERE li.specification_key = :spec AND li.cpv_code = :cpv AND li.unit = :unit
          AND li.currency = :currency AND li.tax_basis = :tax AND li.unit_price IS NOT NULL
          AND a.act_type = 'CONTRACT' AND a.agreement_type IN ('STANDARD', 'CALL_OFF')
          AND a.process_id IS NOT NULL AND a.process_id <> :process_id
          AND a.publication_date BETWEEN :start AND :end
          AND procintel_act_is_analytics_eligible(a.id)
        ORDER BY a.process_id, a.publication_date DESC, a.updated_at DESC, li.id
    '''), {'spec': target['specification_key'], 'cpv': target['cpv_code'], 'unit': target['unit'],
           'currency': target['currency'], 'tax': target['tax_basis'], 'process_id': target['process_id'],
           'start': date.today() - timedelta(days=lookback_days), 'end': date.today()})).mappings().all()
    values = [float(row['unit_price']) for row in candidates]
    result.update(sample_size=len(values), samples=[dict(row) for row in candidates[:50]])
    if len(values) < 3:
        return {**result, 'status': 'INSUFFICIENT_DATA'}
    middle = median(values)
    return {**result, 'status': 'COMPARABLE', 'median': middle, 'minimum': min(values), 'maximum': max(values),
            'difference_percent': (float(target['unit_price']) / middle - 1) * 100 if middle else None}
