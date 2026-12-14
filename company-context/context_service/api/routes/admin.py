"""Routes for /v1/admin."""
from fastapi import APIRouter, Depends, Request

from ..dependencies import require_admin

router = APIRouter(prefix='/v1/admin')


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
