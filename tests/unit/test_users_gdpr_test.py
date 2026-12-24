"""Unit tests for GDPR user endpoints (PS-06, ARCHITECT §10.4).

Verifies real profile export, tenant isolation, idempotent deletion, typed
response models and the ``gdpr_deletes_total`` metric without Docker.
"""

from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import numpy as np
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.api.auth import AuthContext
from app.api.deps import get_personalization_service, get_session
from app.api.routes import users as users_routes
from app.api.schemas import GdprDeleteResponse, UserProfileResponse
from app.config import PersonalizationConfig
from app.db.models.user import User
from app.observability import metrics
from app.services.personalization import PersonalizationService, ProfileInfo


def _make_user(
    tenant_id: UUID,
    *,
    vector: list[float] | None = None,
    click_count: int = 0,
    profile_version: int = 0,
) -> User:
    return User(
        id=uuid4(),
        tenant_id=tenant_id,
        profile_vector=vector,
        click_count=click_count,
        profile_version=profile_version,
    )


def _tenant_auth(tenant_id: UUID) -> AuthContext:
    return AuthContext(tenant_id=tenant_id, role="tenant", key_id=uuid4())


def _admin_auth() -> AuthContext:
    return AuthContext(tenant_id=None, role="admin", key_id=uuid4())


class _FakeResult:
    def __init__(self, row: User | None) -> None:
        self._row = row

    def fetchone(self) -> User | None:
        return self._row


def _make_app(auth: AuthContext, user: User | None, service: AsyncMock) -> FastAPI:
    from app.api.auth import get_auth_context

    app = FastAPI()
    app.include_router(users_routes.router)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=_FakeResult(user))
    app.dependency_overrides[get_auth_context] = lambda: auth
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_personalization_service] = lambda: service
    return app


async def _request(app: FastAPI, method: str, url: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, url)


def _profile_service(vector: list[float] | None, click_count: int, version: int) -> AsyncMock:
    service = AsyncMock()
    service.get_profile_info = AsyncMock(
        return_value=ProfileInfo(
            vector=np.array(vector, dtype=np.float32) if vector is not None else None,
            profile_version=version,
            click_count=click_count,
            context_key="default",
        )
    )
    return service


class TestProfileExport:
    async def test_tenant_key_exports_real_profile(self) -> None:
        tenant_id = uuid4()
        vector = [0.25, -0.5, 0.75, 0.0]
        user = _make_user(tenant_id, vector=vector, click_count=7, profile_version=3)
        service = _profile_service(vector, 7, 3)
        app = _make_app(_tenant_auth(tenant_id), user, service)

        resp = await _request(app, "GET", f"/users/{user.id}/profile")

        assert resp.status_code == 200
        assert resp.json() == {
            "user_id": str(user.id),
            "tenant_id": str(tenant_id),
            "click_count": 7,
            "profile_version": 3,
            "profile_vector": np.array(vector, dtype=np.float32).tolist(),
        }
        service.get_profile_info.assert_awaited_once_with(user.id, tenant_id, None)

    async def test_tenant_key_cannot_export_other_tenant_or_unknown_user(self) -> None:
        tenant_a, tenant_b = uuid4(), uuid4()
        foreign = _make_user(tenant_b, vector=[0.1, 0.2], click_count=2, profile_version=1)
        service = _profile_service([0.1, 0.2], 2, 1)

        app_foreign = _make_app(_tenant_auth(tenant_a), foreign, service)
        resp_foreign = await _request(app_foreign, "GET", f"/users/{foreign.id}/profile")
        assert resp_foreign.status_code == 404

        app_missing = _make_app(_tenant_auth(tenant_a), None, service)
        resp_missing = await _request(app_missing, "GET", f"/users/{uuid4()}/profile")
        assert resp_missing.status_code == 404
        service.get_profile_info.assert_not_awaited()

    async def test_admin_exports_real_profile_and_404_for_unknown(self) -> None:
        tenant_id = uuid4()
        vector = [0.1, 0.2, 0.3]
        user = _make_user(tenant_id, vector=vector, click_count=4, profile_version=2)
        service = _profile_service(vector, 4, 2)

        app = _make_app(_admin_auth(), user, service)
        resp = await _request(app, "GET", f"/users/{user.id}/profile")
        assert resp.status_code == 200
        assert resp.json()["tenant_id"] == str(tenant_id)
        assert resp.json()["click_count"] == 4
        assert resp.json()["profile_vector"] == np.array(vector, dtype=np.float32).tolist()

        app_missing = _make_app(_admin_auth(), None, service)
        assert (await _request(app_missing, "GET", f"/users/{uuid4()}/profile")).status_code == 404


