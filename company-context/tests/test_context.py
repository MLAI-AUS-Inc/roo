import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from context_service.api.app import create_app
from context_service.api.authentication import BackendLogin
from context_service.worker import process_once
from context_service.hindsight import Hindsight
from context_service.storage import Registry

TOKEN = 'synthetic-admin-token-which-is-32-characters'
AUTH = {'Authorization': f'Bearer {TOKEN}'}
READ_TOKEN = 'test-read-only-service-token-32-characters'
READ_AUTH = {'Authorization': f'Bearer {READ_TOKEN}'}

@pytest.fixture(autouse=True)
def read_key(monkeypatch):
    monkeypatch.setenv('CONTEXT_READ_API_KEY', READ_TOKEN)


def login_backend():
    def handler(request):
        if request.headers.get('Authorization') != 'Bearer ' + TOKEN:
            return httpx.Response(401, json={'error': 'invalid_token'})
        return httpx.Response(200, json={'id': '7', 'name': 'Test Administrator', 'is_superuser': True, 'client_id': 'company-context', 'audience': 'company-context', 'scope': 'profile'})
    return BackendLogin('https://backend.test', 'https://context.test', transport=httpx.MockTransport(handler))


class Memory:
    def __init__(self):
        self.retained = []
        self.removed = []
        self.facts = []
        self.count = 2
        self.status = 'completed'
        self.fail = False

    async def retain(self, document):
        self.retained.append(document.copy())
        if self.fail:
            raise RuntimeError('sensitive-provider-error')

    async def operation(self, operation_id):
        return {'status': self.status}

    async def operations(self, offset=0, limit=100, status=None):
        operations = [{'id': d['operation_id'], 'document_id': d['id'], 'status': self.status, 'task_type': 'retain'}
                      for d in self.retained]
        operations += getattr(self, 'extra_operations', [])
        if status:
            operations = [operation for operation in operations if operation.get('status') == status]
        return {'operations': operations[offset:offset + limit], 'total': len(operations)}

    async def document(self, document_id):
        return {'memory_unit_count': self.count}

    async def preview(self, content):
        return {'facts': [{'text': content, 'fact_type': 'world'}]}

    async def memories(self, document_id):
        return {'items': [{'id': 'allowed', 'document_id': document_id, 'text': 'A stored fact'},
                          {'id': 'other', 'document_id': str(uuid4()), 'text': 'Other source'}]}

    async def graph(self, document_id):
        return {'nodes': [{'data': {'id': 'allowed', 'text': 'A stored fact'}},
                          {'data': {'id': 'other', 'text': 'Other source'}}],
                'edges': [{'data': {'source': 'allowed', 'target': 'other'}}]}

    async def bank_memories(self):
        return {'items': self.facts, 'total': len(self.facts)}

    async def bank_graph(self):
        return {'nodes': [{'data': {'id': 'public-memory', 'text': 'Public fact'}},
                          {'data': {'id': 'draft-memory', 'text': 'Draft fact'}}],
                'edges': [{'data': {'source': 'public-memory', 'target': 'draft-memory'}}]}

    async def delete(self, document_id):
        self.removed.append(document_id)

    async def recall(self, query, document_ids):
        return {'results': self.facts}

    async def request(self, *args):
        return {}

    async def close(self):
        pass


@pytest.fixture
def service(tmp_path):
    memory = Memory()
    app = create_app(tmp_path, memory, login_backend())
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, app=app, memory=memory, directory=tmp_path)


def draft(service, **kwargs):
    response = service.client.post('/v1/documents', headers={**AUTH, 'Idempotency-Key': str(uuid4())},
                                   json={'title':'Invoice schedule', 'content':'Project A invoices go out on the last Thursday of every month.', **kwargs})
    assert response.status_code == 201, response.text
    return response.json()


def publish(service, document):
    response = service.client.post(f"/v1/documents/{document['id']}/publish", headers=AUTH, json={'confirm_public':True})
    assert response.status_code == 202, response.text
    service.client.portal.call(process_once, service.app)
    service.memory.facts.append({'document_id':document['id'], 'type':'world'})


def recall(service):
    return service.client.post('/v1/recall', headers=READ_AUTH, json={'query':'When do we invoice?'}).json()['evidence']


