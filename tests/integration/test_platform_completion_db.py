from __future__ import annotations

import os
import uuid
from datetime import timedelta, datetime, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from apps.api.main import app
from packages.domain.tables import procurement_acts, alert_events, alert_rules, tenant_subscriptions, source_records
from services.alerts.frameworks import evaluate_framework_watches
from services.product.billing import reconcile_event
from packages.domain.tables import (
    procurement_processes, procurement_lots, procurement_line_items, bid_workspaces,
    tenant_memberships, crm_handoffs, crm_connections, documents, document_act_links, document_chunks, document_pages,
)
from services.ingestion.line_items import persist_lots_and_lines, explicit_lots
from services.analytics.unit_prices import benchmark_line
from services.bids.crm import enqueue_native, sync_due_crm
from services.documents.db_writer import PageWrite, write_document_pages
from services.documents.retrieval import embed_pending_chunks, semantic_hits
from cryptography.fernet import Fernet

DATABASE_URL = os.environ.get('DATABASE_URL')
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason='DATABASE_URL is not set')


async def test_framework_sweep_and_billing_lifecycle(monkeypatch):
    tenant = uuid.uuid4()
    monkeypatch.setenv('PROCINTEL_DEV_AUTH', 'true')
    monkeypatch.setenv('PROCINTEL_DEV_TENANT_ID', str(tenant))
    monkeypatch.setenv('PROCINTEL_DEV_EMAIL', f'{tenant}@example.test')
    monkeypatch.setenv('STRIPE_SECRET_KEY', 'test-only')
    monkeypatch.setenv('STRIPE_PRICE_STARTER_MONTHLY', 'price_starter')
    engine = create_async_engine(DATABASE_URL.replace('postgresql://', 'postgresql+asyncpg://', 1))
    framework = uuid.uuid4()
    today = datetime.now(timezone.utc).date()
    try:
        async with engine.begin() as conn:
            source_id = uuid.uuid4()
            await conn.execute(source_records.insert().values(
                id=source_id, source_system='TEST', resource_type='FEATURE_TEST',
                source_native_id=str(framework), content_sha256=framework.hex * 2,
                payload_uri='test://features', fetched_at=datetime.now(timezone.utc),
                license_code='TEST', parse_status='PARSED',
            ))
            await conn.execute(procurement_acts.insert().values(
                id=framework, act_type='CONTRACT', title='Test expiry',
                agreement_type='FRAMEWORK_AGREEMENT', end_date=today + timedelta(days=45),
                source_record_id=source_id,
            ))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as api:
            assert (await api.get('/v1/workspace/me')).status_code == 200
            response = await api.post(f'/v1/frameworks/{framework}/watch', json={'notify_before_days': 60})
            assert response.status_code == 201, response.text
            async with engine.connect() as conn:
                await evaluate_framework_watches(conn, as_of=today)
                await evaluate_framework_watches(conn, as_of=today + timedelta(days=1))
                count = (await conn.execute(sa.select(sa.func.count()).select_from(alert_events).where(
                    alert_events.c.canonical_object_id == framework))).scalar_one()
                assert count == 1
                await conn.execute(procurement_acts.update().where(procurement_acts.c.id == framework).values(
                    end_date=today + timedelta(days=50)))
                await conn.commit()
                await evaluate_framework_watches(conn, as_of=today)
                assert (await conn.execute(sa.select(sa.func.count()).select_from(alert_events).where(
                    alert_events.c.canonical_object_id == framework))).scalar_one() == 2
            assert (await api.delete(f'/v1/frameworks/{framework}/watch')).status_code == 204
            async with engine.connect() as conn:
                active = (await conn.execute(sa.select(alert_rules.c.is_active).join(
                    alert_events, alert_events.c.alert_rule_id == alert_rules.c.id
                ).where(alert_events.c.canonical_object_id == framework).limit(1))).scalar_one()
                assert active is False
        subscription = {'id': f'sub_{tenant.hex}', 'customer': 'cus_test', 'created': 100,
                        'metadata': {'tenant_id': str(tenant)}, 'status': 'active',
                        'items': {'data': [{'price': {'id': 'price_starter'},
                                            'current_period_start': 100, 'current_period_end': 200}]}}
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=subscription)
        )) as stripe:
            for index, status in enumerate(['active', 'past_due', 'active', 'canceled']):
                subscription['status'] = status
                event = {'id': f'evt_{tenant.hex}_{index}', 'type': 'customer.subscription.updated',
                         'data': {'object': {'id': subscription['id']}}}
                async with engine.begin() as conn:
                    await reconcile_event(conn, stripe, event)
                    await reconcile_event(conn, stripe, event)  # Redelivery is harmless.
                    row = (await conn.execute(sa.select(tenant_subscriptions).where(
                        tenant_subscriptions.c.tenant_id == tenant))).one()
                    assert row.status == status.upper()
                    assert row.current_period_end.timestamp() == 200
            # Old event contents cannot resurrect a canceled provider subscription.
            event['id'] += '_late'
            event['data']['object']['status'] = 'active'
            async with engine.begin() as conn:
                await reconcile_event(conn, stripe, event)
                assert (await conn.execute(sa.select(tenant_subscriptions.c.status).where(
                    tenant_subscriptions.c.tenant_id == tenant))).scalar_one() == 'CANCELED'
        old = dict(subscription)
        replacement = {**subscription, 'id': f'sub_new{tenant.hex}', 'created': 300, 'status': 'active'}
        async with engine.begin() as conn:
            await conn.execute(tenant_subscriptions.update().where(tenant_subscriptions.c.tenant_id == tenant)
                               .values(provider_created_at=None))
        async with engine.begin() as conn, httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=old if request.url.path.endswith(old['id']) else replacement)
        )) as stripe:
            await reconcile_event(conn, stripe, {'id': f'evt_new{tenant.hex}', 'type': 'customer.subscription.created',
                                                'data': {'object': {'id': replacement['id']}}})
            assert (await conn.execute(sa.select(tenant_subscriptions.c.provider_subscription_id).where(
                tenant_subscriptions.c.tenant_id == tenant))).scalar_one() == replacement['id']
    finally:
        await engine.dispose()


