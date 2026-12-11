"""Admin-authored public knowledge, durable ingestion and public evidence reads."""
import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from .hindsight import Hindsight
from .storage import Registry

log = logging.getLogger(__name__)


def now():
    return datetime.now(timezone.utc).isoformat()


class DocumentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    replaces: UUID | None = None
    title: str = Field(min_length=1, max_length=180)
    content: str = Field(min_length=1, max_length=24000)


class Publication(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_public: bool


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=2000)


def create_app(directory=None, backend=None, admin_tokens=None):
    @asynccontextmanager
    async def lifespan(app):
        tokens = admin_tokens if admin_tokens is not None else json.loads(os.environ.get("CONTEXT_ADMIN_TOKENS", "{}"))
        if (not isinstance(tokens, dict) or not tokens or
                any(not isinstance(name, str) or not name or not isinstance(token, str) or len(token) < 32
                    for name, token in tokens.items()) or len(set(tokens.values())) != len(tokens)):
            raise RuntimeError("Configure distinct named admin tokens of at least 32 characters")
        app.state.tokens = tokens
        app.state.registry = Registry(Path(directory or os.environ.get("CONTEXT_DATA_DIR", "/data")))
        app.state.mutex = asyncio.Lock()
        app.state.backend = backend or Hindsight(
            os.environ.get("HINDSIGHT_URL", "http://hindsight:8888"),
            os.environ.get("HINDSIGHT_BANK_ID", "mlai-public-context"),
            os.environ.get("HINDSIGHT_API_KEY", ""),
        )
        task = asyncio.create_task(worker(app))
        app.state.worker = task
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await app.state.backend.close()
            app.state.registry.close()

    app = FastAPI(title="MLAI Company Context", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def boundaries(request: Request, call_next):
        # Bound JSON before parsing; no multipart parser or remote URL fetch.
        if request.method in {"POST", "PUT", "PATCH"}:
            body = bytearray()
            async for part in request.stream():
                body.extend(part)
                if len(body) > 120000:
                    from fastapi.responses import JSONResponse
                    return JSONResponse({"detail": "Upload too large"}, status_code=413)
            request._body = bytes(body)
        response = await call_next(request)
        response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
                                 "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'"})
        return response

    async def admin(authorization: str = Header(default="")):
        supplied = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
        for name, token in app.state.tokens.items():
            if hmac.compare_digest(supplied.encode(), token.encode()):
                return name
        raise HTTPException(401, "Admin authentication required", headers={"WWW-Authenticate": "Bearer"})

    def record(document_id):
        try:
            key = str(UUID(document_id))
        except ValueError:
            raise HTTPException(404, "Document not found") from None
        document = app.state.registry.data["documents"].get(key)
        if document is None:
            raise HTTPException(404, "Document not found")
        return document

    def audit(actor, action, document):
        app.state.registry.data["audit"].append({"at": now(), "actor": actor, "action": action, "document_id": document["id"]})
        document["updated_at"] = now()
        app.state.registry.save()

    @app.get("/health/live")
    async def live():
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready():
        if app.state.worker.done():
            raise HTTPException(503, "Context worker unavailable")
        # Readiness must not create a bank/schema. An empty existing bank is valid.
        try:
            await app.state.backend.request("GET", "/stats")
        except Exception:
            raise HTTPException(503, "Hindsight public bank not ready") from None
        return {"status": "ok", "visibility": "public", "release": os.environ.get("CONTEXT_RELEASE_SHA", "development")}

    @app.get("/")
    async def portal():
        return FileResponse(Path(__file__).with_name("web") / "index.html")

    @app.get("/portal.js")
    async def javascript():
        return FileResponse(Path(__file__).with_name("web") / "portal.js", media_type="text/javascript")

    @app.get("/portal.css")
    async def stylesheet():
        return FileResponse(Path(__file__).with_name("web") / "portal.css", media_type="text/css")

    @app.get("/v1/documents")
    async def public_documents():
        async with app.state.mutex:
            return {"items": [{k: d[k] for k in ("id", "title", "content", "updated_at")}
                              for d in app.state.registry.data["documents"].values() if d["status"] == "published"]}

    @app.get("/v1/admin/documents")
    async def documents(actor=Depends(admin)):
        async with app.state.mutex:
            return {"items": list(app.state.registry.data["documents"].values()), "actor": actor}

    @app.get("/v1/admin/audit")
    async def activity(actor=Depends(admin)):
        async with app.state.mutex:
            return {"items": app.state.registry.data["audit"][-200:]}

    @app.post("/v1/documents", status_code=201)
    async def add(payload: DocumentInput, actor=Depends(admin), idempotency_key: str = Header(min_length=8, max_length=128)):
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
            if payload.replaces and record(str(payload.replaces))["status"] != "published":
                raise HTTPException(409, "Replacement source must be published")
            document = {**payload.model_dump(mode="json"), "id": str(uuid4()), "operation_id": str(uuid4()),
                        "status": "draft", "created_at": now(), "updated_at": now(), "created_by": actor,
                        "attempts": 0, "error": None, "memory_count": None,
                        "idempotency_key": digest, "fingerprint": fingerprint}
            app.state.registry.data["documents"][document["id"]] = document
            audit(actor, "created", document)
            return document

    @app.post("/v1/documents/{document_id}/publish", status_code=202)
    async def publish(document_id: str, payload: Publication, actor=Depends(admin)):
        if not payload.confirm_public:
            raise HTTPException(422, "Explicit public publication confirmation required")
        async with app.state.mutex:
            document = record(document_id)
            if document["status"] not in {"draft", "failed"}:
                raise HTTPException(409, "Only a draft or failed document can be published")
            if document["status"] == "failed" and document["error"] in {"ingestion_failed", "no_memories"}:
                document["operation_id"] = str(uuid4())
            if document.get("replaces") and record(document["replaces"])["status"] != "published":
                raise HTTPException(409, "Replacement source is no longer published")
            document.update(status="queued", attempts=0, error=None)
            audit(actor, "publication_requested", document)
            return document

    @app.delete("/v1/documents/{document_id}", status_code=202)
    async def delete(document_id: str, actor=Depends(admin)):
        async with app.state.mutex:
            document = record(document_id)
            if document["status"] != "deleted":
                document.update(status="deleting", content="", title="", error=None)
                audit(actor, "deletion_requested", document)
            return {"id": document["id"], "status": document["status"]}

    @app.post("/v1/recall")
    async def recall(payload: Query):
        async with app.state.mutex:
            active = {d["id"] for d in app.state.registry.data["documents"].values() if d["status"] == "published"}
        if not active:
            return {"evidence": []}
        try:
            result = await app.state.backend.recall(payload.query, sorted(active))
        except Exception:
            raise HTTPException(503, "Company Context retrieval unavailable") from None
        # Recheck after the remote call: a deletion racing recall must win. Only
        # single-document facts are eligible; observations can mix source lineage.
        async with app.state.mutex:
            evidence = {}
            for fact in result.get("results", []):
                document_id = fact.get("document_id")
                document = app.state.registry.data["documents"].get(document_id)
                if document and document["status"] == "published" and fact.get("type") in {"world", "experience"}:
                    evidence[document_id] = {"id": document_id, "title": document["title"], "text": document["content"]}
                if len(evidence) >= 4:
                    break
            return {"evidence": list(evidence.values())}

    return app


