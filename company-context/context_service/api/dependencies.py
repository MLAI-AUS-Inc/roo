"""Shared request authorization and registry helpers."""
import hmac
from uuid import UUID

from fastapi import Header, HTTPException, Request

from ..clock import now


async def require_admin(request: Request, authorization: str = Header(default="")):
    app = request.app
    supplied = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
    for name, token in app.state.tokens.items():
        if hmac.compare_digest(supplied.encode(), token.encode()):
            return name
    raise HTTPException(401, "Admin authentication required", headers={"WWW-Authenticate": "Bearer"})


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
