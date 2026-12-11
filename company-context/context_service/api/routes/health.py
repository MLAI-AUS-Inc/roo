"""Routes for /health."""
import os

from fastapi import APIRouter, HTTPException, Request

router = APIRouter(prefix='/health')


@router.get("/live")
async def live():
    return {"status": "ok"}


@router.get("/ready")
async def ready(request: Request):
    app = request.app
    if app.state.worker.done():
        raise HTTPException(503, "Context worker unavailable")
    # Readiness must not create a bank/schema. An empty existing bank is valid.
    try:
        await app.state.backend.request("GET", "/stats")
    except Exception:
        raise HTTPException(503, "Hindsight public bank not ready") from None
    return {"status": "ok", "visibility": "public", "release": os.environ.get("CONTEXT_RELEASE_SHA", "development")}