def test_read_credential_only_grants_published_read_access(service, monkeypatch):
    document = draft(service)
    publish(service, document)
    assert service.client.get('/v1/documents').status_code == 401
    assert service.client.post('/v1/recall', json={'query': 'When?'}).status_code == 401
    assert service.client.get('/v1/documents', headers=READ_AUTH).status_code == 200
    assert service.client.post('/v1/recall', headers=READ_AUTH, json={'query': 'When?'}).status_code == 200
    assert service.client.get('/v1/admin/documents', headers=READ_AUTH).status_code == 401
    assert service.client.post('/v1/documents', headers={**READ_AUTH, 'Idempotency-Key': str(uuid4())}, json={'title': 'x', 'content': 'y'}).status_code == 401


def test_ingestion_credential_can_publish_but_cannot_delete_or_administer(service, monkeypatch):
    key = 'separate-ingestion-key-for-testing-123456789'
    monkeypatch.setenv('CONTEXT_INGEST_API_KEY', key)
    headers = {'Authorization': f'Bearer {key}', 'Idempotency-Key': str(uuid4())}
    result = service.client.post('/v1/documents', headers=headers, json={'title': 'Website', 'content': 'Public knowledge'})
    assert result.status_code == 201
    document = result.json()
    assert document['created_by'] == 'service:ingestion'
    assert service.client.post(f"/v1/documents/{document['id']}/publish", headers=headers, json={'confirm_public': True}).status_code == 202
    assert service.client.delete(f"/v1/documents/{document['id']}", headers=headers).status_code == 401
    assert service.client.get('/v1/admin/documents', headers=headers).status_code == 401
    assert service.client.get('/v1/documents', headers=headers).status_code == 401
    monkeypatch.setenv('CONTEXT_INGEST_API_KEY', READ_TOKEN)
    assert service.client.post('/v1/documents', headers={**READ_AUTH, 'Idempotency-Key': str(uuid4())}, json={'title': 'x', 'content': 'y'}).status_code == 401
    monkeypatch.delenv('CONTEXT_READ_API_KEY')
    assert service.client.get('/v1/documents', headers=READ_AUTH).status_code == 401


def test_only_named_admins_can_mutate_and_drafts_are_not_public(service):
    payload = {'title':'Public rule', 'content':'No private material.'}
    for headers in ({}, {'Authorization':'Bearer wrong'}, {'X-Admin':'true'}):
        assert service.client.post('/v1/documents', headers=headers, json=payload).status_code == 401
    document = draft(service)
    assert service.client.get('/v1/documents', headers=READ_AUTH).json() == {'items':[]}
    assert recall(service) == []
    assert not service.memory.retained
    assert service.client.post(f"/v1/documents/{document['id']}/publish", headers=AUTH, json={'confirm_public':False}).status_code == 422
    assert service.client.delete(f"/v1/documents/{document['id']}").status_code == 401


def test_admin_preview_does_not_publish_and_memories_are_scoped(service):
    document = draft(service)
    base = f"/v1/admin/documents/{document['id']}"
    assert service.client.post(base + '/preview').status_code == 401
    response = service.client.post(base + '/preview', headers=AUTH)
    assert response.status_code == 200
    assert response.json()['facts'][0]['text'] == document['content']
    assert not service.memory.retained
    assert service.client.get('/v1/documents', headers=READ_AUTH).json() == {'items': []}
    assert service.client.get(base + '/memories', headers=AUTH).status_code == 409
    publish(service, document)
    assert service.client.post(base + '/preview', headers=AUTH).status_code == 409
    result = service.client.get(base + '/memories', headers=AUTH).json()
    assert [item['text'] for item in result['items']] == ['A stored fact']


def test_admin_recall_returns_only_published_source_memories(service):
    public = draft(service)
    private = draft(service, title='Private draft', content='Not published')
    publish(service, public)
    service.memory.facts = [
        {'document_id': public['id'], 'type': 'world', 'text': 'Public fact'},
        {'document_id': private['id'], 'type': 'world', 'text': 'Private fact'},
        {'document_id': public['id'], 'type': 'observation', 'text': 'Mixed lineage'},
    ]
    assert service.client.post('/v1/admin/recall', json={'query': 'Question'}).status_code == 401
    response = service.client.post('/v1/admin/recall', headers=AUTH, json={'query': 'Question'})
    assert response.status_code == 200
    assert response.json()['items'] == [{'text': 'Public fact', 'type': 'world', 'document_id': public['id'], 'title': public['title']}]


