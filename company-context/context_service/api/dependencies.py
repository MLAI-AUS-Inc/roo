"""Shared request authorization and registry helpers."""
from uuid import UUID
import os
import secrets

from fastapi import HTTPException, Request

from ..clock import now


async def require_admin(request: Request):
    user = await request.app.state.authentication.authorize(request)
    return "mlai:" + user["id"]


async def require_publisher(request: Request):
    """Allow the dedicated ingestion credential to create and publish only."""
    configured = os.environ.get('CONTEXT_INGEST_API_KEY', '')
    read_key = os.environ.get('CONTEXT_READ_API_KEY', '')
    scheme, separator, candidate = request.headers.get('Authorization', '').partition(' ')
    if (len(configured) >= 32 and configured != read_key and separator
            and scheme.lower() == 'bearer'
            and secrets.compare_digest(candidate.encode(), configured.encode())):
        return 'service:ingestion'
    return await require_admin(request)


async def require_reader(request: Request):
    """Accept the dedicated read-only service key or an authorized admin."""
    configured = os.environ.get('CONTEXT_READ_API_KEY', '')
    header = request.headers.get('Authorization', '')
    scheme, separator, candidate = header.partition(' ')
    if (configured and len(configured) >= 32 and separator and scheme.lower() == 'bearer'
            and secrets.compare_digest(candidate.encode(), configured.encode())):
        return 'service:reader'
    return await require_admin(request)


def record(app, document_id):
    try:
        key = str(UUID(document_id))
    except ValueError:
        raise HTTPException(404, "Document not found") from None
    document = app.state.registry.data["documents"].get(key)
    if document is None:
        raise HTTPException(404, "Document not found")
    return document


def audit(app, actor, action, document):
    app.state.registry.data["audit"].append({"at": now(), "actor": actor, "action": action, "document_id": document["id"]})
    document["updated_at"] = now()
    app.state.registry.save()
