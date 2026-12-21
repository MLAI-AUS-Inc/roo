"""Routes for /v1/admin."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query as QueryParam, Request

from ..dependencies import record, require_admin
from ..schemas import Query

router = APIRouter(prefix='/v1/admin')


@router.get('/memories')
async def all_memories(request: Request, actor=Depends(require_admin)):
    app = request.app
    try:
        result = await app.state.backend.bank_memories()
    except Exception:
        raise HTTPException(503, 'Memory details are unavailable') from None
    async with app.state.mutex:
        documents = app.state.registry.data['documents']
        items = []
        for memory in result.get('items', []):
            document = documents.get(memory.get('document_id'))
            if document and document['status'] == 'published':
                items.append({**memory, 'source_title': document['title']})
        return {'items': items, 'limited': result.get('total', len(result.get('items', []))) > len(result.get('items', []))}


@router.get('/graph')
async def all_graph(request: Request, actor=Depends(require_admin)):
    app = request.app
    try:
        memory_result = await app.state.backend.bank_memories()
        graph = await app.state.backend.bank_graph()
    except Exception:
        raise HTTPException(503, 'Memory graph is unavailable') from None
    async with app.state.mutex:
        documents = app.state.registry.data['documents']
        allowed = {m['id'] for m in memory_result.get('items', []) if isinstance(m.get('id'), str)
                   and (doc := documents.get(m.get('document_id'))) and doc['status'] == 'published'}
        nodes = [n['data'] for n in graph.get('nodes', []) if isinstance(n, dict)
                 and isinstance(n.get('data'), dict) and n['data'].get('id') in allowed]
        ids = {node['id'] for node in nodes}
        edges = [edge['data'] for edge in graph.get('edges', []) if isinstance(edge, dict)
                 and isinstance(edge.get('data'), dict) and edge['data'].get('source') in ids
                 and edge['data'].get('target') in ids]
        return {'nodes': nodes, 'edges': edges}


@router.get("/documents")
async def documents(request: Request, actor=Depends(require_admin)):
    app = request.app
    async with app.state.mutex:
        return {"items": list(app.state.registry.data["documents"].values()), "actor": actor}


@router.get("/audit")
async def activity(request: Request, actor=Depends(require_admin)):
    app = request.app
    async with app.state.mutex:
        return {"items": app.state.registry.data["audit"][-200:]}


@router.post('/recall')
async def analyze_recall(request: Request, payload: Query, actor=Depends(require_admin)):
    app = request.app
    async with app.state.mutex:
        active = {d['id'] for d in app.state.registry.data['documents'].values() if d['status'] == 'published'}
    if not active:
        return {'items': []}
    try:
        result = await app.state.backend.recall(payload.query, sorted(active))
    except Exception:
        raise HTTPException(503, 'Company Context retrieval unavailable') from None
    async with app.state.mutex:
        documents = app.state.registry.data['documents']
        items = []
        for fact in result.get('results', []):
            doc = documents.get(fact.get('document_id'))
            if doc and doc['id'] in active and doc['status'] == 'published' and fact.get('type') in {'world', 'experience'}:
                items.append({'text': fact.get('text', ''), 'type': fact['type'], 'document_id': doc['id'], 'title': doc['title']})
        return {'items': items[:50]}


@router.post('/documents/{document_id}/preview')
async def preview(request: Request, document_id: str, actor=Depends(require_admin)):
    app = request.app
    async with app.state.mutex:
        document = record(app, document_id).copy()
        if document['status'] not in {'draft', 'failed'}:
            raise HTTPException(409, 'Only drafts can be previewed')
    try:
        result = await app.state.backend.preview(document['content'])
    except Exception:
        raise HTTPException(503, 'Memory preview is unavailable') from None
    async with app.state.mutex:
        current = record(app, document_id)
        if current['status'] not in {'draft', 'failed'} or current['content'] != document['content']:
            raise HTTPException(409, 'Draft changed during preview')
    return {'facts': result.get('facts', [])}


@router.get('/documents/{document_id}/memories')
async def memories(request: Request, document_id: str, actor=Depends(require_admin)):
    app = request.app
    async with app.state.mutex:
        document = record(app, document_id).copy()
        if document['status'] != 'published':
            raise HTTPException(409, 'Only published sources have stored memories')
    try:
        result = await app.state.backend.memories(document['id'])
    except Exception:
        raise HTTPException(503, 'Memory details are unavailable') from None
    async with app.state.mutex:
        if record(app, document_id)['status'] != 'published':
            raise HTTPException(409, 'Source is no longer published')
    return {'items': [m for m in result.get('items', []) if m.get('document_id') == document['id']]}


@router.get('/documents/{document_id}/graph')
async def memory_graph(request: Request, document_id: str, actor=Depends(require_admin)):
    app = request.app
    async with app.state.mutex:
        document = record(app, document_id).copy()
        if document['status'] != 'published':
            raise HTTPException(409, 'Only published sources have a graph')
    try:
        memory_result = await app.state.backend.memories(document['id'])
        graph = await app.state.backend.graph(document['id'])
    except Exception:
        raise HTTPException(503, 'Memory graph is unavailable') from None
    # Graph nodes do not include source lineage: allow only IDs independently
    # verified against this document's memory listing, then keep internal edges.
    allowed = {m['id'] for m in memory_result.get('items', [])
               if m.get('document_id') == document['id'] and isinstance(m.get('id'), str)}
    nodes = [n['data'] for n in graph.get('nodes', [])
             if isinstance(n, dict) and isinstance(n.get('data'), dict) and n['data'].get('id') in allowed]
    node_ids = {n['id'] for n in nodes}
    edges = [e['data'] for e in graph.get('edges', [])
             if isinstance(e, dict) and isinstance(e.get('data'), dict)
             and e['data'].get('source') in node_ids and e['data'].get('target') in node_ids]
    async with app.state.mutex:
        if record(app, document_id)['status'] != 'published':
            raise HTTPException(409, 'Source is no longer published')
    return {'nodes': nodes, 'edges': edges}


@router.get('/operations')
async def operations(request: Request, offset: int = QueryParam(default=0, ge=0, le=100000), status: Literal['pending', 'processing', 'completed', 'failed', 'cancelled'] | None = None, actor=Depends(require_admin)):
    app = request.app
    try:
        result = await app.state.backend.operations(offset=offset, limit=100, status=status)
    except Exception:
        raise HTTPException(503, 'Ingestion operations are unavailable') from None
    async with app.state.mutex:
        documents = app.state.registry.data['documents']
        by_operation = {d.get('operation_id'): d for d in documents.values() if d.get('operation_id')}
        items = []
        for operation in result.get('operations', []):
            document = documents.get(operation.get('document_id')) or by_operation.get(operation.get('id'))
            if not document:
                continue
            fields = ('id', 'document_id', 'status', 'task_type', 'operation_type', 'created_at', 'updated_at', 'started_at', 'completed_at', 'retry_count', 'items_count')
            item = {key: operation.get(key) for key in fields}
            item['document_id'] = document['id']
            item['title'] = document.get('title') or 'Removed source'
            items.append(item)
        return {'items': items, 'offset': offset, 'has_more': offset + 100 < result.get('total', 0)}


@router.get('/operations/{operation_id}')
async def historical_operation(request: Request, operation_id: str, offset: int = QueryParam(default=0, ge=0, le=100000), status: Literal['pending', 'processing', 'completed', 'failed', 'cancelled'] | None = None, actor=Depends(require_admin)):
    app = request.app
    try:
        page = await app.state.backend.operations(offset=offset, limit=100, status=status)
    except Exception:
        raise HTTPException(503, 'Ingestion operations are unavailable') from None
    operation = next((item for item in page.get('operations', []) if item.get('id') == operation_id), None)
    async with app.state.mutex:
        documents = app.state.registry.data['documents']
        document = (documents.get(operation.get('document_id')) or
                    next((d for d in documents.values() if d.get('operation_id') == operation_id), None)) if operation else None
        if not document:
            raise HTTPException(404, 'Operation not found')
        document_id = document['id']
    try:
        detail = await app.state.backend.operation(operation_id)
    except Exception:
        raise HTTPException(503, 'Ingestion operation is unavailable') from None
    async with app.state.mutex:
        if document_id not in app.state.registry.data['documents']:
            raise HTTPException(404, 'Operation not found')
    fields = ('id', 'status', 'operation_type', 'created_at', 'updated_at', 'started_at', 'completed_at', 'retry_count', 'next_retry_at')
    output = {key: detail.get(key) for key in fields}
    progress = detail.get('progress')
    if isinstance(progress, dict):
        output['progress'] = {k: progress[k] for k in ('processed', 'total') if type(progress.get(k)) is int}
    return output


@router.get('/entities/relationships')
async def entity_relationships(request: Request, actor=Depends(require_admin)):
    app = request.app
    try:
        result = await app.state.backend.bank_memories()
    except Exception:
        raise HTTPException(503, 'Entity relationships are unavailable') from None
    async with app.state.mutex:
        documents = app.state.registry.data['documents']
        entities, relationships = {}, {}
        for memory in result.get('items', []):
            doc = documents.get(memory.get('document_id'))
            if not doc or doc['status'] != 'published':
                continue
            raw = memory.get('entities')
            if not isinstance(raw, str):
                continue
            names = sorted({name.strip() for name in raw.split(',') if name.strip() and name.strip() != 'None'})
            for name in names:
                entities[name] = entities.get(name, 0) + 1
            for index, first in enumerate(names):
                for second in names[index + 1:]:
                    pair = (first, second)
                    entry = relationships.setdefault(pair, {'source': first, 'target': second, 'count': 0, 'evidence': []})
                    entry['count'] += 1
                    if len(entry['evidence']) < 3:
                        entry['evidence'].append({'text': memory.get('text', ''), 'title': doc['title']})
        return {'entities': [{'name': name, 'count': count} for name, count in entities.items()],
                'relationships': list(relationships.values()),
                'limited': result.get('total', len(result.get('items', []))) > len(result.get('items', []))}


@router.get('/documents/{document_id}/operation')
async def operation_details(request: Request, document_id: str, actor=Depends(require_admin)):
    app = request.app
    async with app.state.mutex:
        document = record(app, document_id).copy()
        if document['status'] not in {'queued', 'processing', 'published', 'failed', 'deleting'}:
            raise HTTPException(409, 'No ingestion operation for this source')
    try:
        result = await app.state.backend.operation(document['operation_id'])
    except Exception:
        raise HTTPException(503, 'Ingestion operation is unavailable') from None
    async with app.state.mutex:
        current = record(app, document_id)
        if current['operation_id'] != document['operation_id'] or current['status'] == 'deleted':
            raise HTTPException(409, 'Source operation has changed')
    return {key: result.get(key) for key in ('status', 'operation_type', 'created_at', 'updated_at', 'started_at', 'completed_at', 'retry_count')}