class TestGdprDelete:
    async def test_tenant_key_deletes_with_real_tenant_id(self) -> None:
        tenant_id = uuid4()
        user = _make_user(tenant_id, vector=[0.1, 0.2], click_count=3, profile_version=2)
        service = AsyncMock()
        app = _make_app(_tenant_auth(tenant_id), user, service)

        resp = await _request(app, "DELETE", f"/users/{user.id}")

        assert resp.status_code == 200
        assert resp.json() == {"deleted": True}
        service.gdpr_delete.assert_awaited_once_with(user.id, tenant_id)

    async def test_tenant_key_cannot_delete_other_tenant_or_unknown_user(self) -> None:
        tenant_a, tenant_b = uuid4(), uuid4()
        foreign = _make_user(tenant_b)
        service = AsyncMock()

        app_foreign = _make_app(_tenant_auth(tenant_a), foreign, service)
        assert (await _request(app_foreign, "DELETE", f"/users/{foreign.id}")).status_code == 404

        app_missing = _make_app(_tenant_auth(tenant_a), None, service)
        assert (await _request(app_missing, "DELETE", f"/users/{uuid4()}")).status_code == 404
        service.gdpr_delete.assert_not_awaited()

    async def test_admin_delete_uses_real_tenant_and_is_idempotent(self) -> None:
        tenant_id = uuid4()
        user = _make_user(tenant_id)
        service = AsyncMock()
        app = _make_app(_admin_auth(), user, service)

        resp = await _request(app, "DELETE", f"/users/{user.id}")
        assert resp.status_code == 200
        assert resp.json() == {"deleted": True}
        service.gdpr_delete.assert_awaited_once_with(user.id, tenant_id)

        # Unknown user under admin: idempotent 200 without passing user_id as tenant_id.
        service.reset_mock()
        app_missing = _make_app(_admin_auth(), None, service)
        resp_missing = await _request(app_missing, "DELETE", f"/users/{uuid4()}")
        assert resp_missing.status_code == 200
        assert resp_missing.json() == {"deleted": True}
        service.gdpr_delete.assert_not_awaited()

    async def test_gdpr_delete_increments_metric(self) -> None:
        before = metrics.gdpr_deletes_total._value.get()
        session = AsyncMock()
        service = PersonalizationService(session, PersonalizationConfig())
        user_id, tenant_id = uuid4(), uuid4()

        with (
            patch("app.services.personalization.reset_profile", new_callable=AsyncMock),
            patch("app.services.personalization.delete_for_user", new_callable=AsyncMock),
        ):
            await service.gdpr_delete(user_id, tenant_id)

        assert metrics.gdpr_deletes_total._value.get() == before + 1


class TestResponseModels:
    def test_extra_fields_forbidden(self) -> None:
        payload = {
            "user_id": uuid4(),
            "tenant_id": uuid4(),
            "click_count": 0,
            "profile_version": 0,
            "profile_vector": None,
        }
        with pytest.raises(ValidationError):
            UserProfileResponse.model_validate({**payload, "unexpected": 1})
        with pytest.raises(ValidationError):
            GdprDeleteResponse.model_validate({"deleted": True, "unexpected": 1})
