"""Durable Hindsight ingestion and cleanup transitions."""
import asyncio
import logging

from .clock import now

log = logging.getLogger(__name__)
MAX_ACTIVE_INGESTIONS = 4


async def process_document(app, document):
    """Advance one document; return whether its ingestion is still active."""
    backend = app.state.backend
    try:
        if document["status"] == "deleting":
            # A retain submitted before deletion must finish before physical cleanup.
            if document["attempts"]:
                operation = await backend.operation(document["operation_id"])
                if operation["status"] not in {"completed", "failed", "cancelled", "not_found"}:
                    return True
            await backend.delete(document["id"])
            status, count = "deleted", None
        else:
            if document["status"] == "queued":
                async with app.state.mutex:
                    current = app.state.registry.data["documents"][document["id"]]
                    if current["status"] != "queued":
                        return False
                    current.update(status="processing", attempts=current["attempts"] + 1)
                    app.state.registry.save()
                await backend.retain(document)
            operation = await backend.operation(document["operation_id"])
            if operation["status"] in {"pending", "processing", "running"}:
                return True
            if operation["status"] in {"failed", "cancelled"}:
                async with app.state.mutex:
                    current = app.state.registry.data["documents"][document["id"]]
                    if current["status"] != "deleting":
                        current.update(status="failed", error="ingestion_failed")
                        app.state.registry.save()
                return False
            if operation["status"] != "completed":
                raise ValueError("ingestion_failed")
            indexed = await backend.document(document["id"])
            count = indexed["memory_unit_count"]
            status = "published" if count > 0 else "failed"
        async with app.state.mutex:
            current = app.state.registry.data["documents"][document["id"]]
            if current["status"] == "deleting" and status != "deleted":
                return False
            if status == "published" and current.get("replaces"):
                previous = app.state.registry.data["documents"].get(current["replaces"])
                if previous is None or previous["status"] != "published":
                    current.update(status="deleting", content="", title="", error="replacement_conflict")
                    app.state.registry.save()
                    return False
                previous.update(status="deleting", content="", title="", updated_at=now())
            app.state.registry.data["audit"].append({"at": now(), "actor": "worker", "action": status, "document_id": current["id"]})
            current.update(status=status, memory_count=count, error="no_memories" if count == 0 else None, updated_at=now())
            app.state.registry.save()
        return False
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
        # A lost acknowledgement may mean Hindsight accepted the operation.
        # Reserve its slot until the next pass can retry the same operation ID.
        return current["status"] in {"queued", "deleting"}


async def process_once(app):
    """Poll existing jobs, clean up deletions, then fill four ingestion slots."""
    async with app.state.mutex:
        documents = [d.copy() for d in app.state.registry.data["documents"].values()]
    active = 0
    for status in ("processing", "deleting"):
        for document in documents:
            if document["status"] == status:
                active += await process_document(app, document)
    for document in documents:
        if document["status"] == "queued" and active < MAX_ACTIVE_INGESTIONS:
            active += await process_document(app, document)


async def worker(app):
    while True:
        await asyncio.sleep(5)
        await process_once(app)
