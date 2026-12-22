from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.auth import AuthContext, get_auth_context
from app.config import EmbeddingConfig, RerankerConfig
from app.embedding.service import EmbeddingService
from app.main import create_app
from app.reranker.service import RerankerService


@pytest.fixture(scope="session")
def admin_auth_context() -> AuthContext:
    """Admin principal used by legacy HTTP fixtures (PS-01)."""
    return AuthContext(tenant_id=None, role="admin", key_id=uuid4())


@pytest.fixture
def app(admin_auth_context: AuthContext) -> FastAPI:
    application = create_app()
    application.dependency_overrides[get_auth_context] = lambda: admin_auth_context
    return application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture(scope="session")
def embedding_service() -> EmbeddingService:
    return EmbeddingService(config=EmbeddingConfig(device="cpu"))


@pytest.fixture
def reranker_service_mock() -> RerankerService:
    """Mock reranker service for testing without GPU."""
    return RerankerService(config=RerankerConfig(mock_mode=True))
