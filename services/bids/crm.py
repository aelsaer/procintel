"""Tenant-specific native CRM adapters and retryable, conflict-aware stage sync."""
from __future__ import annotations

import json
import hashlib
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

import httpx
import sqlalchemy as sa
from cryptography.fernet import Fernet
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import crm_connections, crm_handoffs, bid_workspaces, procurement_processes, audit_log
from packages.tenancy import all_tenant_ids, tenant_session


def cipher() -> Fernet:
    key = os.environ.get('PROCINTEL_CRM_ENCRYPTION_KEY')
    if not key:
        raise ValueError('PROCINTEL_CRM_ENCRYPTION_KEY is required')
    return Fernet(key.encode())


def encrypt_credentials(credentials: dict) -> str:
    return cipher().encrypt(json.dumps(credentials).encode()).decode()


def salesforce_origin(value: str) -> str:
    url = urlsplit(value)
    if (url.scheme != 'https' or not url.hostname or not url.hostname.endswith('.my.salesforce.com')
            or url.username or url.password or url.port or url.path not in {'', '/'} or url.query or url.fragment):
        raise ValueError('Use your https://<domain>.my.salesforce.com instance URL')
    return f'https://{url.hostname}'


def sync_direction(local: str, remote: str | None, state: dict) -> str:
    if state.get('resolution') in {'PUSH', 'PULL'}:
        return state['resolution']
    if remote is None:
        return 'PUSH'
    if not state.get('local_status'):
        return 'CONFLICT'  # Existing remote record without a trusted baseline.
    local_changed = local != state['local_status']
    remote_changed = remote != state.get('remote_stage')
    if local_changed and remote_changed:
        return 'CONFLICT'
    return 'PULL' if remote_changed else 'PUSH' if local_changed else 'NONE'


class NativeCrm:
    def __init__(self, client: httpx.AsyncClient, provider: str, credentials: dict, settings: dict):
        self.client, self.provider, self.credentials, self.settings = client, provider, credentials, settings
        self.origin = 'https://api.hubapi.com' if provider == 'HUBSPOT' else salesforce_origin(settings['instance_url'])
        self.credentials_changed = False

    async def request(self, method: str, path: str, *, missing_ok: bool = False, **kwargs) -> dict | None:
        response = await self.client.request(method, self.origin + path,
            headers={'Authorization': f"Bearer {self.credentials['access_token']}"}, follow_redirects=False, **kwargs)
        if response.status_code == 401 and self.credentials.get('refresh_token'):
            refresh_url = ('https://api.hubapi.com/oauth/v1/token' if self.provider == 'HUBSPOT'
                           else self.origin + '/services/oauth2/token')
            tokens = await self.client.post(refresh_url, data={
                'grant_type': 'refresh_token', 'refresh_token': self.credentials['refresh_token'],
                'client_id': self.credentials['client_id'], 'client_secret': self.credentials['client_secret'],
            }, follow_redirects=False)
            tokens.raise_for_status()
            self.credentials.update({k: v for k, v in tokens.json().items() if k in {'access_token', 'refresh_token'}})
            self.credentials_changed = True
            response = await self.client.request(method, self.origin + path,
                headers={'Authorization': f"Bearer {self.credentials['access_token']}"}, follow_redirects=False, **kwargs)
        if missing_ok and response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json() if response.content else {}

    def external_path(self, key: str) -> str:
        field = self.settings['external_id_field']
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,100}', field):
            raise ValueError('Invalid CRM external ID field')
        return f'/services/data/v61.0/sobjects/Opportunity/{field}/{quote(key, safe="")}'

    async def read(self, key: str) -> dict | None:
        if self.provider == 'HUBSPOT':
            obj = await self.request('GET', f'/crm/v3/objects/deals/{quote(key, safe="")}', missing_ok=True,
                                     params={'idProperty': self.settings['external_id_field'], 'properties': 'dealstage'})
            return {'id': str(obj['id']), 'stage': obj['properties'].get('dealstage')} if obj else None
        obj = await self.request('GET', self.external_path(key), missing_ok=True)
        return {'id': obj['Id'], 'stage': obj['StageName']} if obj else None

    async def write(self, key: str, *, title: str, stage: str, close_date: str | None, amount: str | None) -> dict:
        if self.provider == 'HUBSPOT':
            properties = {'dealname': title, 'dealstage': stage, self.settings['external_id_field']: key}
            if self.settings.get('pipeline'):
                properties['pipeline'] = self.settings['pipeline']
            if close_date:
                properties['closedate'] = close_date
            if amount is not None:
                properties['amount'] = amount
            result = await self.request('POST', '/crm/v3/objects/deals/batch/upsert', json={
                'inputs': [{'id': key, 'idProperty': self.settings['external_id_field'], 'properties': properties}],
            })
            if result.get('errors') or not result.get('results'):
                raise ValueError('HubSpot did not confirm the upsert')
            return {'id': str(result['results'][0]['id']), 'stage': stage}
        if not close_date:
            raise ValueError('Salesforce requires a submission due date or an explicit close_date')
        fields = {'Name': title, 'StageName': stage, 'CloseDate': close_date[:10]}
        if amount is not None:
            fields['Amount'] = amount
        await self.request('PATCH', self.external_path(key), json=fields)
        result = await self.read(key)
        if not result:
            raise ValueError('Salesforce did not confirm the upsert')
        return result


