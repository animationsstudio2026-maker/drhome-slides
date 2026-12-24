"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import OperationalError

from app import __version__
from app.agent import mcp_server
from app.api.routes import (
    accounts,
    analytics,
    audit,
    auth,
    automation,
    health,
    imports,
    media,
    oauth_provider,
    posts,
    schedule,
    system,
    tokens,
    workspaces,
)
from app.core.config import get_settings
from app.core.errors import install_error_handlers
from app.core.ids import uuid7
from app.core.logging import configure_logging, get_logger
from app.core.ratelimit import RateLimiter
from app.core.redis_client import get_redis
from app.db.session import get_sessionmaker
from app.services.bootstrap import bootstrap_from_env

log = get_logger(__name__)
API_PREFIX = "/api/v1"


def _make_limiter() -> RateLimiter:
    try:
        client = get_redis()
        client.ping()
        return RateLimiter(client)
    except Exception:
        log.warning("ratelimit.memory_fallback")
        return RateLimiter(None)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    s = get_settings()
    if s.sentry_dsn:
        try:
            import sentry_sdk

            sentry_sdk.init(dsn=s.sentry_dsn, environment=s.app_env, traces_sample_rate=0.0)
        except ImportError:
            log.warning("sentry.not_installed")
    try:
        with get_sessionmaker()() as db:
            bootstrap_from_env(db)
    except OperationalError as exc:
        log.warning("bootstrap.skipped", error=str(exc.orig))
    mcp = getattr(app.state, "mcp", None)
    if mcp is None:
        yield
        return
    async with mcp.session_manager.run():
        yield


def create_app(*, limiter: RateLimiter | None = None) -> FastAPI:
    s = get_settings()
    configure_logging(s.log_level, s.log_json)
    app = FastAPI(
        title="PostPilot API",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.state.limiter = limiter or _make_limiter()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=[
            "content-type",
            "x-csrf-token",
            "x-workspace-id",
            "authorization",
            "idempotency-key",
            "if-match",
        ],
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        rid = request.headers.get("x-request-id") or uuid7().hex
        request.state.request_id = rid
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=rid, path=request.url.path)
        response = await call_next(request)
        response.headers["X-Request-Id"] = rid
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response

    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(oauth_provider.public)
    for r in (
        auth.router,
        workspaces.router,
        tokens.router,
        audit.router,
        system.router,
        accounts.router,
        media.router,
        posts.router,
        schedule.router,
        imports.router,
        analytics.router,
        automation.router,
        oauth_provider.api,
    ):
        app.include_router(r, prefix=API_PREFIX)
    app.state.mcp = mcp_server.mount(app)
    return app


app = create_app()
