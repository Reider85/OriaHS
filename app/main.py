"""FastAPI application factory.

P-12: real health/readiness endpoints plus Prometheus ``/metrics``. The
temporary P-00 root endpoint is gone; ``/health/*`` and ``/metrics`` are
excluded from HTTP instrumentation so probes do not pollute dashboards.

P-15: structured JSON logging (``setup_logging()``) and ``RequestIDMiddleware``
for automatic ``request_id`` / ``trace_id`` context propagation.

PS-02: ``SecurityMiddleware`` (CORS, headers, body limit), uniform error
handlers, optional API docs and token-protected ``/metrics``.
"""

import hmac
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from prometheus_fastapi_instrumentator import Instrumentator

from app import __version__
from app.api.errors import register_error_handlers
from app.api.middleware.request_id import RequestIDMiddleware
from app.api.middleware.security import SecurityMiddleware
from app.api.routes import experiments, health, index, search, users
from app.config import settings
from app.observability import metrics  # noqa: F401 - registers all Prometheus collectors
from app.observability.logging import setup_logging
from app.observability.tracing import setup_tracing
from app.reranker.service import RerankerService


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Application lifespan events (C-01: optional reranker warmup, PR-06: tracing setup)."""
    # Initialize OpenTelemetry tracing if enabled
    setup_tracing(app, settings.tracing, settings.feature_flags)

    if settings.reranker.warmup:
        logger = logging.getLogger(__name__)
        logger.info("Warming up reranker model...")
        reranker = RerankerService(config=settings.reranker)
        await reranker.warmup()
        logger.info("Reranker warmup complete.")

    yield


def create_app() -> FastAPI:
    """Build the FastAPI application (factory, never a global instance)."""
    settings.validate_prod()
    setup_logging(level=settings.observability.log_level)

    docs_url = "/docs" if settings.api_docs_enabled else None
    redoc_url = "/redoc" if settings.api_docs_enabled else None
    openapi_url = "/openapi.json" if settings.api_docs_enabled else None

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        debug=settings.debug,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
        lifespan=lifespan,
    )

    # add_middleware prepends: RequestIDMiddleware is outermost so 413/429/CORS
    # responses still carry X-Request-ID and populated request_id context.
    app.state.security_config = settings.security
    app.state.metrics_path = settings.observability.metrics_path
    app.add_middleware(
        SecurityMiddleware,
        config=settings.security,
        metrics_path=settings.observability.metrics_path,
    )
    app.add_middleware(RequestIDMiddleware)
    register_error_handlers(app)

    app.include_router(health.router)
    app.include_router(index.router)
    app.include_router(search.router)
    app.include_router(users.router)
    app.include_router(experiments.router)

    Instrumentator(excluded_handlers=["/health", settings.observability.metrics_path]).instrument(
        app
    )

    @app.get(settings.observability.metrics_path, include_in_schema=False)
    async def metrics_endpoint(request: Request) -> Response:
        """Prometheus exposition, optionally gated by METRICS_TOKEN (PS-02)."""
        expected = settings.security.metrics_token
        if expected:
            header_token = request.headers.get("x-metrics-token")
            auth_header = request.headers.get("authorization", "")
            bearer = auth_header[7:] if auth_header.lower().startswith("bearer ") else ""
            provided = header_token or bearer
            if not provided or not hmac.compare_digest(provided, expected):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Unauthorized",
                    headers={"WWW-Authenticate": "Bearer"},
                )
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()