def test_graph_and_operations_require_admin_and_restrict_provenance(service):
    document = draft(service)
    base = f"/v1/admin/documents/{document['id']}"
    assert service.client.get('/v1/admin/operations').status_code == 401
    assert service.client.get(base + '/graph').status_code == 401
    assert service.client.get(base + '/graph', headers=AUTH).status_code == 409
    publish(service, document)
    graph = service.client.get(base + '/graph', headers=AUTH).json()
    assert graph == {'nodes': [{'id': 'allowed', 'text': 'A stored fact'}], 'edges': []}
    operations = service.client.get('/v1/admin/operations', headers=AUTH).json()['items']
    assert len(operations) == 1 and operations[0]['document_id'] == document['id']
    assert service.client.get(base + '/operation', headers=AUTH).json()['status'] == 'completed'


def test_bank_memory_views_exclude_drafts_and_cross_source_graph_edges(service):
    public = draft(service)
    private = draft(service, title='Draft only')
    publish(service, public)
    service.memory.facts = [
        {'id': 'public-memory', 'document_id': public['id'], 'text': 'Public fact'},
        {'id': 'draft-memory', 'document_id': private['id'], 'text': 'Draft fact'},
    ]
    assert service.client.get('/v1/admin/memories').status_code == 401
    assert service.client.get('/v1/admin/graph').status_code == 401
    memories = service.client.get('/v1/admin/memories', headers=AUTH).json()['items']
    assert [m['id'] for m in memories] == ['public-memory']
    assert memories[0]['source_title'] == public['title']
    graph = service.client.get('/v1/admin/graph', headers=AUTH).json()
    assert graph == {'nodes': [{'id': 'public-memory', 'text': 'Public fact'}], 'edges': []}


def test_entity_relationships_only_use_published_evidence(service):
    public = draft(service)
    private = draft(service, title='Draft')
    publish(service, public)
    service.memory.facts = [
        {'document_id': public['id'], 'text': 'A worked with B', 'entities': 'A, B'},
        {'document_id': private['id'], 'text': 'Secret', 'entities': 'A, Secret'},
    ]
    assert service.client.get('/v1/admin/entities/relationships').status_code == 401
    result = service.client.get('/v1/admin/entities/relationships', headers=AUTH).json()
    assert result['relationships'] == [{'source': 'A', 'target': 'B', 'count': 1,
                                        'evidence': [{'text': 'A worked with B', 'title': public['title']}]}]
    assert {item['name'] for item in result['entities']} == {'A', 'B'}


def test_operation_history_filters_unmanaged_sources(service):
    document = draft(service)
    publish(service, document)
    service.memory.extra_operations = [
        {'id': 'older', 'document_id': document['id'], 'status': 'failed', 'error_message': 'secret'},
        {'id': 'unmanaged', 'document_id': str(uuid4()), 'status': 'completed'},
    ]
    response = service.client.get('/v1/admin/operations', headers=AUTH).json()
    assert {op['id'] for op in response['items']} == {document['operation_id'], 'older'}
    assert 'secret' not in str(response)
    assert service.client.get('/v1/admin/operations/older', headers=AUTH).status_code == 200
    assert service.client.get('/v1/admin/operations/unmanaged', headers=AUTH).status_code == 404
    failed = service.client.get('/v1/admin/operations?status=failed', headers=AUTH).json()
    assert [op['id'] for op in failed['items']] == ['older']
    assert service.client.get('/v1/admin/operations/older?status=failed', headers=AUTH).status_code == 200


@pytest.mark.parametrize('path', ['/v1/admin/documents', '/v1/admin/audit'])
def test_admin_reads_remain_protected(service, path):
    denied = service.client.get(path)
    assert denied.status_code == 401
    assert denied.headers['WWW-Authenticate'] == 'Bearer'
    assert service.client.get(path, headers={'Authorization': 'Bearer wrong'}).status_code == 401
    response = service.client.get(path, headers=AUTH)
    assert response.status_code == 200
    assert response.json()['items'] == []


def test_health_reports_backend_and_worker_failures(service):
    assert service.client.get('/health/live').json() == {'status': 'ok'}
    assert service.client.get('/health/ready').status_code == 200
    async def unavailable(*args):
        raise RuntimeError('sensitive-provider-error')
    service.memory.request = unavailable
    response = service.client.get('/health/ready')
    assert response.status_code == 503
    assert response.json() == {'detail': 'Hindsight public bank not ready'}
    service.app.state.worker = SimpleNamespace(done=lambda: True)
    assert service.client.get('/health/ready').json() == {'detail': 'Context worker unavailable'}
    assert service.client.get('/health/live').status_code == 200


