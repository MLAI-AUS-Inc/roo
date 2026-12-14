"""Routes for the curator portal."""
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

router = APIRouter(prefix='')
WEB_DIR = Path(__file__).resolve().parents[2] / "web"


@router.get("/")
async def portal():
    return FileResponse(WEB_DIR / "index.html")


@router.get("/portal.js")
async def javascript():
    return FileResponse(WEB_DIR / "portal.js", media_type="text/javascript")


@router.get("/portal.css")
async def stylesheet():
    return FileResponse(WEB_DIR / "portal.css", media_type="text/css")
