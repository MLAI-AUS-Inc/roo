"""FastAPI composition root and Company Context service lifecycle."""
import asyncio
from contextlib import asynccontextmanager, suppress
import os
import base64
import hashlib
import re
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from ..hindsight import Hindsight
from ..storage import Registry
from ..worker import worker
from .authentication import BackendLogin
from .routes import admin, auth, documents, health, portal, recall


def create_app(directory=None, backend=None, authentication=None):
    index = Path(__file__).resolve().parents[2] / 'frontend' / 'out' / 'index.html'
    @asynccontextmanager
    async def lifespan(app):
        app.state.authentication = authentication or BackendLogin(
            os.environ.get("CONTEXT_AUTH_BACKEND_URL", ""),
            os.environ.get("CONTEXT_PUBLIC_URL", ""),
            os.environ.get("CONTEXT_AUTH_CLIENT_ID", "company-context"),
            browser_backend_url=os.environ.get("CONTEXT_AUTH_BROWSER_URL") or None,
            audience=os.environ.get("CONTEXT_AUTH_AUDIENCE") or None,
        )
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
            await app.state.authentication.close()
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
        inline_scripts = re.findall(rb'<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>', index.read_bytes(), re.S) if index.exists() else []
        script_hashes = ' '.join("'sha256-" + base64.b64encode(hashlib.sha256(script).digest()).decode() + "'" for script in inline_scripts)
        response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY",
                                 "Content-Security-Policy": f"default-src 'self'; script-src 'self' {script_hashes}; style-src 'self'; frame-ancestors 'none'"})
        return response

    app.include_router(auth.router)
    app.include_router(health.router)
    app.include_router(portal.router)
    app.include_router(documents.router)
    app.include_router(admin.router)
    app.include_router(recall.router)
    app.mount('/_next', StaticFiles(directory=index.parent / '_next', check_dir=False), name='frontend-assets')
    return app


app = create_app()
