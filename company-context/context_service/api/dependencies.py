"""Shared request authorization and registry helpers."""
from uuid import UUID

from fastapi import HTTPException, Request

from ..clock import now


async def require_admin(request: Request):
    user = await request.app.state.authentication.authorize(request)
    return "mlai:" + user["id"]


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
