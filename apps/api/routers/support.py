"""Ticket conversations and lifecycle. Platform support is explicitly allowlisted."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.auth.jwt_verifier import AuthenticatedUser
from packages.domain.tables import support_tickets, support_messages, audit_log
from packages.tenancy import all_tenant_ids
from ..auth import get_current_user
from ..db import get_conn
from ..workspace import tenant_uuid

router = APIRouter(prefix='/v1/support', tags=['support'])


def support_subjects() -> set[str]:
    return {s.strip() for s in os.getenv('PROCINTEL_SUPPORT_SUBJECTS', '').split(',') if s.strip()}


def is_support(user: AuthenticatedUser) -> bool:
    return user.auth_method != 'API_KEY' and user.subject in support_subjects()


async def ticket_connection(tenant_id: uuid.UUID | None = Query(None),
                            user: AuthenticatedUser = Depends(get_current_user),
                            conn: AsyncConnection = Depends(get_conn)):
    target = tenant_uuid(user)
    if tenant_id and tenant_id != target:
        if not is_support(user):
            raise HTTPException(403, 'Platform support access required')
        target = tenant_id
    async with conn.begin():
        await conn.execute(sa.text("SELECT set_config('app.tenant_id', :id, true)"), {'id': str(target)})
        yield conn, target


async def load_ticket(conn, tenant, ticket_id):
    row = (await conn.execute(sa.select(support_tickets).where(
        support_tickets.c.id == ticket_id, support_tickets.c.tenant_id == tenant).with_for_update())).mappings().first()
    if not row:
        raise HTTPException(404, 'Support ticket not found')
    return row


@router.get('/capabilities')
async def capabilities(user: AuthenticatedUser = Depends(get_current_user)) -> dict:
    return {'is_support': is_support(user), 'agents': sorted(support_subjects()) if is_support(user) else []}


@router.get('/queue')
async def support_queue(user: AuthenticatedUser = Depends(get_current_user),
                        conn: AsyncConnection = Depends(get_conn)) -> list[dict]:
    if not is_support(user):
        raise HTTPException(403, 'Platform support access required')
    rows = []
    async with conn.begin():
        for tenant in await all_tenant_ids(conn):
            await conn.execute(sa.text("SELECT set_config('app.tenant_id', :id, true)"), {'id': str(tenant)})
            rows.extend(dict(row) for row in (await conn.execute(sa.select(support_tickets).where(
                support_tickets.c.tenant_id == tenant, support_tickets.c.status.not_in(['CLOSED', 'RESOLVED']),
            ).order_by(support_tickets.c.response_due_at.asc().nulls_last()).limit(100))).mappings().all())
    return sorted(rows, key=lambda r: r['response_due_at'] or datetime.max.replace(tzinfo=timezone.utc))[:100]


@router.get('/tickets/{ticket_id}')
async def ticket_detail(ticket_id: uuid.UUID, context=Depends(ticket_connection),
                        user: AuthenticatedUser = Depends(get_current_user)) -> dict:
    conn, tenant = context
    ticket = await load_ticket(conn, tenant, ticket_id)
    query = sa.select(support_messages).where(support_messages.c.ticket_id == ticket_id,
                                             support_messages.c.tenant_id == tenant)
    if not is_support(user):
        query = query.where(support_messages.c.is_internal.is_(False))
    messages = (await conn.execute(query.order_by(support_messages.c.created_at, support_messages.c.id))).mappings().all()
    return {'ticket': dict(ticket), 'messages': [dict(row) for row in messages]}


class MessageRequest(BaseModel):
    body: str = Field(min_length=1, max_length=20000)
    is_internal: bool = False


@router.post('/tickets/{ticket_id}/messages', status_code=201)
async def reply(ticket_id: uuid.UUID, body: MessageRequest, context=Depends(ticket_connection),
                 user: AuthenticatedUser = Depends(get_current_user)) -> dict:
    conn, tenant = context
    ticket = await load_ticket(conn, tenant, ticket_id)
    staff = is_support(user)
    if body.is_internal and not staff:
        raise HTTPException(403, 'Only support agents can add internal notes')
    if not body.body.strip():
        raise HTTPException(422, 'Message cannot be blank')
    if ticket['status'] == 'CLOSED':
        raise HTTPException(409, 'Reopen the ticket before replying')
    now = datetime.now(timezone.utc)
    row = (await conn.execute(support_messages.insert().values(
        id=uuid.uuid4(), tenant_id=tenant, ticket_id=ticket_id, author_subject=user.subject,
        author_role='SUPPORT' if staff else 'CUSTOMER', body=body.body.strip(), is_internal=body.is_internal,
    ).returning(support_messages))).mappings().one()
    values = {'updated_at': now, 'version': ticket['version'] + 1}
    if not body.is_internal:
        values.update(status='WAITING_CUSTOMER' if staff else 'IN_PROGRESS', resolved_at=None,
                      response_due_at=None if staff else now + timedelta(hours=4 if ticket['priority'] == 'URGENT' else 24))
        if staff and not ticket['first_response_at']:
            values['first_response_at'] = now
    await conn.execute(support_tickets.update().where(support_tickets.c.id == ticket_id).values(**values))
    return dict(row)


class TicketUpdate(BaseModel):
    version: int = Field(ge=1)
    status: Literal['OPEN', 'IN_PROGRESS', 'WAITING_CUSTOMER', 'RESOLVED', 'CLOSED'] | None = None
    assigned_agent_subject: str | None = None
    priority: Literal['LOW', 'NORMAL', 'HIGH', 'URGENT'] | None = None
    escalation_reason: str | None = Field(default=None, min_length=5, max_length=2000)


@router.patch('/tickets/{ticket_id}')
async def update_ticket(ticket_id: uuid.UUID, body: TicketUpdate, context=Depends(ticket_connection),
                         user: AuthenticatedUser = Depends(get_current_user)) -> dict:
    conn, tenant = context
    ticket = await load_ticket(conn, tenant, ticket_id)
    if body.version != ticket['version']:
        raise HTTPException(409, 'Ticket changed; reload before updating')
    staff = is_support(user)
    if not staff and (body.status not in {None, 'OPEN', 'RESOLVED', 'CLOSED'}
                      or 'assigned_agent_subject' in body.model_fields_set or body.priority):
        raise HTTPException(403, 'Only support agents can assign tickets or manage support status and priority')
    if body.assigned_agent_subject and body.assigned_agent_subject not in support_subjects():
        raise HTTPException(422, 'Assignee must be a configured support agent')
    now = datetime.now(timezone.utc)
    values = body.model_dump(exclude_unset=True, exclude={'version'})
    values = {k: v for k, v in values.items() if v is not None or k == 'assigned_agent_subject'}
    if body.status:
        values['resolved_at'] = now if body.status in {'RESOLVED', 'CLOSED'} else None
        values['response_due_at'] = (now + timedelta(hours=24) if body.status in {'OPEN', 'IN_PROGRESS'} else None)
    if body.escalation_reason:
        values.update(escalated_at=now, priority='URGENT', response_due_at=now + timedelta(hours=4))
        if ticket['status'] in {'CLOSED', 'RESOLVED'}:
            values.update(status='OPEN', resolved_at=None)
    values.update(updated_at=now, version=ticket['version'] + 1)
    result = (await conn.execute(support_tickets.update().where(support_tickets.c.id == ticket_id)
                                .values(**values).returning(support_tickets))).mappings().one()
    await conn.execute(audit_log.insert().values(id=uuid.uuid4(), tenant_id=tenant,
        action='support.ticket_updated', object_type='support_ticket', object_id=ticket_id,
        details={'subject': user.subject, 'changes': body.model_dump(exclude_unset=True)}))
    return dict(result)