async def enqueue_native(conn: AsyncConnection, *, tenant_id: uuid.UUID, workspace_id: uuid.UUID,
                         user_id: uuid.UUID, provider: str, payload: dict) -> dict | None:
    connection = (await conn.execute(sa.select(crm_connections).where(
        crm_connections.c.tenant_id == tenant_id, crm_connections.c.provider == provider,
        crm_connections.c.is_active.is_(True)))).first()
    if not connection:
        return None
    now = datetime.now(timezone.utc)
    row = (await conn.execute(pg_insert(crm_handoffs).values(
        id=uuid.uuid4(), tenant_id=tenant_id, bid_workspace_id=workspace_id, connection_id=connection.id,
        provider=provider, payload=payload, created_by=user_id, status='PENDING', next_retry_at=now,
    ).on_conflict_do_update(index_elements=['connection_id', 'bid_workspace_id'],
        index_where=crm_handoffs.c.connection_id.is_not(None),
        set_={'payload': payload, 'status': 'PENDING', 'next_retry_at': now, 'attempt_count': 0,
              'error_message': None}).returning(crm_handoffs))).mappings().one()
    return dict(row)


CLAIM_LEASE = timedelta(minutes=10)
POLL_INTERVAL = timedelta(minutes=15)
MAX_SYNC_ATTEMPTS = 8
_USER_FACING_ERRORS = {
    'Salesforce requires a submission due date or an explicit close_date',
    'Remote stage has no ProcIntel mapping', 'Workspace stage has no CRM mapping',
    'Bid workspace no longer exists',
}


def _failure_message(exc: Exception) -> str:
    # Provider bodies and token-bearing request details must not leak to the UI.
    if isinstance(exc, httpx.HTTPStatusError):
        return f'CRM provider returned HTTP {exc.response.status_code}'
    if isinstance(exc, ValueError) and str(exc) in _USER_FACING_ERRORS:
        return str(exc)
    return type(exc).__name__ + ': synchronization failed; check connection and stage mapping'