async def test_lot_process_merge_and_conservative_unit_benchmarks():
    engine = create_async_engine(DATABASE_URL.replace('postgresql://', 'postgresql+asyncpg://', 1))
    token = uuid.uuid4().hex
    try:
        async with engine.begin() as conn:
            source = uuid.uuid4()
            await conn.execute(source_records.insert().values(id=source, source_system='KHMDHS',
                resource_type='contract', source_native_id=token, content_sha256=token * 2,
                payload_uri='test://unit-prices', fetched_at=datetime.now(timezone.utc), license_code='TEST'))
            target = None
            for index in range(5):
                process, act = uuid.uuid4(), uuid.uuid4()
                await conn.execute(procurement_processes.insert().values(id=process, public_id=f'{token}-{index}', title='Unit price test'))
                await conn.execute(procurement_acts.insert().values(id=act, act_type='CONTRACT', title='Unit price test',
                    source_record_id=source, publication_date=datetime.now(timezone.utc).date(), source_details={}))
                lines = [{'description': f'Sugar {token}', 'quantity': 1000, 'unit': 'g',
                          'cost_without_vat': index + 1, 'cpv_codes': ['15830000'], 'lot_id': 'LOT-1'}]
                lots = explicit_lots({'lots': [{'id': 'LOT-1', 'title': 'Food', 'currency': 'EUR',
                                               'cpvCodes': ['15830000'], 'suppliers': [{'name': 'A supplier'}]}]})
                await persist_lots_and_lines(conn, act_id=act, source_record_id=source, lots=lots,
                                             lines=lines, currency='USD' if index == 4 else 'EUR')
                await conn.execute(procurement_acts.update().where(procurement_acts.c.id == act).values(process_id=process))
                assert (await conn.execute(sa.select(procurement_lots.c.process_id).where(
                    procurement_lots.c.act_id == act))).scalar_one() == process
                await persist_lots_and_lines(conn, act_id=act, source_record_id=source, lots=lots,
                                             lines=lines, currency='USD' if index == 4 else 'EUR')
                assert (await conn.execute(sa.select(sa.func.count()).select_from(procurement_line_items).where(
                    procurement_line_items.c.act_id == act))).scalar_one() == 1
                if index == 0:
                    target = uuid.uuid5(act, 'line:0')
            result = await benchmark_line(conn, target)
            assert result['status'] == 'COMPARABLE'
            assert result['sample_size'] == 3
            assert result['median'] == 3
    finally:
        await engine.dispose()


