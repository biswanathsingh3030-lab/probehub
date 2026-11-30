"""Paste portal: a separate, open web UI app that accepts pasted content and stores it.

Runs as its own process (`python -m hub.portal`) so the public ingest API in `hub.main`
stays untouched. The portal is open by design and ignores HUB_API_TOKEN; only the
request-size limit applies.
"""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

import uvicorn
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from hub.config import load_settings
from hub.db import PostgresStore
from hub.guard import Guard
from hub.paste import classify
from hub.schemas import IngestResult

PAGE_PATH = Path(__file__).parent / "static" / "index.html"
PORTAL_PROBE_ID = "web-ui"


def create_portal_app(store=None, max_body_bytes: int | None = None) -> FastAPI:
    """Build the portal app. `store` and `max_body_bytes` can be injected (used by tests);
    otherwise they come from settings, which are only loaded when needed."""
    if max_body_bytes is None:
        max_body_bytes = load_settings().max_body_bytes

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        own_store = store is None
        app.state.store = store or PostgresStore(load_settings().database_url)
        if own_store:
            app.state.store.open()
        yield
        if own_store:
            app.state.store.close()

    app = FastAPI(title="ProbeHub Paste Portal", version="0.1.0", lifespan=lifespan)

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        limit = str(max_body_bytes)
        html = PAGE_PATH.read_text(encoding="utf-8").replace("__MAX_BYTES__", limit)
        return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})

    @app.get("/health")
    def health(request: Request):
        if request.app.state.store.ping():
            return {"status": "ok", "db": "ok"}
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "degraded", "db": "unreachable"},
        )

    @app.post(
        "/api/v1/paste",
        response_model=IngestResult,
        status_code=status.HTTP_201_CREATED,
    )
    async def paste(request: Request) -> IngestResult:
        body = await request.body()
        if not body:
            raise HTTPException(status_code=422, detail="empty body")
        mime = request.headers.get("content-type", "")
        raw_name = request.headers.get("x-filename")
        filename = unquote(raw_name) if raw_name is not None else None
        category, payload, content = classify(body, mime, filename)
        row_id, received_at = await run_in_threadpool(
            request.app.state.store.insert,
            PORTAL_PROBE_ID,
            category,
            datetime.now(timezone.utc),
            payload,
            content,
        )
        return IngestResult(id=row_id, received_at=received_at)

    app.add_middleware(Guard, token="", max_body_bytes=max_body_bytes)
    return app


def main() -> None:
    settings = load_settings()
    uvicorn.run(
        "hub.portal:create_portal_app",
        factory=True,
        host=settings.portal_host,
        port=settings.portal_port,
    )


if __name__ == "__main__":
    main()