async def _claim_due_jobs(conn: AsyncConnection, tenant: uuid.UUID, limit: int) -> list[dict]:
    """Lease due jobs by pushing next_retry_at forward, then commit at once.

    No row lock is held while the CRM is called. A crashed worker's lease
    simply expires and the job becomes due again."""
    now = datetime.now(timezone.utc)
    due = (sa.select(crm_handoffs.c.id).join(
        crm_connections, crm_connections.c.id == crm_handoffs.c.connection_id).where(
            crm_handoffs.c.tenant_id == tenant, crm_connections.c.is_active.is_(True),
            crm_handoffs.c.status.in_(['PENDING', 'SYNCED']),
            sa.or_(crm_handoffs.c.next_retry_at.is_(None), crm_handoffs.c.next_retry_at <= now),
        ).order_by(crm_handoffs.c.next_retry_at.asc().nulls_first()).limit(limit)
        .with_for_update(of=crm_handoffs, skip_locked=True))
    jobs = (await conn.execute(crm_handoffs.update().where(crm_handoffs.c.id.in_(due))
        .values(next_retry_at=now + CLAIM_LEASE).returning(crm_handoffs))).mappings().all()
    await conn.commit()
    return [dict(job) for job in jobs]


async def _load_snapshot(conn: AsyncConnection, job: dict) -> tuple[dict | None, dict | None]:
    connection = (await conn.execute(sa.select(crm_connections).where(
        crm_connections.c.id == job['connection_id']))).mappings().first()
    workspace = (await conn.execute(sa.select(bid_workspaces, procurement_processes.c.title,
        procurement_processes.c.estimated_value).join(procurement_processes,
        procurement_processes.c.id == bid_workspaces.c.process_id).where(
            bid_workspaces.c.id == job['bid_workspace_id']))).mappings().first()
    await conn.commit()
    return (dict(connection) if connection else None), (dict(workspace) if workspace else None)


async def _sync_remote(client: httpx.AsyncClient, tenant: uuid.UUID, job: dict, connection: dict,
                       workspace: dict) -> tuple[dict, NativeCrm]:
    """All provider calls for one job. Touches no database rows."""
    credentials = json.loads(cipher().decrypt(connection['credentials_encrypted'].encode()))
    adapter = NativeCrm(client, job['provider'], credentials, connection['settings'])
    key = f"{tenant}:{workspace['id']}"
    remote = await adapter.read(key)
    state = job['sync_state'] or {}
    direction = sync_direction(workspace['status'], remote['stage'] if remote else None, state)
    mapping = connection['settings']['stage_mapping']
    close_date = job['payload'].get('close_date') or (
        workspace['submission_due_at'].date().isoformat() if workspace['submission_due_at'] else None)
    outbound = {'title': workspace['title'], 'amount': str(workspace['estimated_value']),
                'close_date': close_date, 'mapping': mapping, 'pipeline': connection['settings'].get('pipeline')}
    fingerprint = hashlib.sha256(json.dumps(outbound, sort_keys=True).encode()).hexdigest()
    if direction == 'NONE' and state.get('outbound_fingerprint') != fingerprint:
        direction = 'PUSH'
    outcome: dict = {'direction': direction, 'state': state, 'remote': remote}
    if direction == 'CONFLICT':
        return outcome, adapter
    local_status = workspace['status']
    if direction == 'PULL':
        reverse = {value: name for name, value in mapping.items()}
        if not remote or remote['stage'] not in reverse:
            raise ValueError('Remote stage has no ProcIntel mapping')
        local_status = reverse[remote['stage']]
    elif direction == 'PUSH':
        if local_status not in mapping:
            raise ValueError('Workspace stage has no CRM mapping')
        remote = await adapter.write(key, title=workspace['title'] or 'ProcIntel opportunity',
            stage=mapping[local_status], close_date=close_date,
            amount=str(workspace['estimated_value']) if workspace['estimated_value'] is not None else None)
    outcome.update(remote=remote, local_status=local_status,
                   fingerprint=fingerprint if direction != 'PULL' else state.get('outbound_fingerprint'))
    return outcome, adapter


