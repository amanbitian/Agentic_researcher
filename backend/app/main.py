"""FastAPI application. All /api/v1 routes need the local token; the built UI is served beside them."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse

from app.api.v1 import runs, system, workspace
from app.config.settings import REPO_ROOT
from app.experiments.service import ExperimentError
from app.ingest.library import ImportRefused
from app.observability.events import log
from app.orchestration.runs import StateError
from app.security import auth
from app.services import Services

DIST = REPO_ROOT / "frontend" / "dist"
MAX_BODY = 25_000_000
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def error(status: int, kind: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"type": kind, "message": message}}, status_code=status)


def create_app(services: Services | None = None, *, token: str | None = None) -> FastAPI:
    svc = services or Services()
    protected = auth.token_required(svc.settings)
    token = (token or auth.load_token(svc.settings.data_path)) if protected else ""
    limiter = auth.RateLimiter()
    app = FastAPI(title="Agentic Researcher", version="0.1.0", docs_url=None, redoc_url=None, openapi_url="/api/v1/openapi.json")
    app.state.services, app.state.token = svc, token

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.headers.get("host", "")
        if not auth.host_allowed(host, svc.settings):
            return error(400, "bad_host", "unrecognised Host header")
        if not auth.origin_allowed(request.headers.get("origin", ""), host, svc.settings):
            return error(403, "bad_origin", "cross-origin requests are not allowed")
        if not limiter.allow(request.client.host if request.client else "local"):
            return error(429, "rate_limited", "too many requests")
        path = request.url.path
        if protected and path.startswith("/api/") and not auth.token_matches(request.headers.get("authorization", ""), token):
            return error(401, "unauthorized", "missing or wrong access token")
        length = request.headers.get("content-length", "")
        if request.method in ("POST", "PUT", "PATCH"):
            if not length.isdigit() and request.headers.get("transfer-encoding"):
                return error(411, "length_required", "Content-Length is required")
            if length.isdigit() and int(length) > MAX_BODY:
                return error(413, "too_large", "request body is too large")
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(_, exc):
        first = exc.errors()[0]
        return error(422, "validation", f"{'.'.join(str(p) for p in first['loc'][1:])}: {first['msg']}")

    for kind, status, name in ((StateError, 409, "state"), (ImportRefused, 403, "import_refused"),
                               (ExperimentError, 409, "experiment"), (ValueError, 422, "invalid")):
        def handler(_, exc, status=status, name=name):
            return error(status, name, str(exc))

        app.add_exception_handler(kind, handler)

    from starlette.exceptions import HTTPException as StarletteHTTPException

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_, exc):
        return error(exc.status_code, "http", str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected(_, exc):
        log.exception("unhandled API error")
        return error(500, "internal", "unexpected error; see the service log")

    for router in (runs.router, workspace.router, system.router):
        app.include_router(router, prefix="/api/v1")

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "service": "agentic-researcher", "fixture_mode": svc.settings.fixture_mode}

    @app.get("/{path:path}")
    def ui(path: str):
        if path.startswith("api/"):
            return error(404, "not_found", "no such endpoint")
        if not DIST.is_dir():
            return error(404, "ui_not_built", "build the UI with: npm --prefix frontend run build")
        target = (DIST / path).resolve()
        if path and target.is_relative_to(DIST.resolve()) and target.is_file():
            return FileResponse(target)
        return FileResponse(Path(DIST) / "index.html")

    return app
