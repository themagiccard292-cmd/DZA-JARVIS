"""PUBLIC app: the only thing a tunnel should expose. Routes: /bridge/v1/* and /alexa. Nothing else.

There is deliberately no route here that executes commands, reads files or changes settings.
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..bridge.api import make_router
from ..util import parse_num

MAX_BODY = 64 * 1024


def create_public_app(core, *, alexa=None) -> FastAPI:
    app = FastAPI(title="JARVIS public gateway", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def limits(request: Request, call_next):
        cl = request.headers.get("content-length")
        if cl and (parse_num(cl) or 0) > MAX_BODY:
            return JSONResponse({"error": "body too large"}, status_code=413)
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    app.include_router(make_router(core))
    if alexa is not None:
        alexa.mount(app)

    @app.get("/healthz")
    def health():
        return {"ok": True}
    return app
