"""Turn watched framework expiry windows into durable, tenant-scoped alerts."""

from __future__ import annotations

import hashlib
import uuid
from datetime import date

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import (
    alert_delivery_targets, alert_events, alert_rules, framework_watches,
    procurement_acts, users,
)
from packages.tenancy import all_tenant_ids, tenant_session


async def evaluate_framework_watches(conn: AsyncConnection, *, as_of: date | None = None) -> int:
    """One alert per watch, expiry date and lead time; catch up after downtime.

    Email delivery is opt-in and uses the existing retryable digest sender.
    Frameworks without a known end date cannot produce a dated reminder.
    """
    today = as_of or date.today()
    count = 0
    for tenant_id in await all_tenant_ids(conn):
        async with tenant_session(conn, tenant_id):
            rows = (await conn.execute(
                sa.select(framework_watches, procurement_acts.c.end_date,
                          procurement_acts.c.title, procurement_acts.c.process_id, users.c.email)
                .join(procurement_acts, procurement_acts.c.id == framework_watches.c.framework_act_id)
                .join(users, users.c.id == framework_watches.c.user_id)
                .where(framework_watches.c.tenant_id == tenant_id,
                       procurement_acts.c.is_current.is_(True),
                       procurement_acts.c.agreement_type == 'FRAMEWORK_AGREEMENT',
                       procurement_acts.c.end_date >= today,
                       procurement_acts.c.end_date - today <= framework_watches.c.notify_before_days)
                .with_for_update(of=framework_watches, skip_locked=True)
            )).all()
            for row in rows:
                rule_id = row.alert_rule_id or uuid.uuid4()
                if row.alert_rule_id is None:
                    await conn.execute(alert_rules.insert().values(
                        id=rule_id, tenant_id=tenant_id, user_id=row.user_id,
                        name=f"Framework expiry: {(row.title or str(row.framework_act_id))[:200]}",
                        event_types=['framework.expiring'],
                        filters={'framework_act_id': str(row.framework_act_id)},
                        schedule='DAILY_DIGEST',
                        delivery_channels=['IN_APP', 'EMAIL'] if row.email_notifications else ['IN_APP'],
                    ))
                    await conn.execute(framework_watches.update().where(
                        framework_watches.c.id == row.id
                    ).values(alert_rule_id=rule_id))
                    if row.email_notifications and row.email:
                        await conn.execute(alert_delivery_targets.insert().values(
                            id=uuid.uuid4(), alert_rule_id=rule_id,
                            channel_type='EMAIL', target=row.email,
                        ))
                fingerprint = hashlib.sha256(
                    f'{row.id}:{row.end_date}:{row.notify_before_days}'.encode()
                ).hexdigest()
                inserted = (await conn.execute(pg_insert(alert_events).values(
                    id=uuid.uuid4(), alert_rule_id=rule_id,
                    canonical_object_type='procurement_acts',
                    canonical_object_id=row.framework_act_id,
                    event_type='framework.expiring', material_change_hash=fingerprint,
                    payload={'title': row.title, 'end_date': row.end_date.isoformat(),
                             'notify_before_days': row.notify_before_days,
                             'object_id': str(row.framework_act_id),
                             'process_id': str(row.process_id) if row.process_id else None},
                ).on_conflict_do_nothing().returning(alert_events.c.id))).scalar_one_or_none()
                count += inserted is not None
            await conn.commit()
    return count
