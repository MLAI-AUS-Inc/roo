"""Routes for /v1/recall."""
from fastapi import APIRouter, Depends, HTTPException, Request

from ..dependencies import require_reader
from ..schemas import Query

router = APIRouter(prefix='/v1/recall')


@router.post("")
async def recall(request: Request, payload: Query, reader=Depends(require_reader)):
    app = request.app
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
