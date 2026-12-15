"""Routes for the curator portal."""
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

router = APIRouter(prefix='')
FRONTEND_DIR = Path(__file__).resolve().parents[3] / "frontend" / "out"


@router.get("/")
async def portal():
    return FileResponse(FRONTEND_DIR / "index.html")
