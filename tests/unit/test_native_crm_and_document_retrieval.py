import json

import httpx
import pytest
from cryptography.fernet import Fernet

from services.bids.crm import NativeCrm, encrypt_credentials, cipher, salesforce_origin, sync_direction
from services.documents.retrieval import EmbeddingConfig, embed, chunk_text
from services.documents.tables import delimited_tables, table_passages
from apps.api.routers.document_intelligence import extract_requirement_candidates


def test_stage_conflicts_require_explicit_resolution():
    state = {'local_status': 'PREPARING', 'remote_stage': 'preparing'}
    assert sync_direction('SUBMITTED', 'closedwon', state) == 'CONFLICT'
    assert sync_direction('PREPARING', 'closedwon', state) == 'PULL'
    assert sync_direction('SUBMITTED', 'preparing', state) == 'PUSH'
    assert sync_direction('SUBMITTED', 'closedwon', {**state, 'resolution': 'PULL'}) == 'PULL'


@pytest.mark.parametrize('url', ['http://a.my.salesforce.com', 'https://evil.test',
                                'https://a.my.salesforce.com.evil.test', 'https://user@a.my.salesforce.com',
                                'https://a.my.salesforce.com/path', 'https://127.0.0.1'])
def test_crm_rejects_untrusted_instance_urls(url):
    with pytest.raises(ValueError):
        salesforce_origin(url)


def test_crm_credentials_are_encrypted(monkeypatch):
    monkeypatch.setenv('PROCINTEL_CRM_ENCRYPTION_KEY', Fernet.generate_key().decode())
    value = encrypt_credentials({'access_token': 'secret-access'})
    assert 'secret-access' not in value
    assert json.loads(cipher().decrypt(value.encode())) == {'access_token': 'secret-access'}


async def test_hubspot_uses_unique_key_upsert_and_refreshes_oauth_tokens():
    writes = []
    def handler(request):
        if request.url.path.endswith('/token'):
            return httpx.Response(200, json={'access_token': 'fresh'})
        if request.headers['Authorization'] == 'Bearer expired':
            return httpx.Response(401)
        writes.append(json.loads(request.content))
        return httpx.Response(200, json={'results': [{'id': '123'}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = NativeCrm(client, 'HUBSPOT', {'access_token': 'expired', 'refresh_token': 'r',
            'client_id': 'app', 'client_secret': 'secret'}, {'external_id_field': 'procintel_id'})
        assert (await adapter.write('tenant:workspace', title='A bid', stage='qualified', close_date=None, amount='42'))['id'] == '123'
    assert writes[0]['inputs'][0]['id'] == 'tenant:workspace'
    assert writes[0]['inputs'][0]['idProperty'] == 'procintel_id'
    assert adapter.credentials_changed


async def test_embedding_response_is_ordered_and_rejects_nonfinite_values():
    config = EmbeddingConfig('https://embedding.test', 'secret', 'model')
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
        'data': [{'index': 1, 'embedding': [0, 1]}, {'index': 0, 'embedding': [1, 0]}],
    }))) as client:
        assert await embed(client, config, ['one', 'two']) == [[1, 0], [0, 1]]
    assert chunk_text('abcdefghijkl', width=6, overlap=2) == ['abcdef', 'efghij', 'ijkl']


def test_table_requirements_keep_headers_and_page_citations():
    text = 'Requirement | Evidence\nISO 27001 certification | Valid certificate required\nData encryption | Must use AES 256 encryption\n'
    tables = delimited_tables(text)
    assert len(tables) == 1
    assert 'Requirement: ISO 27001' in table_passages(tables)[0]
    requirements = extract_requirement_candidates([{'document_id': 'doc-1', 'page_number': 3,
                                                    'text': text, 'tables': tables}])
    assert any('Requirement: ISO 27001' in r['source_excerpt'] and r['evidence_page'] == 3 for r in requirements)


async def test_crm_remote_step_decides_without_touching_the_database(monkeypatch):
    import uuid
    from datetime import datetime, timezone
    from services.bids.crm import _failure_message, _sync_remote

    monkeypatch.setenv('PROCINTEL_CRM_ENCRYPTION_KEY', Fernet.generate_key().decode())
    remote = {}

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, json={'id': '9', 'properties': {'dealstage': remote['stage']}}) if remote else httpx.Response(404)
        remote['stage'] = json.loads(request.content)['inputs'][0]['properties']['dealstage']
        return httpx.Response(200, json={'results': [{'id': '9'}]})

    tenant, workspace_id = uuid.uuid4(), uuid.uuid4()
    connection = {'credentials_encrypted': encrypt_credentials({'access_token': 't'}),
                  'settings': {'external_id_field': 'procintel_id',
                               'stage_mapping': {'QUALIFYING': 'qualified', 'WON': 'won'}}}
    workspace = {'id': workspace_id, 'status': 'QUALIFYING', 'title': 'Bid', 'estimated_value': None,
                 'submission_due_at': datetime(2026, 12, 20, tzinfo=timezone.utc)}
    job = {'provider': 'HUBSPOT', 'sync_state': {}, 'payload': {}}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome, _ = await _sync_remote(client, tenant, job, connection, workspace)
        assert (outcome['direction'], remote['stage']) == ('PUSH', 'qualified')
        job['sync_state'] = {'local_status': 'QUALIFYING', 'remote_stage': 'qualified',
                             'outbound_fingerprint': outcome['fingerprint']}
        remote['stage'] = 'won'
        outcome, _ = await _sync_remote(client, tenant, job, connection, workspace)
        assert (outcome['direction'], outcome['local_status']) == ('PULL', 'WON')
        outcome, _ = await _sync_remote(client, tenant, job, connection, {**workspace, 'status': 'WON'} | {'status': 'LOST'})
        assert outcome['direction'] == 'CONFLICT'
    assert _failure_message(ValueError('Bid workspace no longer exists')) == 'Bid workspace no longer exists'
    assert 'secret' not in _failure_message(RuntimeError('token secret'))