def test_publish_grounded_evidence_and_delete(service):
    document = draft(service)
    publish(service, document)
    assert recall(service)[0]['text'] == document['content']
    public = service.client.get('/v1/documents', headers=READ_AUTH).json()['items'][0]
    assert 'operation_id' not in public and 'idempotency_key' not in public
    assert service.client.delete(f"/v1/documents/{document['id']}", headers=AUTH).status_code == 202
    assert recall(service) == []  # before upstream cleanup
    service.client.portal.call(process_once, service.app)
    assert document['id'] in service.memory.removed
    persisted = (service.directory / 'registry.json').read_text()
    assert document['content'] not in persisted and 'deleted' in persisted


def test_replacement_publishes_atomically_and_retires_previous(service):
    original = draft(service)
    publish(service, original)
    replacement = draft(service, content='Project A invoices are now issued on Mondays.', replaces=original['id'])
    assert [e['id'] for e in recall(service)] == [original['id']]
    publish(service, replacement)
    assert [e['id'] for e in recall(service)] == [replacement['id']]
    service.client.portal.call(process_once, service.app)
    assert original['id'] in service.memory.removed


def test_zero_facts_and_failed_operations_never_publish(service):
    document = draft(service)
    service.memory.count = 0
    publish(service, document)
    assert recall(service) == []
    record = service.client.get('/v1/admin/documents', headers=AUTH).json()['items'][0]
    assert record['status'] == 'failed' and record['error'] == 'no_memories'
    service.memory.count = 1
    service.memory.status = 'failed'
    service.client.post(f"/v1/documents/{document['id']}/publish", headers=AUTH, json={'confirm_public':True})
    service.client.portal.call(process_once, service.app)
    assert recall(service) == []


def test_foreign_draft_and_observation_facts_are_excluded(service):
    document = draft(service)
    publish(service, document)
    other = draft(service)
    service.memory.facts = [
        {'document_id':document['id'], 'type':'observation'},
        {'document_id':other['id'], 'type':'world'},
        {'document_id':'old-private-brain', 'type':'world'},
    ]
    assert recall(service) == []


def test_delete_during_recall_wins(service):
    document = draft(service)
    publish(service, document)
    async def racing(query, ids):
        async with service.app.state.mutex:
            service.app.state.registry.data['documents'][document['id']]['status'] = 'deleting'
        return {'results':[{'document_id':document['id'], 'type':'world'}]}
    service.memory.recall = racing
    assert recall(service) == []


def test_delete_waits_for_inflight_retain_before_cleanup(service):
    document = draft(service)
    service.memory.status = 'processing'
    publish(service, document)
    service.client.delete(f"/v1/documents/{document['id']}", headers=AUTH)
    service.client.portal.call(process_once, service.app)
    assert not service.memory.removed
    service.memory.status = 'completed'
    service.client.portal.call(process_once, service.app)
    assert service.memory.removed == [document['id']]


def test_worker_advances_four_ingestions_without_head_of_line_blocking(service):
    documents = [draft(service, title=f'Source {index}') for index in range(6)]
    for document in documents:
        response = service.client.post(f"/v1/documents/{document['id']}/publish", headers=AUTH,
                                       json={'confirm_public': True})
        assert response.status_code == 202
    statuses = {}
    async def operation(operation_id):
        return {'status': statuses.get(operation_id, 'processing')}
    service.memory.operation = operation

    service.client.portal.call(process_once, service.app)
    assert [item['id'] for item in service.memory.retained] == [d['id'] for d in documents[:4]]

    # The first job remains slow; completing the second frees a slot for the fifth.
    statuses[documents[1]['operation_id']] = 'completed'
    service.client.portal.call(process_once, service.app)
    assert [item['id'] for item in service.memory.retained] == [d['id'] for d in documents[:5]]
    assert service.app.state.registry.data['documents'][documents[1]['id']]['status'] == 'published'
    assert service.app.state.registry.data['documents'][documents[0]['id']]['status'] == 'processing'

    # A deletion waits for its retain operation, then cleans up and frees a slot.
    service.client.delete(f"/v1/documents/{documents[0]['id']}", headers=AUTH)
    service.client.portal.call(process_once, service.app)
    assert documents[0]['id'] not in service.memory.removed
    statuses[documents[0]['operation_id']] = 'completed'
    service.client.portal.call(process_once, service.app)
    assert documents[0]['id'] in service.memory.removed
    assert [item['id'] for item in service.memory.retained] == [d['id'] for d in documents]


