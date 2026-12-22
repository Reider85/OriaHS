"""Unit tests for uniform error handling and exception sanitization (PS-02).

Covers 500/404/422/504 responses, ``request_id`` propagation, logging without
leaking exception text to clients, and removal of ``{exc}`` from route details.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from app.api.auth import AuthContext, get_auth_context
from app.api.deps import (
    get_ab_testing_service,
    get_circuit_breaker,
    get_personalization_service,
    get_reranker_service,
    get_shadow_traffic_service,
    get_speculative_reranker,
)
from app.api.errors import register_error_handlers
from app.api.middleware.request_id import RequestIDMiddleware
from app.api.middleware.security import get_rate_limiter
from app.api.routes import search as search_route
from app.config import SecurityConfig
from app.db.session import get_session
from app.main import create_app
from app.services.rate_limiter import RedisTokenBucketLimiter

_SECRET = "postgresql://user:SuperSecretPassword@db.internal:5432/orlahs"
_AUTH = AuthContext(tenant_id=uuid4(), role="tenant", key_id=uuid4())


class _Payload(BaseModel):
    count: int


def _minimal_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIDMiddleware)
    register_error_handlers(app)

    @app.get("/boom")
    async def boom() -> dict[str, str]:
        raise RuntimeError(f"query failed: {_SECRET} at C:\\internal\\secret.py")

    @app.get("/missing")
    async def missing() -> dict[str, str]:
        raise HTTPException(status_code=404, detail="Document not found")

    @app.get("/timeout")
    async def timeout() -> dict[str, str]:
        raise HTTPException(status_code=504, detail="Search timeout", headers={"Retry-After": "1"})

    @app.post("/validate")
    async def validate(payload: _Payload) -> dict[str, int]:
        return {"count": payload.count}

    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    )


def _wire_app() -> FastAPI:
    """Create the real app with all external dependencies stubbed out."""
    app = create_app()
    config = SecurityConfig(rate_limit_enabled=True, rate_limit_burst=100)

    class _FakeRedis:
        async def eval(
            self, script: str, numkeys: int, key: str, burst: int, rps: float, now_ms: int, ttl: int
        ) -> list[int]:
            return [1, burst - 1, now_ms + 1000, 0]

    app.dependency_overrides[get_auth_context] = lambda: _AUTH
    app.dependency_overrides[get_rate_limiter] = lambda: RedisTokenBucketLimiter(
        _FakeRedis(),
        config,  # type: ignore[arg-type]
    )
    app.dependency_overrides[get_reranker_service] = lambda: object()
    app.dependency_overrides[get_circuit_breaker] = lambda: object()
    app.dependency_overrides[get_speculative_reranker] = lambda: object()
    app.dependency_overrides[get_personalization_service] = lambda: object()
    app.dependency_overrides[get_ab_testing_service] = lambda: object()
    app.dependency_overrides[get_shadow_traffic_service] = lambda: type(
        "ShadowStub", (), {"orchestrator": None}
    )()

    async def _get_session() -> Any:
        yield object()

    app.dependency_overrides[get_session] = _get_session
    return app


class TestUniformHandlers:
    async def test_unexpected_exception_returns_sanitized_500(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.ERROR):
            async with _client(_minimal_app()) as client:
                resp = await client.get("/boom")
        body = resp.json()
        assert resp.status_code == 500
        assert body["detail"] == "Internal server error"
        assert body["request_id"] == resp.headers["x-request-id"]
        assert body["request_id"]
        assert _SECRET not in resp.text
        assert "secret.py" not in resp.text
        assert "Traceback" not in resp.text
        # Exception and request_id are present in server logs.
        assert _SECRET in caplog.text
        assert body["request_id"] in caplog.text

    async def test_http_exception_preserves_status_detail_and_headers(self) -> None:
        async with _client(_minimal_app()) as client:
            not_found = await client.get("/missing")
            timeout = await client.get("/timeout")
            unknown = await client.get("/does-not-exist")
        assert not_found.status_code == 404
        assert not_found.json()["detail"] == "Document not found"
        assert not_found.json()["request_id"] == not_found.headers["x-request-id"]
        assert timeout.status_code == 504
        assert timeout.json()["detail"] == "Search timeout"
        assert timeout.headers["retry-after"] == "1"
        assert unknown.status_code == 404
        assert "request_id" in unknown.json()

    async def test_validation_error_is_sanitized_422(self) -> None:
        async with _client(_minimal_app()) as client:
            resp = await client.post("/validate", json={"count": "NOT_A_NUMBER"})
        assert resp.status_code == 422
        body = resp.json()
        assert body["detail"] == "Request validation failed"
        assert body["request_id"] == resp.headers["x-request-id"]
        assert "NOT_A_NUMBER" not in resp.text
        assert "errors.py" not in resp.text
        assert any("count" in str(err["loc"]) for err in body["errors"])
        assert all(
            "input" not in err and "ctx" not in err and "msg" not in err for err in body["errors"]
        )


class TestRouteErrorSanitization:
    async def test_search_unexpected_exception_does_not_leak_exc(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = _wire_app()

        async def _boom(self: Any, req: Any) -> Any:
            raise RuntimeError(_SECRET)

        monkeypatch.setattr(search_route.SearchOrchestrator, "search", _boom)
        async with _client(app) as client:
            resp = await client.post(
                "/search", json={"query": "hello", "tenant_id": str(_AUTH.tenant_id)}
            )
        assert resp.status_code == 500
        assert resp.json()["detail"] == "Internal server error"
        assert _SECRET not in resp.text
        assert resp.json()["request_id"]

    async def test_search_timeout_keeps_504(self, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _wire_app()

        async def _timeout(self: Any, req: Any) -> Any:
            raise TimeoutError("deadline exceeded")

        monkeypatch.setattr(search_route.SearchOrchestrator, "search", _timeout)
        async with _client(app) as client:
            resp = await client.post(
                "/search", json={"query": "hello", "tenant_id": str(_AUTH.tenant_id)}
            )
        assert resp.status_code == 504
        assert resp.json()["detail"] == "Search timeout"
        assert resp.json()["request_id"]

    async def test_click_failure_does_not_leak_exc(self) -> None:
        """A DB failure during click logging must not reveal the exception text."""
        from unittest.mock import AsyncMock

        app = _wire_app()
        session = AsyncMock()
        session.execute.side_effect = RuntimeError(_SECRET)

        async def _get_session() -> Any:
            yield session

        app.dependency_overrides[get_session] = _get_session
        async with _client(app) as client:
            resp = await client.post(
                "/search/click",
                json={
                    "query": "q",
                    "tenant_id": str(_AUTH.tenant_id),
                    "clicked_doc_id": str(uuid4()),
                },
            )
        assert resp.status_code == 500
        assert resp.json()["detail"] == "Internal server error"
        assert _SECRET not in resp.text
        assert resp.json()["request_id"]

    async def test_metrics_token_guard(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import app.main as main_module

        monkeypatch.setattr(
            main_module.settings.security, "metrics_token", "expected-token", raising=False
        )
        async with _client(_wire_app()) as client:
            denied = await client.get("/metrics")
            wrong = await client.get("/metrics", headers={"X-Metrics-Token": "wrong"})
            ok = await client.get("/metrics", headers={"Authorization": "Bearer expected-token"})
        assert denied.status_code == 401
        assert wrong.status_code == 401
        assert ok.status_code == 200
