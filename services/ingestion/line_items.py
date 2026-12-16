"""Source-linked lot and line-item normalization; never infer lots from array order."""
from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert, JSONB
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import procurement_acts, procurement_lots, procurement_line_items

UNITS = {
    'τεμαχια': ('EA', Decimal(1)), 'τεμαχιο': ('EA', Decimal(1)), 'τεμ': ('EA', Decimal(1)),
    'piece': ('EA', Decimal(1)), 'pieces': ('EA', Decimal(1)), 'ea': ('EA', Decimal(1)),
    'c62': ('EA', Decimal(1)), 'kg': ('KG', Decimal(1)), 'κιλα': ('KG', Decimal(1)),
    'κιλο': ('KG', Decimal(1)), 'kgm': ('KG', Decimal(1)), 'g': ('KG', Decimal('0.001')),
    'grm': ('KG', Decimal('0.001')), 't': ('KG', Decimal(1000)), 'tonne': ('KG', Decimal(1000)),
    'l': ('L', Decimal(1)), 'ltr': ('L', Decimal(1)), 'λιτρα': ('L', Decimal(1)),
    'ml': ('L', Decimal('0.001')), 'm': ('M', Decimal(1)), 'mtr': ('M', Decimal(1)),
    'm2': ('M2', Decimal(1)), 'mtk': ('M2', Decimal(1)), 'm3': ('M3', Decimal(1)),
    'mtq': ('M3', Decimal(1)), 'hour': ('HOUR', Decimal(1)), 'ωρες': ('HOUR', Decimal(1)),
    'hur': ('HOUR', Decimal(1)), 'day': ('DAY', Decimal(1)), 'day(s)': ('DAY', Decimal(1)),
}


def normalized_text(value: Any) -> str:
    return ' '.join(''.join(c for c in unicodedata.normalize('NFKD', str(value or '').casefold())
                           if not unicodedata.combining(c)).split())


def number(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip().replace('\u00a0', '').replace(' ', '')
    # Source numeric fields use JSON decimals, or Greek comma decimals.
    # Reject unit-bearing text and ambiguous thousands-only representations.
    if ',' in text and '.' in text:
        text = text.replace('.', '').replace(',', '.') if text.rfind(',') > text.rfind('.') else text.replace(',', '')
    elif ',' in text:
        if re.fullmatch(r'[+-]?\d{1,3},\d{3}', text):
            return None
        text = text.replace(',', '.')
    try:
        result = Decimal(text)
        return result if result.is_finite() and abs(result) < Decimal('1e15') else None
    except InvalidOperation:
        return None


def normalize_line(item: dict, *, source_line_id: str, currency: str | None) -> dict:
    description = str(item.get('short_description') or item.get('description') or '').strip()
    quantity = number(item.get('quantity'))
    total = number(item.get('cost_without_vat'))
    raw_unit = normalized_text(item.get('unit')).rstrip('.')
    unit, factor = UNITS.get(raw_unit, (None, Decimal(1)))
    if quantity is not None and quantity <= 0:
        quantity = None
    if total is not None and total < 0:
        total = None
    normalized_quantity = quantity * factor if quantity is not None else None
    cpvs = [str(c).split('-')[0] for c in item.get('cpv_codes', []) if re.fullmatch(r'\d{8}(?:-\d)?', str(c))]
    return dict(source_line_id=source_line_id, description=description,
                specification_key=hashlib.sha256(normalized_text(description).encode()).hexdigest(),
                cpv_code=cpvs[0] if len(set(cpvs)) == 1 else None,
                quantity=normalized_quantity, unit=unit, total_net=total,
                unit_price=total / normalized_quantity if unit and normalized_quantity and total is not None else None,
                currency=currency if currency and re.fullmatch('[A-Z]{3}', currency) else None,
                tax_basis='NET', evidence={'source_path': source_line_id, 'raw': item,
                                           'unit_factor': str(factor), 'method': 'SOURCE_QUANTITY_AND_NET_TOTAL'})


def explicit_lots(raw: dict) -> list[dict]:
    """Accept explicit nested lots only; flattened Search API arrays lose joins."""
    result = []
    for index, lot in enumerate(raw.get('lots') or raw.get('procurementLots') or []):
        if not isinstance(lot, dict):
            continue
        identifier = lot.get('id') or lot.get('lotId') or lot.get('lotIdentifier')
        if identifier is None:
            continue
        result.append(dict(
            source_lot_id=str(identifier), title=lot.get('title') or lot.get('name'),
            estimated_value=str(value) if (value := number(lot.get('estimatedValue'))) is not None else None,
            awarded_value=str(value) if (value := number(lot.get('awardedValue'))) is not None else None,
            currency=lot.get('currency'), status=lot.get('status'),
            cpv_codes=list(dict.fromkeys(str(v) for v in lot.get('cpvCodes', []))),
            suppliers=[s for s in lot.get('suppliers', []) if isinstance(s, dict)],
            evidence={'source_path': f'$.lots[{index}]', 'raw': lot},
        ))
    return result


async def persist_lots_and_lines(conn: AsyncConnection, *, act_id: uuid.UUID,
                                 source_record_id: uuid.UUID, lots: list[dict],
                                 lines: list[dict], currency: str | None = None) -> None:
    process_id = (await conn.execute(sa.select(procurement_acts.c.process_id).where(
        procurement_acts.c.id == act_id))).scalar_one()
    lot_ids = {}
    for lot in lots:
        identifier = lot['source_lot_id']
        lot_id = uuid.uuid5(act_id, f'lot:{identifier}')
        lot_ids[identifier] = lot_id
        values = {**lot, 'process_id': process_id, 'source_record_id': source_record_id}
        values['estimated_value'] = number(lot.get('estimated_value'))
        values['awarded_value'] = number(lot.get('awarded_value'))
        # Preserve unknown currency as unknown; never silently assume EUR.
        await conn.execute(pg_insert(procurement_lots).values(id=lot_id, act_id=act_id, **values)
                           .on_conflict_do_update(index_elements=['act_id', 'source_lot_id'], set_=values))
    await conn.execute(procurement_line_items.delete().where(procurement_line_items.c.act_id == act_id))
    for index, item in enumerate(lines):
        line = normalize_line(item, source_line_id=f'$.object_details[{index}]', currency=currency)
        if not line['description']:
            continue
        await conn.execute(procurement_line_items.insert().values(
            id=uuid.uuid5(act_id, f'line:{index}'), act_id=act_id, source_record_id=source_record_id,
            lot_id=lot_ids.get(str(item.get('lot_id'))), **line,
        ))
    # Removed lots vanish on correction. Lines are rebuilt first to keep FK references valid.
    await conn.execute(procurement_lots.delete().where(
        procurement_lots.c.act_id == act_id,
        procurement_lots.c.source_lot_id.not_in(list(lot_ids)),
    ))
    await conn.execute(procurement_acts.update().where(procurement_acts.c.id == act_id).values(
        source_details=procurement_acts.c.source_details.op('||')(sa.cast({'line_items_version': 'v1'}, JSONB)),
    ))
