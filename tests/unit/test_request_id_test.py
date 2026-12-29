"""Unit tests for X-Request-ID validation and log-injection protection (PS-18)."""

from __future__ import annotations

import logging
import uuid

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from app.api.middleware.request_id import SAFE_REQUEST_ID, RequestIDMiddleware, sanitize_request_id
from app.observability.logging import request_id_ctx


@pytest.mark.parametrize(
    "raw",
    [
        "req-abc_123.XYZ",
        "0123456789abcdef",
        "a" * 64,
    ],
)
def test_sanitize_accepts_safe_ids(raw: str) -> None:
    assert sanitize_request_id(raw) == raw


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "a" * 65,
        "req with spaces",
        "req\r\nX-Injected: evil",
        'req"quoted"',
        "req/../../etc/passwd",
        "req\u2028line-separator",
        "外国語",
    ],
)
def test_sanitize_replaces_unsafe_ids(raw: str) -> None:
    safe = sanitize_request_id(raw)
    assert safe != raw
    assert SAFE_REQUEST_ID.fullmatch(safe)
    uuid.UUID(safe)  # generates a valid UUID4 fallback


def _make_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIDMiddleware)

    @app.get("/ping")
    async def ping(request: Request) -> dict[str, str]:
        logging.getLogger("test.request_id").info("handling ping")
        return {"request_id": request.state.request_id, "ctx": request_id_ctx.get("")}

    return app


async def test_middleware_echoes_valid_id() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=_make_app()), base_url="http://test"
    ) as client:
        resp = await client.get("/ping", headers={"X-Request-ID": "client-trace_1.0"})
    assert resp.status_code == 200
    assert resp.headers["X-Request-ID"] == "client-trace_1.0"
    assert resp.json()["request_id"] == "client-trace_1.0"
    assert resp.json()["ctx"] == "client-trace_1.0"


@pytest.mark.parametrize(
    "raw",
    [
        "bad\r\nX-Injected: true",
        "a" * 200,
        "bad id; DROP TABLE logs",
    ],
)
async def test_middleware_rejects_unsafe_id_without_log_injection(
    raw: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="test.request_id"):
        async with AsyncClient(
            transport=ASGITransport(app=_make_app()), base_url="http://test"
        ) as client:
            resp = await client.get("/ping", headers={"X-Request-ID": raw})
    assert resp.status_code == 200
    returned = resp.headers["X-Request-ID"]
    assert returned != raw
    uuid.UUID(returned)
    assert resp.json()["ctx"] == returned
    # No raw header fragment may appear in any log record (PS-18).
    for record in caplog.records:
        assert "X-Injected" not in record.getMessage()
        assert "DROP TABLE" not in record.getMessage()
        assert raw not in record.getMessage()
