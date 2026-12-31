"""Routes for /v1/documents."""
import hashlib
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from ...clock import now
from ..dependencies import audit, record, require_admin, require_publisher, require_reader
from ..schemas import DocumentInput, Publication

router = APIRouter(prefix='/v1/documents')


@router.get("")
async def public_documents(request: Request, reader=Depends(require_reader)):
    app = request.app
    async with app.state.mutex:
        return {"items": [{k: d[k] for k in ("id", "title", "content", "updated_at")}
                          for d in app.state.registry.data["documents"].values() if d["status"] == "published"]}


@router.post("", status_code=201)
async def add(request: Request, payload: DocumentInput, actor=Depends(require_publisher), idempotency_key: str = Header(min_length=8, max_length=128)):
    app = request.app
    digest = hashlib.sha256(idempotency_key.encode()).hexdigest()
    fingerprint = hashlib.sha256(payload.model_dump_json().encode()).hexdigest()
    async with app.state.mutex:
        values = app.state.registry.data["documents"].values()
        existing = next((d for d in values if d["idempotency_key"] == digest), None)
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise HTTPException(409, "Idempotency key was used with different content")
            return existing
        if len(app.state.registry.data["documents"]) >= 2000:
            raise HTTPException(409, "Initial corpus capacity reached")
        if payload.replaces and record(app, str(payload.replaces))["status"] != "published":
            raise HTTPException(409, "Replacement source must be published")
        document = {**payload.model_dump(mode="json"), "id": str(uuid4()), "operation_id": str(uuid4()),
                    "status": "draft", "created_at": now(), "updated_at": now(), "created_by": actor,
                    "attempts": 0, "error": None, "memory_count": None,
                    "idempotency_key": digest, "fingerprint": fingerprint}
        app.state.registry.data["documents"][document["id"]] = document
        audit(app, actor, "created", document)
        return document


@router.post("/{document_id}/publish", status_code=202)
async def publish(request: Request, document_id: str, payload: Publication, actor=Depends(require_publisher)):
    app = request.app
    if not payload.confirm_public:
        raise HTTPException(422, "Explicit public publication confirmation required")
    async with app.state.mutex:
        document = record(app, document_id)
        if document["status"] not in {"draft", "failed"}:
            raise HTTPException(409, "Only a draft or failed document can be published")
        if document["status"] == "failed" and document["error"] in {"ingestion_failed", "no_memories"}:
            document["operation_id"] = str(uuid4())
        if document.get("replaces") and record(app, document["replaces"])["status"] != "published":
            raise HTTPException(409, "Replacement source is no longer published")
        document.update(status="queued", attempts=0, error=None)
        audit(app, actor, "publication_requested", document)
        return document


@router.delete("/{document_id}", status_code=202)
async def delete(request: Request, document_id: str, actor=Depends(require_admin)):
    app = request.app
    async with app.state.mutex:
        document = record(app, document_id)
        if document["status"] != "deleted":
            document.update(status="deleting", content="", title="", error=None)
            audit(app, actor, "deletion_requested", document)
        return {"id": document["id"], "status": document["status"]}
