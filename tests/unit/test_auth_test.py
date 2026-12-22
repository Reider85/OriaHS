"""Unit tests for API-key authentication and authorization (PS-01).

Covers config validation, key hashing, constant-time verification, 401/403
responses, header variants, health-endpoint exemption and tenant resolution
without requiring Docker.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from app.api.auth import (
    AuthContext,
    assert_tenant_access,
    get_auth_config,
    get_auth_context,
    require_admin,
    resolve_tenant,
)
from app.config import DEV_KEY_PEPPER, AuthConfig, SecurityConfig
from app.db.queries import api_keys
from app.main import create_app

_PASSWORD = "a-correct-horse-battery-staple-very-long-pepper"


class TestAuthConfig:
    def test_defaults(self) -> None:
        config = AuthConfig()
        assert config.enabled is True
        assert config.allow_anonymous_dev is False
        assert config.key_prefix_length == 8

    @pytest.mark.parametrize(
        ("enabled", "anonymous", "pepper"),
        [
            (False, False, _PASSWORD),
            (True, True, _PASSWORD),
            (True, False, DEV_KEY_PEPPER),
            (True, False, "short"),
        ],
    )
    def test_prod_rejects_unsafe_settings(
        self, enabled: bool, anonymous: bool, pepper: str
    ) -> None:
        config = AuthConfig(
            enabled=enabled,
            allow_anonymous_dev=anonymous,
            key_pepper=pepper,
        )
        with pytest.raises(RuntimeError):
            config.validate_prod(environment="prod")

    def test_prod_accepts_safe_settings(self) -> None:
        config = AuthConfig(key_pepper=_PASSWORD)
        config.validate_prod(environment="production")

    def test_dev_allows_defaults(self) -> None:
        AuthConfig().validate_prod(environment="dev")


class TestKeyHashing:
    def test_hash_is_deterministic_and_pepper_sensitive(self) -> None:
        key = "oriahs_test-key-123456"
        digest1 = api_keys.hash_api_key(key, _PASSWORD)
        digest2 = api_keys.hash_api_key(key, _PASSWORD)
        assert digest1 == digest2
        assert digest1 != api_keys.hash_api_key(key, "other-pepper")
        assert key not in digest1

    def test_generate_api_key(self) -> None:
        raw, prefix, digest = api_keys.generate_api_key(pepper=_PASSWORD, prefix_length=8)
        assert raw.startswith("oriahs_")
        assert len(prefix) == 8
        assert prefix == api_keys.key_prefix_of(raw, 8)
        assert digest == api_keys.hash_api_key(raw, _PASSWORD)
        assert raw not in digest

    def test_api_key_repr_hides_digest(self) -> None:
        record = api_keys.ApiKey(
            id=uuid4(),
            tenant_id=uuid4(),
            name="sample",
            role="tenant",
            key_prefix="abcdef12",
            key_hash="secret-digest-value",
        )
        rendered = repr(record)
        assert "secret-digest-value" not in rendered
        assert "abcdef12" in rendered


class TestAuthHelpers:
    def test_resolve_tenant_tenant_key(self) -> None:
        tenant = uuid4()
        auth = AuthContext(tenant_id=tenant, role="tenant", key_id=uuid4())
        assert resolve_tenant(auth, None) == tenant
        assert resolve_tenant(auth, tenant) == tenant
        with pytest.raises(HTTPException) as exc:
            resolve_tenant(auth, uuid4())
        assert exc.value.status_code == 403

    def test_resolve_tenant_admin_key(self) -> None:
        admin = AuthContext(tenant_id=None, role="admin", key_id=uuid4())
        tenant = uuid4()
        assert resolve_tenant(admin, tenant) == tenant
        with pytest.raises(HTTPException) as exc:
            resolve_tenant(admin, None)
        assert exc.value.status_code == 403

    def test_require_admin_and_assert_tenant_access(self) -> None:
        tenant = uuid4()
        tenant_auth = AuthContext(tenant_id=tenant, role="tenant", key_id=uuid4())
        admin_auth = AuthContext(tenant_id=None, role="admin", key_id=uuid4())

        with pytest.raises(HTTPException) as exc:
            require_admin(tenant_auth)
        assert exc.value.status_code == 403
        assert require_admin(admin_auth) == admin_auth

        assert_tenant_access(tenant_auth, tenant)
        with pytest.raises(HTTPException) as exc:
            assert_tenant_access(tenant_auth, uuid4())
        assert exc.value.status_code == 404
        assert_tenant_access(admin_auth, uuid4())


def _make_app(
    monkeypatch: pytest.MonkeyPatch,
    *,
    config: AuthConfig | None = None,
    active_record: object | None = None,
) -> FastAPI:
    """Build an app with patched DB credential lookups (no PostgreSQL needed)."""
    app = create_app()
    auth_config = config or AuthConfig(key_pepper=_PASSWORD)
    app.dependency_overrides[get_auth_config] = lambda: auth_config

    async def _get_active_by_prefix(*args: object, **kwargs: object) -> object | None:
        assert kwargs["pepper"] == auth_config.key_pepper
        return active_record

    async def _touch_last_used(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(api_keys, "get_active_by_prefix", _get_active_by_prefix)
    monkeypatch.setattr(api_keys, "touch_last_used", _touch_last_used)
    return app


@pytest.fixture
async def auth_client_factory(monkeypatch: pytest.MonkeyPatch):
    """Yield a factory returning an AsyncClient for a configured auth app."""

    async def _factory(**kwargs: object) -> AsyncClient:
        app = _make_app(monkeypatch, **kwargs)
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    return _factory


class TestAuthHTTP:
    async def test_missing_key_returns_401_with_challenge(self, auth_client_factory) -> None:
        async with await auth_client_factory() as client:
            for method, path in [
                ("POST", "/search"),
                ("POST", "/index"),
                ("POST", "/search/click"),
                ("DELETE", "/index/00000000-0000-0000-0000-000000000001"),
                ("GET", "/index/status/00000000-0000-0000-0000-000000000001"),
                ("GET", "/users/00000000-0000-0000-0000-000000000001/profile"),
                ("DELETE", "/users/00000000-0000-0000-0000-000000000001"),
                ("GET", "/experiments"),
                ("POST", "/experiments"),
            ]:
                response = await client.request(method, path)
                assert response.status_code == 401, (method, path, response.text)
                assert response.headers["www-authenticate"] == "ApiKey"

    async def test_invalid_key_returns_401(self, auth_client_factory) -> None:
        async with await auth_client_factory() as client:
            response = await client.get("/experiments", headers={"X-API-Key": "oriahs_bogus"})
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == "ApiKey"

    async def test_ambiguous_credentials_return_401(self, auth_client_factory) -> None:
        async with await auth_client_factory() as client:
            response = await client.get(
                "/experiments",
                headers={"X-API-Key": "oriahs_a", "Authorization": "Bearer oriahs_b"},
            )
            assert response.status_code == 401

    async def test_health_endpoints_need_no_key(self, auth_client_factory) -> None:
        async with await auth_client_factory() as client:
            assert (await client.get("/health/live")).status_code == 200
            assert (await client.get("/metrics")).status_code == 200

    async def test_tenant_key_supporting_header_variants(self, auth_client_factory) -> None:
        tenant_id = uuid4()
        record = SimpleNamespace(id=uuid4(), tenant_id=tenant_id, role="tenant", key_hash="x")
        async with await auth_client_factory(active_record=record) as client:
            for headers in [
                {"X-API-Key": "oriahs_valid-key-123456"},
                {"Authorization": "Bearer oriahs_valid-key-123456"},
            ]:
                # Tenant key hits /experiments → 403 (not 401) proves auth succeeded.
                response = await client.get("/experiments", headers=headers)
                assert response.status_code == 403, (headers, response.text)
                assert response.json()["detail"] == "Admin API key required"

    async def test_admin_key_reaches_experiments(self, auth_client_factory, monkeypatch) -> None:
        record = SimpleNamespace(id=uuid4(), tenant_id=None, role="admin", key_hash="x")
        app = _make_app(monkeypatch, active_record=record)

        from app.services.ab_testing import ABTestingService

        async def _empty_experiments(self: ABTestingService) -> list:
            return []

        monkeypatch.setattr(ABTestingService, "get_active_experiments", _empty_experiments)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/experiments", headers={"X-API-Key": "oriahs_valid-admin-key"}
            )
            assert response.status_code == 200
            assert response.json() == []

    async def test_disabled_auth_dev_anonymous(
        self, auth_client_factory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.services.ab_testing import ABTestingService

        async def _empty_experiments(self: ABTestingService) -> list:
            return []

        monkeypatch.setattr(ABTestingService, "get_active_experiments", _empty_experiments)
        config = AuthConfig(enabled=False, allow_anonymous_dev=True)
        async with await auth_client_factory(config=config) as client:
            response = await client.get("/experiments")
            assert response.status_code == 200  # anonymous dev principal is admin

    async def test_disabled_auth_without_anonymous_returns_401(self, auth_client_factory) -> None:
        config = AuthConfig(enabled=False, allow_anonymous_dev=False)
        async with await auth_client_factory(config=config) as client:
            response = await client.get("/experiments")
            assert response.status_code == 401

    async def test_get_auth_context_rejects_tenant_without_tenant_id(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """DB check constraints protect this; auth must also refuse it."""
        record = SimpleNamespace(id=uuid4(), tenant_id=None, role="tenant", key_hash="x")

        async def _get_active_by_prefix(*args: object, **kwargs: object) -> object:
            return record

        async def _touch_last_used(*args: object, **kwargs: object) -> None:
            return None

        monkeypatch.setattr(api_keys, "get_active_by_prefix", _get_active_by_prefix)
        monkeypatch.setattr(api_keys, "touch_last_used", _touch_last_used)
        config = AuthConfig(key_pepper=_PASSWORD)
        with pytest.raises(HTTPException) as exc:
            await get_auth_context(session=None, config=config, x_api_key="oriahs_key")  # type: ignore[arg-type]
        assert exc.value.status_code == 401


class TestManageApiKeysCLI:
    async def test_create_prints_key_once_and_stores_only_hash(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import scripts.manage_api_keys as cli

        class _FakeSession:
            def __init__(self) -> None:
                self.added: list[object] = []

            def add(self, record: object) -> None:
                self.added.append(record)

            async def flush(self) -> None:
                return None

            async def commit(self) -> None:
                return None

            async def execute(self, statement: object) -> object:
                return SimpleNamespace(rowcount=1)

        fake = _FakeSession()

        class _Factory:
            async def __aenter__(self) -> _FakeSession:
                return fake

            async def __aexit__(self, *args: object) -> None:
                return None

        monkeypatch.setattr(cli, "async_session_factory", _Factory)
        monkeypatch.setattr(
            cli, "get_settings", lambda: SimpleNamespace(auth=AuthConfig(key_pepper=_PASSWORD))
        )

        tenant = uuid4()
        argv = [
            "manage_api_keys.py",
            "create",
            "--tenant-id",
            str(tenant),
            "--name",
            "tenant-a",
        ]
        monkeypatch.setattr("sys.argv", argv)
        assert await cli.main() == 0

        printed = capsys.readouterr().out
        raw_key = printed.split("API key (shown once; store it securely): ")[1].strip()
        assert raw_key.startswith("oriahs_")
        assert len(fake.added) == 1
        record = fake.added[0]
        assert record.key_hash == api_keys.hash_api_key(raw_key, _PASSWORD)  # type: ignore[attr-defined]
        assert raw_key != record.key_hash  # type: ignore[attr-defined]
        assert printed.count(raw_key) == 1

    async def test_list_never_prints_key_or_digest(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import scripts.manage_api_keys as cli

        raw, prefix, digest = api_keys.generate_api_key(pepper=_PASSWORD)
        record = api_keys.ApiKey(
            id=uuid4(),
            tenant_id=uuid4(),
            name="tenant-a",
            role="tenant",
            key_prefix=prefix,
            key_hash=digest,
        )

        class _FakeSession:
            async def execute(self, statement: object) -> object:
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [record]))

        class _Factory:
            async def __aenter__(self) -> _FakeSession:
                return _FakeSession()

            async def __aexit__(self, *args: object) -> None:
                return None

        monkeypatch.setattr(cli, "async_session_factory", _Factory)
        monkeypatch.setattr("sys.argv", ["manage_api_keys.py", "list"])
        assert await cli.main() == 0

        printed = capsys.readouterr().out
        assert raw not in printed
        assert digest not in printed
        assert prefix in printed

    async def test_create_rejects_admin_with_tenant_id(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import scripts.manage_api_keys as cli

        monkeypatch.setattr(
            "sys.argv",
            [
                "manage_api_keys.py",
                "create",
                "--role",
                "admin",
                "--tenant-id",
                str(uuid4()),
                "--name",
                "x",
            ],
        )
        assert await cli.main() == 1
        assert "must not specify" in capsys.readouterr().err


class TestProdStartupGuard:
    def test_create_app_fails_in_prod_with_auth_disabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import app.main as main_module

        unsafe = AuthConfig(enabled=False)
        fake_settings = SimpleNamespace(
            app_name="OriaHS",
            debug=False,
            environment="prod",
            api_docs_enabled=True,
            auth=unsafe,
            security=SecurityConfig(metrics_token="test-token"),
            reranker=SimpleNamespace(warmup=False),
            observability=SimpleNamespace(log_level="INFO", metrics_path="/metrics"),
            tracing=SimpleNamespace(),
            feature_flags=SimpleNamespace(),
        )
        fake_settings.validate_prod = lambda: (
            fake_settings.auth.validate_prod(environment=fake_settings.environment),
            fake_settings.security.validate_prod(
                environment=fake_settings.environment, debug=fake_settings.debug
            ),
        )
        monkeypatch.setattr(main_module, "settings", fake_settings)
        with pytest.raises(RuntimeError, match="AUTH_ENABLED"):
            main_module.create_app()