def test_idempotency_and_input_limits(service):
    headers = {**AUTH, 'Idempotency-Key':'a-stable-request-id'}
    body = {'title':'Title', 'content':'Public source'}
    first = service.client.post('/v1/documents', headers=headers, json=body)
    again = service.client.post('/v1/documents', headers=headers, json=body)
    assert first.json()['id'] == again.json()['id']
    assert service.client.post('/v1/documents', headers=headers, json={**body,'content':'Changed'}).status_code == 409
    assert service.client.post('/v1/documents', headers=headers, json={**body,'bank_id':'private'}).status_code == 422
    assert service.client.post('/v1/documents', headers=headers, json={**body,'content':'x'*24001}).status_code == 422
    assert service.client.post('/v1/documents', headers=headers, content='x'*120001).status_code == 413
    assert service.client.post('/v1/recall', headers=READ_AUTH, json={'query':'x', 'bank_id':'private'}).status_code == 422


def test_registry_recovery_and_process_lock(tmp_path):
    registry = Registry(tmp_path)
    registry.data['documents']['queued'] = {'status':'processing'}
    registry.save()
    with pytest.raises(RuntimeError, match='one process'):
        Registry(tmp_path)
    registry.close()
    reopened = Registry(tmp_path)
    assert reopened.data['documents']['queued']['status'] == 'processing'
    reopened.close()


def test_missing_or_unsafe_login_urls_fail_closed(tmp_path):
    for backend, public in [('', ''), ('http://public.test', 'https://context.test'),
                            ('https://user:secret@backend.test', 'https://context.test'),
                            ('https://backend.test', 'https://context.test/path')]:
        with pytest.raises(ValueError):
            BackendLogin(backend, public)


def test_hindsight_http_contract():
    calls = []
    def handler(request):
        calls.append((request.method, request.url.path, request.content))
        return httpx.Response(200, json={'results':[]})
    import asyncio
    async def run():
        backend = Hindsight('http://memory.test', 'mlai-public-context', transport=httpx.MockTransport(handler))
        doc = {'id':str(uuid4()), 'operation_id':str(uuid4()), 'content':'Public rule', 'title':'Rule'}
        await backend.retain(doc)
        await backend.recall('What is the rule?', [doc['id']])
        await backend.close()
    asyncio.run(run())
    import json
    assert calls[0][1] == '/v1/default/banks/mlai-public-context/memories'
    retain = json.loads(calls[0][2])
    assert retain['async'] is True and retain['operation_id']
    recall = json.loads(calls[1][2])
    assert recall['types'] == ['world','experience'] and recall['tags_match'] == 'any_strict'


def test_portal_escapes_content_and_never_persists_token(service):
    import base64
    import hashlib
    import re
    response = service.client.get('/')
    assert response.status_code == 200
    assert 'Admin token' not in response.text
    script_paths = re.findall(r'<script[^>]+src="([^"]+)', response.text)
    assert script_paths and all(service.client.get(path).status_code == 200 for path in script_paths)
    inline = re.findall(r'<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>', response.text, re.S)
    policy = response.headers['Content-Security-Policy']
    assert "script-src 'self'" in policy and "'unsafe-inline'" not in policy
    assert all("'sha256-" + base64.b64encode(hashlib.sha256(item.encode()).digest()).decode() + "'" in policy for item in inline)
    source = (Path(__file__).resolve().parents[1] / 'frontend/src/app/page.jsx').read_text()
    assert 'localStorage' not in source and 'sessionStorage' not in source


def test_uncertain_ingestion_retry_reuses_operation_identity(service):
    document = draft(service)
    service.memory.fail = True
    service.client.post(f"/v1/documents/{document['id']}/publish", headers=AUTH, json={'confirm_public':True})
    for _ in range(3):
        service.client.portal.call(process_once, service.app)
    record = service.client.get('/v1/admin/documents', headers=AUTH).json()['items'][0]
    assert record['status'] == 'failed'
    assert 'sensitive-provider-error' not in json_text(service)
    service.client.post(f"/v1/documents/{document['id']}/publish", headers=AUTH, json={'confirm_public':True})
    service.memory.fail = False
    service.client.portal.call(process_once, service.app)
    assert {item['operation_id'] for item in service.memory.retained} == {document['operation_id']}


def json_text(service):
    return (service.directory / 'registry.json').read_text()


def test_interrupted_processing_resumes_after_restart(tmp_path):
    memory = Memory()
    app = create_app(tmp_path, memory, login_backend())
    with TestClient(app) as client:
        service = SimpleNamespace(client=client, app=app, memory=memory)
        document = draft(service)
        memory.status = 'processing'
        publish(service, document)
    memory.status = 'completed'
    restarted = create_app(tmp_path, memory, login_backend())
    with TestClient(restarted) as client:
        client.portal.call(process_once, restarted)
        assert client.get('/v1/documents', headers=READ_AUTH).json()['items'][0]['id'] == document['id']
        assert len(memory.retained) == 1