async def process_once(app):
    """One durable job transition. Network work never holds the mutation mutex."""
    async with app.state.mutex:
        document = next((d.copy() for d in app.state.registry.data["documents"].values()
                         if d["status"] in {"queued", "processing", "deleting"}), None)
    if document is None:
        return
    backend = app.state.backend
    try:
        if document["status"] == "deleting":
            # A retain submitted before deletion must finish before physical cleanup.
            if document["attempts"]:
                operation = await backend.operation(document["operation_id"])
                if operation["status"] not in {"completed", "failed", "cancelled", "not_found"}:
                    return
            await backend.delete(document["id"])
            status, count = "deleted", None
        else:
            if document["status"] == "queued":
                async with app.state.mutex:
                    current = app.state.registry.data["documents"][document["id"]]
                    if current["status"] == "deleting":
                        return
                    current.update(status="processing", attempts=current["attempts"] + 1)
                    app.state.registry.save()
                await backend.retain(document)
            operation = await backend.operation(document["operation_id"])
            if operation["status"] in {"pending", "processing", "running"}:
                return
            if operation["status"] in {"failed", "cancelled"}:
                async with app.state.mutex:
                    current = app.state.registry.data["documents"][document["id"]]
                    if current["status"] != "deleting":
                        current.update(status="failed", error="ingestion_failed")
                        app.state.registry.save()
                return
            if operation["status"] != "completed":
                raise ValueError("ingestion_failed")
            indexed = await backend.document(document["id"])
            count = indexed["memory_unit_count"]
            status = "published" if count > 0 else "failed"
        async with app.state.mutex:
            current = app.state.registry.data["documents"][document["id"]]
            if current["status"] == "deleting" and status != "deleted":
                return
            if status == "published" and current.get("replaces"):
                previous = app.state.registry.data["documents"].get(current["replaces"])
                if previous is None or previous["status"] != "published":
                    current.update(status="deleting", content="", title="", error="replacement_conflict")
                    app.state.registry.save()
                    return
                previous.update(status="deleting", content="", title="", updated_at=now())
            app.state.registry.data["audit"].append({"at": now(), "actor": "worker", "action": status, "document_id": current["id"]})
            current.update(status=status, memory_count=count, error="no_memories" if count == 0 else None, updated_at=now())
            app.state.registry.save()
    except Exception:
        # No provider bodies, source text or credentials in errors/audit/logs.
        log.warning("CONTEXT_JOB_FAILED")
        async with app.state.mutex:
            current = app.state.registry.data["documents"][document["id"]]
            current["error"] = "upstream_unavailable"
            if current["status"] != "deleting":
                current["attempts"] += 1
                current["status"] = "queued" if current["attempts"] < 3 else "failed"
            app.state.registry.save()


async def worker(app):
    while True:
        await asyncio.sleep(5)
        await process_once(app)


app = create_app()
