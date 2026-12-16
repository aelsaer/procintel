"""Workspace-admin CRM connection management; credentials never leave the API."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, SecretStr, model_validator
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.auth.jwt_verifier import AuthenticatedUser
from packages.domain.tables import crm_connections, crm_handoffs
from services.bids.crm import encrypt_credentials, salesforce_origin
from ..auth import require_role
from ..db import get_tenant_scoped_conn
from ..workspace import tenant_uuid

router = APIRouter(prefix='/v1/crm', tags=['crm'])


class ConnectionRequest(BaseModel):
    access_token: SecretStr
    refresh_token: SecretStr | None = None
    client_id: str | None = None
    client_secret: SecretStr | None = None
    instance_url: str | None = None
    external_id_field: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_]{0,100}$')
    pipeline: str | None = Field(default=None, max_length=100)
    stage_mapping: dict[str, str]

    @model_validator(mode='after')
    def validate_mapping(self):
        allowed = {'QUALIFYING', 'PREPARING', 'REVIEW', 'SUBMITTED', 'WON', 'LOST', 'ARCHIVED'}
        if not self.stage_mapping or not set(self.stage_mapping) <= allowed:
            raise ValueError('Map supported workspace statuses to CRM stages')
        if any(not value or len(value) > 100 for value in self.stage_mapping.values()):
            raise ValueError('CRM stage IDs must contain 1–100 characters')
        if len(set(self.stage_mapping.values())) != len(self.stage_mapping):
            raise ValueError('CRM stages must be unique for bidirectional mapping')
        if self.refresh_token and not (self.client_id and self.client_secret):
            raise ValueError('Refreshing OAuth tokens requires client ID and client secret')
        return self


@router.get('/connections')
async def list_connections(conn: AsyncConnection = Depends(get_tenant_scoped_conn),
                           user: AuthenticatedUser = Depends(require_role('OWNER', 'ADMIN'))) -> list[dict]:
    return [dict(row) for row in (await conn.execute(sa.select(
        crm_connections.c.id, crm_connections.c.provider, crm_connections.c.settings,
        crm_connections.c.is_active, crm_connections.c.updated_at,
    ).where(crm_connections.c.tenant_id == tenant_uuid(user)))).mappings().all()]


@router.put('/connections/{provider}')
async def save_connection(provider: Literal['HUBSPOT', 'SALESFORCE'], body: ConnectionRequest,
                          conn: AsyncConnection = Depends(get_tenant_scoped_conn),
                          user: AuthenticatedUser = Depends(require_role('OWNER', 'ADMIN'))) -> dict:
    try:
        if provider == 'SALESFORCE':
            body.instance_url = salesforce_origin(body.instance_url or '')
        credentials = {key: value.get_secret_value() if isinstance(value, SecretStr) else value
                       for key, value in body.model_dump().items()
                       if key in {'access_token', 'refresh_token', 'client_id', 'client_secret'} and value is not None}
        encrypted = encrypt_credentials(credentials)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    settings = body.model_dump(exclude={'access_token', 'refresh_token', 'client_id', 'client_secret'})
    values = {'credentials_encrypted': encrypted, 'settings': settings, 'is_active': True,
              'updated_at': datetime.now(timezone.utc)}
    row = (await conn.execute(pg_insert(crm_connections).values(
        id=uuid.uuid4(), tenant_id=tenant_uuid(user), provider=provider, **values,
    ).on_conflict_do_update(index_elements=['tenant_id', 'provider'], set_=values)
      .returning(crm_connections.c.id))).scalar_one()
    return {'id': str(row), 'provider': provider, 'is_active': True}


@router.delete('/connections/{provider}', status_code=204)
async def disconnect(provider: Literal['HUBSPOT', 'SALESFORCE'],
                     conn: AsyncConnection = Depends(get_tenant_scoped_conn),
                     user: AuthenticatedUser = Depends(require_role('OWNER', 'ADMIN'))) -> None:
    await conn.execute(crm_connections.update().where(crm_connections.c.tenant_id == tenant_uuid(user),
        crm_connections.c.provider == provider).values(is_active=False, credentials_encrypted=''))


class Resolution(BaseModel):
    direction: Literal['PUSH', 'PULL']


@router.post('/sync/{handoff_id}/resolve')
async def resolve_sync(handoff_id: uuid.UUID, body: Resolution,
                       conn: AsyncConnection = Depends(get_tenant_scoped_conn),
                       user: AuthenticatedUser = Depends(require_role('OWNER', 'ADMIN', 'ANALYST', 'SALES', 'BID_MANAGER'))) -> dict:
    row = (await conn.execute(sa.select(crm_handoffs).where(crm_handoffs.c.id == handoff_id,
        crm_handoffs.c.tenant_id == tenant_uuid(user), crm_handoffs.c.connection_id.is_not(None))
        .with_for_update())).first()
    if row is None:
        raise HTTPException(404, 'Native CRM synchronization not found')
    await conn.execute(crm_handoffs.update().where(crm_handoffs.c.id == handoff_id).values(
        status='PENDING', attempt_count=0, next_retry_at=datetime.now(timezone.utc),
        sync_state={**(row.sync_state or {}), 'resolution': body.direction}, error_message=None,
    ))
    return {'status': 'PENDING'}