async def test_native_crm_round_trip_conflict_and_tenant_isolation(monkeypatch):
    tenant, other = uuid.uuid4(), uuid.uuid4()
    monkeypatch.setenv('PROCINTEL_DEV_AUTH', 'true')
    monkeypatch.setenv('PROCINTEL_DEV_TENANT_ID', str(tenant))
    monkeypatch.setenv('PROCINTEL_DEV_EMAIL', f'{tenant}@example.test')
    monkeypatch.setenv('PROCINTEL_CRM_ENCRYPTION_KEY', Fernet.generate_key().decode())
    engine = create_async_engine(DATABASE_URL.replace('postgresql://', 'postgresql+asyncpg://', 1))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as api:
            assert (await api.get('/v1/workspace/me')).status_code == 200
            saved = await api.put('/v1/crm/connections/HUBSPOT', json={'access_token': 'do-not-leak',
                'external_id_field': 'procintel_id', 'stage_mapping': {'QUALIFYING': 'qualified', 'WON': 'won', 'LOST': 'lost'}})
            assert saved.status_code == 200, saved.text
            listing = await api.get('/v1/crm/connections')
            assert 'do-not-leak' not in listing.text and 'credentials_encrypted' not in listing.text
            monkeypatch.setenv('PROCINTEL_DEV_TENANT_ID', str(other))
            assert (await api.get('/v1/crm/connections')).json() == []
            monkeypatch.setenv('PROCINTEL_DEV_TENANT_ID', str(tenant))
        workspace, process = uuid.uuid4(), uuid.uuid4()
        async with engine.begin() as conn:
            user = (await conn.execute(sa.select(tenant_memberships.c.user_id).where(
                tenant_memberships.c.tenant_id == tenant))).scalar_one()
            await conn.execute(procurement_processes.insert().values(id=process, public_id=str(process), title='CRM test'))
            await conn.execute(bid_workspaces.insert().values(id=workspace, process_id=process, tenant_id=tenant))
            job = await enqueue_native(conn, tenant_id=tenant, workspace_id=workspace, user_id=user, provider='HUBSPOT', payload={})
        remote = {}
        def handler(request):
            if request.method == 'GET':
                return httpx.Response(200, json={'id': '123', 'properties': {'dealstage': remote['stage']}}) if remote else httpx.Response(404)
            import json
            remote['stage'] = json.loads(request.content)['inputs'][0]['properties']['dealstage']
            return httpx.Response(200, json={'results': [{'id': '123'}]})
        async with engine.connect() as conn, httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await sync_due_crm(conn, client)
            assert remote['stage'] == 'qualified'
            remote['stage'] = 'won'
            await conn.execute(crm_handoffs.update().where(crm_handoffs.c.id == job['id']).values(next_retry_at=None))
            await conn.commit()
            await sync_due_crm(conn, client)
            assert (await conn.execute(sa.select(bid_workspaces.c.status).where(bid_workspaces.c.id == workspace))).scalar_one() == 'WON'
            await conn.execute(bid_workspaces.update().where(bid_workspaces.c.id == workspace).values(status='QUALIFYING'))
            remote['stage'] = 'lost'
            await conn.execute(crm_handoffs.update().where(crm_handoffs.c.id == job['id']).values(next_retry_at=None))
            await conn.commit()
            await sync_due_crm(conn, client)
            assert (await conn.execute(sa.select(crm_handoffs.c.status).where(crm_handoffs.c.id == job['id']))).scalar_one() == 'CONFLICT'
            # Enforce the actual app-role RLS policy, even for direct queries.
            await conn.execute(sa.text('SET LOCAL ROLE procintel_app'))
            await conn.execute(sa.text("SELECT set_config('app.tenant_id', :id, true)"), {'id': str(other)})
            assert (await conn.execute(sa.select(crm_connections.c.id).where(crm_connections.c.tenant_id == tenant))).first() is None
            await conn.rollback()
    finally:
        await engine.dispose()


