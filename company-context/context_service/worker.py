"""Durable Hindsight ingestion and cleanup transitions."""
import asyncio
import logging

from .clock import now

log = logging.getLogger(__name__)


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
