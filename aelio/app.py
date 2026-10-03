"""Application factory: one installed FastAPI app for API, OTLP intake and console.

    from aelio.app import create_app
    app = create_app("./out/workspace", demo=True)

Importing this module has no side effects. `create_app` opens (or creates) the
workspace, runs recovery and returns an app whose lifespan shuts services down
cleanly (jobs recorded as interrupted, connections closed, sockets released).
"""
from __future__ import annotations

import os
import secrets
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .analytics import FilterError
from .search import SearchError
from .snapshots import SnapshotError
from .api import ApiError, build_router, translate
from .canonical import PayloadError
from .families import RevisionConflict
from .ingest import Overloaded, PayloadTooLarge
from .services import Services

WEB = os.path.join(os.path.dirname(__file__), "web")
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
       "form-action 'self'")
MUTATING = ("POST", "PUT", "PATCH", "DELETE")


def _err(status, code, message, request_id, fields=None, retryable=False, headers=None):
    return JSONResponse({"error": {"code": code, "message": message, "fields": fields or {},
                                   "retryable": retryable, "request_id": request_id}},
                        status_code=status, headers=headers)


def create_app(workspace: str, demo: bool = False, latency_scale: float = 1.0,
               services: Services | None = None, job_workers: int = 2,
               kind: str = "standard", provider=None) -> FastAPI:
    svc = services or Services(workspace, demo=demo, latency_scale=latency_scale,
                               job_workers=job_workers, kind=kind, provider=provider)

    @asynccontextmanager
    async def lifespan(app):
        import asyncio
        import threading
        stop = threading.Event()

        def sweeper():
            while not stop.wait(30):
                try:
                    svc.assembler.sweep_stale()
                except Exception:  # noqa: BLE001 - background maintenance must not crash
                    pass
        th = threading.Thread(target=sweeper, daemon=True, name="aelio-sweeper")
        th.start()
        try:
            yield
        finally:
            stop.set()
            await asyncio.to_thread(svc.shutdown)

    app = FastAPI(title="Aelio", version=__version__, lifespan=lifespan,
                  openapi_url="/api/v1/openapi.json", docs_url="/api/v1/docs", redoc_url=None)
    app.state.svc = svc
    app.state.csrf = secrets.token_urlsafe(24)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        if not all(c.isalnum() or c in "-_" for c in rid) or len(rid) > 64:
            rid = uuid.uuid4().hex[:16]
        request.state.request_id = rid
        path = request.url.path
        if request.method in MUTATING and path.startswith("/api/"):
            origin = request.headers.get("origin")
            host = request.headers.get("host", "")
            if origin and origin.split("://", 1)[-1] != host:
                return _err(403, "cross_origin", "cross-origin mutation rejected", rid)
            if request.headers.get("x-aelio-csrf") != app.state.csrf:
                return _err(403, "csrf", "missing or invalid X-Aelio-CSRF token; fetch "
                                         "/api/v1/config from the console origin", rid)
        t0 = time.perf_counter()
        resp = await call_next(request)
        resp.headers["X-Request-ID"] = rid
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["X-Frame-Options"] = "DENY"
        if path.startswith("/app") or path == "/":
            resp.headers["Content-Security-Policy"] = CSP
        resp.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - t0) * 1e3:.1f}"
        return resp

    @app.exception_handler(ApiError)
    async def api_error(request: Request, e: ApiError):
        return _err(e.status, e.code, e.message, request.state.request_id, e.fields, e.retryable)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, e: RequestValidationError):
        fields = {".".join(str(x) for x in err["loc"][1:]) or "body": err["msg"]
                  for err in e.errors()}
        return _err(422, "invalid_input", "request validation failed", request.state.request_id,
                    fields)

    async def domain_error(request: Request, e: Exception):
        ae = translate(e)
        return _err(ae.status, ae.code, ae.message, request.state.request_id, ae.fields,
                    ae.retryable)

    for exc in (KeyError, ValueError, LookupError, PermissionError, FileExistsError,
                FilterError, RevisionConflict, SnapshotError, SearchError):
        app.add_exception_handler(exc, domain_error)

    @app.exception_handler(Exception)
    async def any_error(request: Request, e: Exception):
        try:
            ae = translate(e)
        except Exception:  # noqa: BLE001 - unknown errors become a sanitized 500
            return _err(500, "internal", f"internal error ({type(e).__name__}); see server log "
                        f"with request id", request.state.request_id, retryable=True)
        return _err(ae.status, ae.code, ae.message, request.state.request_id, ae.fields,
                    ae.retryable)

    app.include_router(build_router(svc))

    async def intake(request: Request, signal: str):
        rid = request.state.request_id
        if svc.catalog.setting("intake.require_token", False):
            auth = request.headers.get("authorization", "")
            if auth != f"Bearer {svc.catalog.setting('intake.token')}":
                return _err(401, "unauthorized", "intake token required", rid)
        clen = request.headers.get("content-length")
        if clen and clen.isdigit() and int(clen) > svc.ingestor.max_body:
            return _err(413, "payload_too_large", "body exceeds the intake limit", rid)
        body = await request.body()
        import asyncio
        try:
            res = await asyncio.to_thread(svc.ingestor.accept, body,
                                          request.headers.get("content-type", ""), signal)
        except PayloadTooLarge as e:
            return _err(413, "payload_too_large", str(e), rid)
        except Overloaded as e:
            return _err(503, "overloaded", str(e), rid, retryable=True,
                        headers={"Retry-After": "1"})
        except PayloadError as e:
            code = 415 if "content type" in str(e) else 400
            return _err(code, "invalid_payload", str(e), rid)
        return JSONResponse({"partialSuccess": {}, "aelio": {
            "batch_key": res["batch_key"], "status": res["status"],
            "duplicate": res.get("duplicate", False)}})

    @app.post("/v1/traces")
    async def v1_traces(request: Request):
        return await intake(request, "traces")

    @app.post("/v1/logs")
    async def v1_logs(request: Request):
        return await intake(request, "logs")

    @app.post("/v1/metrics")
    async def v1_metrics(request: Request):
        return await intake(request, "metrics")

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "version": __version__}

    @app.get("/readyz")
    def readyz():
        d = svc.diagnostics()
        return JSONResponse({"status": "degraded" if d["failed_batches"] else "ready",
                             "schema_version": d["schema_version"], "revision": d["revision"],
                             "active_jobs": d["active_jobs"], "ingest_lag_ms": d["ingest_lag_ms"],
                             "failed_batches": d["failed_batches"]})

    @app.get("/")
    def root():
        return RedirectResponse("/app/overview", status_code=307)

    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.get("/app")
    @app.get("/app/{path:path}")
    def shell(path: str = ""):
        return FileResponse(os.path.join(WEB, "index.html"),
                            headers={"Cache-Control": "no-store"})

    return app