async def test_semantic_retrieval_scope_and_reextraction_invalidation(monkeypatch):
    monkeypatch.setenv('PROCINTEL_EMBEDDING_MODEL', 'test-embeddings')
    monkeypatch.setenv('PROCINTEL_EMBEDDING_API_KEY', 'test-key')
    monkeypatch.setenv('PROCINTEL_EMBEDDING_ENDPOINT', 'https://embeddings.test')
    engine = create_async_engine(DATABASE_URL.replace('postgresql://', 'postgresql+asyncpg://', 1))
    process, act, doc, source = (uuid.uuid4() for _ in range(4))
    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(id=source, source_system='TEST', resource_type='DOC_TEST',
                source_native_id=str(source), content_sha256=source.hex * 2, payload_uri='test://doc',
                fetched_at=datetime.now(timezone.utc), license_code='TEST'))
            await conn.execute(procurement_processes.insert().values(id=process, public_id=str(process), title='Document test'))
            await conn.execute(procurement_acts.insert().values(id=act, process_id=process, source_record_id=source, act_type='NOTICE'))
            await conn.execute(documents.insert().values(id=doc, sha256=doc.hex * 2, object_uri='test://pdf', file_size=100))
            await conn.execute(document_act_links.insert().values(document_id=doc, act_id=act))
            await write_document_pages(conn, document_id=doc, pages=[PageWrite(1, 'The system shall use redundant nodes.', 'TEXT_LAYER')])
        import json
        def handler(request):
            inputs = json.loads(request.content)['input']
            return httpx.Response(200, json={'data': [{'index': i, 'embedding': [1, 0]} for i in range(len(inputs))]})
        async with engine.connect() as conn, httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await embed_pending_chunks(conn, client, limit=256)
            hits = await semantic_hits(conn, client, process_id=process, query='resilience', limit=5)
            assert hits and hits[0]['document_id'] == doc
            assert await semantic_hits(conn, client, process_id=uuid.uuid4(), query='resilience', limit=5) == []
            await write_document_pages(conn, document_id=doc, pages=[PageWrite(1, 'Replacement source text.', 'TEXT_LAYER')])
            assert (await conn.execute(sa.select(document_chunks.c.embedding).where(document_chunks.c.document_id == doc))).scalar_one() is None
            assert await semantic_hits(conn, client, process_id=process, query='resilience', limit=5) == []
            await conn.commit()
    finally:
        await engine.dispose()