async def _persist_outcome(conn: AsyncConnection, tenant: uuid.UUID, job: dict, connection: dict,
                           workspace: dict, outcome: dict | None, adapter: NativeCrm | None,
                           error: Exception | None) -> str:
    """Write one job's result in its own short transaction."""
    now = datetime.now(timezone.utc)
    current_connection = (await conn.execute(sa.select(crm_connections.c.credentials_encrypted,
        crm_connections.c.is_active).where(crm_connections.c.id == connection['id'])
        .with_for_update())).first()
    if (adapter and adapter.credentials_changed and current_connection is not None
            and current_connection.is_active
            and current_connection.credentials_encrypted == connection['credentials_encrypted']):
        # Keep rotated tokens, unless an admin saved new credentials meanwhile.
        await conn.execute(crm_connections.update().where(crm_connections.c.id == connection['id'])
                           .values(credentials_encrypted=encrypt_credentials(adapter.credentials), updated_at=now))
    result = 'failed'
    if error is not None:
        attempts = job['attempt_count'] + 1
        values = {'status': 'FAILED' if attempts >= MAX_SYNC_ATTEMPTS else 'PENDING', 'attempt_count': attempts,
                  'next_retry_at': now + timedelta(seconds=min(21600, 60 * 2 ** min(attempts, 8))),
                  'error_message': _failure_message(error)}
    elif outcome['direction'] == 'CONFLICT':
        remote = outcome['remote']
        values = {'status': 'CONFLICT', 'error_message': 'Both systems changed; choose which stage to keep',
                  'sync_state': {**outcome['state'], 'conflict_local': workspace['status'],
                                 'conflict_remote': remote['stage'] if remote else None}}
        result = 'conflicts'
    else:
        values = None
        if outcome['direction'] == 'PULL':
            # Apply the CRM stage only if nobody changed the workspace while
            # the CRM was being read; otherwise retry soon and let the next
            # run detect the conflict.
            applied = (await conn.execute(bid_workspaces.update().where(
                bid_workspaces.c.id == workspace['id'], bid_workspaces.c.status == workspace['status'],
            ).values(status=outcome['local_status'], updated_at=now))).rowcount
            if applied:
                await conn.execute(audit_log.insert().values(
                    id=uuid.uuid4(), tenant_id=tenant, action='crm.stage_imported', object_type='bid_workspace',
                    object_id=workspace['id'], details={'provider': job['provider'], 'status': outcome['local_status']},
                ))
            else:
                values = {'next_retry_at': now, 'error_message': None}
        if values is None:
            remote = outcome['remote']
            values = {'status': 'SYNCED', 'external_reference': remote['id'], 'synced_at': now,
                      'attempt_count': 0, 'next_retry_at': now + POLL_INTERVAL, 'error_message': None,
                      'sync_state': {'local_status': outcome['local_status'], 'remote_stage': remote['stage'],
                                     'outbound_fingerprint': outcome['fingerprint']}}
            result = 'synced'
    await conn.execute(crm_handoffs.update().where(crm_handoffs.c.id == job['id']).values(**values))
    await conn.commit()
    return result


async def sync_due_crm(conn: AsyncConnection, client: httpx.AsyncClient, *, limit: int = 100) -> dict:
    counts = {'synced': 0, 'failed': 0, 'conflicts': 0}
    processed = 0
    for tenant in await all_tenant_ids(conn):
        if processed >= limit:
            break
        async with tenant_session(conn, tenant):
            jobs = await _claim_due_jobs(conn, tenant, limit - processed)
            for job in jobs:
                processed += 1
                connection, workspace = await _load_snapshot(conn, job)
                if connection is None:
                    continue  # Connection removed; nothing left to sync.
                outcome = adapter = error = None
                try:
                    if workspace is None:
                        raise ValueError('Bid workspace no longer exists')
                    outcome, adapter = await _sync_remote(client, tenant, job, connection, workspace)
                except Exception as exc:  # noqa: BLE001 - one job's failure must not stop the batch
                    error = exc
                try:
                    result = await _persist_outcome(conn, tenant, job, connection, workspace or {},
                                                    outcome, adapter, error)
                except Exception:
                    # One job's database error must not undo the others. Its
                    # lease expires and it is retried on a later run.
                    await conn.rollback()
                    result = 'failed'
                counts[result] += 1
    return counts