async def test_support_threads_internal_notes_assignment_and_conflicts(monkeypatch):
    tenant = uuid.uuid4()
    monkeypatch.setenv('PROCINTEL_DEV_AUTH', 'true')
    monkeypatch.setenv('PROCINTEL_DEV_TENANT_ID', str(tenant))
    monkeypatch.setenv('PROCINTEL_DEV_EMAIL', f'{tenant}@example.test')
    monkeypatch.delenv('PROCINTEL_SUPPORT_SUBJECTS', raising=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as api:
        created = await api.post('/v1/support/tickets', json={'subject': 'Need help', 'description': 'A test support request'})
        assert created.status_code == 201, created.text
        path = '/v1/support/tickets/' + created.json()['id']
        assert (await api.get(path + '?tenant_id=' + str(uuid.uuid4()))).status_code == 403
        assert (await api.post(path + '/messages', json={'body': 'private', 'is_internal': True})).status_code == 403
        detail = (await api.get(path)).json()
        assert (await api.patch(path, json={'version': detail['ticket']['version'], 'assigned_agent_subject': 'local-owner'})).status_code == 403
        monkeypatch.setenv('PROCINTEL_SUPPORT_SUBJECTS', 'local-owner')
        assert (await api.post(path + '/messages', json={'body': 'Internal investigation', 'is_internal': True})).status_code == 201
        assert (await api.post(path + '/messages', json={'body': 'Please send more details'})).status_code == 201
        detail = (await api.get(path)).json()
        assert detail['ticket']['status'] == 'WAITING_CUSTOMER'
        assigned = await api.patch(path, json={'version': detail['ticket']['version'], 'assigned_agent_subject': 'local-owner'})
        assert assigned.status_code == 200
        assert (await api.patch(path, json={'version': detail['ticket']['version'], 'status': 'CLOSED'})).status_code == 409
        monkeypatch.delenv('PROCINTEL_SUPPORT_SUBJECTS')
        detail = (await api.get(path)).json()
        assert len(detail['messages']) == 1 and 'Internal investigation' not in str(detail)
        escalated = await api.patch(path, json={'version': detail['ticket']['version'], 'escalation_reason': 'The service is unavailable'})
        assert escalated.status_code == 200 and escalated.json()['priority'] == 'URGENT'
        resolved = await api.patch(path, json={'version': escalated.json()['version'], 'status': 'RESOLVED'})
        assert resolved.json()['resolved_at']
        reopened = await api.patch(path, json={'version': resolved.json()['version'], 'status': 'OPEN'})
        assert reopened.json()['resolved_at'] is None


async def test_historical_backfill_and_bulk_xml_import(tmp_path):
    from services.product.maintenance import backfill
    from services.ingestion.connectors.ted.bulk import import_file
    engine = create_async_engine(DATABASE_URL.replace('postgresql://', 'postgresql+asyncpg://', 1))
    try:
        async with engine.connect() as conn:
            result = await backfill(conn, 10)
            assert set(result) == {'acts', 'pages'}
        xml = tmp_path / 'notice.xml'
        identifier = str(uuid.uuid4())
        xml.write_text(f'''<Notice><NoticeId>{identifier}</NoticeId><Title>Bulk test</Title>
          <Lot><ID>LOT-1</ID><Title>Software</Title><CpvCode>72000000</CpvCode>
          <EstimatedValue currencyID="EUR">100</EstimatedValue></Lot></Notice>''')
        assert await import_file(xml, str(tmp_path / 'raw'), DATABASE_URL) == 1
        assert await import_file(xml, str(tmp_path / 'raw'), DATABASE_URL) == 0
    finally:
        await engine.dispose()


async def test_backfill_skips_empty_pages_and_locked_rows_and_finishes():
    from services.product.maintenance import backfill

    engine = create_async_engine(DATABASE_URL.replace('postgresql://', 'postgresql+asyncpg://', 1))
    source, act, lot_only, doc, text_page, blank_page = [uuid.uuid4() for _ in range(6)]
    lots = explicit_lots({'lots': [{'id': 'LOT-1', 'title': 'Historical lot', 'currency': 'EUR'}]})
    lines = [{'description': 'Historical sugar', 'quantity': 2, 'unit': 'kg',
              'cost_without_vat': 10, 'cpv_codes': ['15830000'], 'lot_id': 'LOT-1'}]
    try:
        async with engine.begin() as conn:
            await conn.execute(source_records.insert().values(
                id=source, source_system='TEST', resource_type='BACKFILL_TEST',
                source_native_id=str(source), content_sha256=source.hex * 2,
                payload_uri='test://backfill', fetched_at=datetime.now(timezone.utc), license_code='TEST',
            ))
            for act_id, details in [(act, {'object_details': lines, 'lots': lots}),
                                    (lot_only, {'object_details': None, 'lots': lots})]:
                await conn.execute(procurement_acts.insert().values(
                    id=act_id, act_type='CONTRACT', title='Backfill fixture',
                    source_record_id=source, currency='EUR', source_details=details,
                ))
            # Legacy JSON null/scalar fields must not abort other records' backfill.
            for value in [None, 'legacy', {}]:
                await conn.execute(procurement_acts.insert().values(
                    id=uuid.uuid4(), act_type='CONTRACT', title='Legacy empty details',
                    source_record_id=source, source_details={'object_details': value, 'lots': value},
                ))
            # A partial earlier import must be repaired, even if a line already exists.
            await persist_lots_and_lines(conn, act_id=act, source_record_id=source, lots=[],
                                         lines=[{'description': 'Outdated partial import'}])
            await conn.execute(procurement_acts.update().where(procurement_acts.c.id == act).values(
                source_details={'object_details': lines, 'lots': lots},
            ))
            await conn.execute(documents.insert().values(id=doc, object_uri='test://backfill.pdf', sha256=doc.hex * 2))
            await conn.execute(document_pages.insert(), [
                {'id': blank_page, 'document_id': doc, 'page_number': 1,
                 'text': ' \n\t\r\f\v\xa0\u2003\u202f', 'extraction_method': 'TEXT_LAYER'},
                {'id': text_page, 'document_id': doc, 'page_number': 2,
                 'text': 'The system shall preserve historical evidence.', 'extraction_method': 'TEXT_LAYER'},
            ])
        async with engine.connect() as conn:
            # Exercise the actual production database role, including row locking grants.
            await conn.execute(sa.text('SET ROLE procintel_app'))
            await conn.commit()
            async with engine.connect() as locked:
                await locked.execute(sa.select(procurement_acts.c.id).where(
                    procurement_acts.c.id == act).with_for_update())
                await locked.execute(sa.select(document_pages.c.id).where(
                    document_pages.c.id == text_page).with_for_update())
                await backfill(conn, 1000)
                assert (await conn.execute(sa.select(procurement_line_items.c.description).where(
                    procurement_line_items.c.act_id == act))).scalar_one() == 'Outdated partial import'
                assert (await conn.execute(sa.select(sa.func.count()).select_from(document_chunks).where(
                    document_chunks.c.page_id == text_page))).scalar_one() == 0
                await locked.rollback()
            for _ in range(10):
                if await backfill(conn, 1000) == {'acts': 0, 'pages': 0}:
                    break
            else:
                pytest.fail('Backfill did not finish; an empty record is being retried')
            item = (await conn.execute(sa.select(procurement_line_items).where(
                procurement_line_items.c.act_id == act))).one()
            assert item.description == 'Historical sugar' and item.unit_price == 5 and item.lot_id
            assert (await conn.execute(sa.select(sa.func.count()).select_from(procurement_lots).where(
                procurement_lots.c.act_id.in_([act, lot_only])))).scalar_one() == 2
            chunks = (await conn.execute(sa.select(document_chunks).where(document_chunks.c.document_id == doc))).all()
            assert len(chunks) == 1 and chunks[0].page_id == text_page
            assert await backfill(conn, 1000) == {'acts': 0, 'pages': 0}
            assert (await conn.execute(sa.select(document_chunks.c.id).where(
                document_chunks.c.document_id == doc))).scalar_one() == chunks[0].id
    finally:
        await engine.dispose()


async def test_switching_plans_expires_an_abandoned_checkout(monkeypatch):
    from apps.api.deps import get_http_client

    tenant = uuid.uuid4()
    monkeypatch.setenv('PROCINTEL_DEV_AUTH', 'true')
    monkeypatch.setenv('PROCINTEL_DEV_TENANT_ID', str(tenant))
    monkeypatch.setenv('PROCINTEL_DEV_EMAIL', f'{tenant}@example.test')
    monkeypatch.setenv('STRIPE_SECRET_KEY', 'test-only')
    monkeypatch.setenv('STRIPE_PRICE_STARTER_MONTHLY', 'price_starter_m')
    monkeypatch.setenv('STRIPE_PRICE_STARTER_ANNUAL', 'price_starter_a')
    calls = []

    def stripe(request):
        calls.append((request.method, request.url.path, request.headers.get('Idempotency-Key')))
        if request.url.path.endswith('/expire'):
            return httpx.Response(200, json={'id': request.url.path.split('/')[-2], 'status': 'expired'})
        session_id = f'cs_test_{len(calls)}'
        return httpx.Response(200, json={'id': session_id, 'url': f'https://checkout.stripe.test/{session_id}',
                                         'expires_at': int(datetime.now(timezone.utc).timestamp()) + 86400})

    async def stripe_client():
        async with httpx.AsyncClient(transport=httpx.MockTransport(stripe)) as client:
            yield client

    app.dependency_overrides[get_http_client] = stripe_client
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as api:
            assert (await api.get('/v1/workspace/me')).status_code == 200
            monthly = await api.post('/v1/commercial/checkout', json={'plan_code': 'STARTER', 'billing_cycle': 'MONTHLY'})
            assert monthly.status_code == 200, monthly.text
            again = await api.post('/v1/commercial/checkout', json={'plan_code': 'STARTER', 'billing_cycle': 'MONTHLY'})
            assert again.json()['checkout_url'] == monthly.json()['checkout_url']
            annual = await api.post('/v1/commercial/checkout', json={'plan_code': 'STARTER', 'billing_cycle': 'ANNUAL'})
            assert annual.status_code == 200, annual.text
            assert annual.json()['checkout_url'] != monthly.json()['checkout_url']
        assert ('POST', '/v1/checkout/sessions/cs_test_1/expire', None) in calls
        keys = [key for method, path, key in calls if path == '/v1/checkout/sessions']
        assert len(keys) == 2 and len(set(keys)) == 2
    finally:
        app.dependency_overrides.pop(get_http_client, None)
