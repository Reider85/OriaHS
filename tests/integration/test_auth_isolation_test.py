"""Integration tests for API-key auth and tenant isolation (PS-01).

Requires Docker (PostgreSQL + Redis + Qdrant testcontainers). Uses real API
keys backed by the ``api_keys`` table, with the default admin auth override
removed so ``get_auth_context`` runs end-to-end.
"""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.auth import get_auth_context
from app.config import get_settings
from app.db.queries import api_keys

pytestmark = [pytest.mark.slow, pytest.mark.integration]

_PEPPER = get_settings().auth.key_pepper


async def _issue_key(
    session: AsyncSession, *, role: str, tenant_id: UUID | None, name: str = "test-key"
) -> str:
    """Create an API key in the test database and return its plaintext value."""
    _record, raw_key = await api_keys.create_api_key(
        session,
        name=name,
        role=role,
        tenant_id=tenant_id,
        pepper=_PEPPER,
        prefix_length=get_settings().auth.key_prefix_length,
    )
    await session.commit()
    return raw_key


@pytest.fixture
async def auth_app(wired_app, engine):
    """Wired app with real DB-backed authentication (no admin override)."""
    wrapper, client = wired_app
    wrapper.dependency_overrides.pop(get_auth_context, None)
    yield wrapper, client


@pytest.fixture
async def search_events_table(engine):
    """Create the migration-only partitioned search_events table for click tests."""
    async with engine.begin() as conn:
        # Base.metadata.create_all creates a plain search_events table; replace it
        # with the migration's partitioned shape so inserts into the default
        # partition work (PS-01 click tenant-scoping test).
        await conn.execute(text("DROP TABLE IF EXISTS search_events CASCADE"))
        await conn.execute(
            text("""
            CREATE TABLE search_events (
                id              BIGSERIAL,
                user_id         UUID,
                tenant_id       UUID NOT NULL,
                query_text      TEXT NOT NULL,
                query_lang      TEXT,
                top_doc_ids     UUID[] NOT NULL DEFAULT '{}',
                clicked_doc_id  UUID,
                position        INT,
                fusion_strategy TEXT,
                experiment_id   TEXT,
                variant         TEXT,
                latency_ms      INT,
                created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (id, created_at)
            ) PARTITION BY RANGE (created_at)
            """)
        )
        await conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS search_events_default PARTITION OF search_events DEFAULT"
            )
        )
    yield
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE IF EXISTS search_events_default"))
        await conn.execute(text("DROP TABLE IF EXISTS search_events"))


class TestAuthentication:
    async def test_missing_invalid_and_revoked_keys_401(self, auth_app, engine) -> None:
        _wrapper, client = auth_app
        tenant = uuid4()
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        async with factory() as session:
            raw_key = await _issue_key(session, role="tenant", tenant_id=tenant)
            key_id = (await api_keys.list_api_keys(session))[0].id
            assert await api_keys.revoke_api_key(session, key_id)
            await session.commit()

        for method, path, kwargs in [
            ("POST", "/search", {"json": {"query": "hello"}}),
            ("POST", "/index", {"json": {"external_ref": "a", "title": "t", "content": "c"}}),
            ("POST", "/search/click", {"json": {"query": "q", "clicked_doc_id": str(uuid4())}}),
            ("DELETE", f"/index/{uuid4()}", {}),
            ("GET", f"/index/status/{uuid4()}", {}),
            ("GET", f"/users/{uuid4()}/profile", {}),
            ("DELETE", f"/users/{uuid4()}", {}),
            ("GET", "/experiments", {}),
            (
                "POST",
                "/experiments",
                {
                    "json": {
                        "experiment_id": "x",
                        "description": "d",
                        "variants": ["control", "treatment"],
                        "start_date": "2026-01-01",
                    }
                },
            ),
        ]:
            response = await client.request(method, path, **kwargs)
            assert response.status_code == 401, (method, path, response.text)
            assert response.headers["www-authenticate"] == "ApiKey"

        for key in ("oriahs_does-not-exist", raw_key):
            response = await client.get("/experiments", headers={"X-API-Key": key})
            assert response.status_code == 401

        # Infrastructure probes stay open.
        assert (await client.get("/health/live")).status_code == 200
        assert (await client.get("/metrics")).status_code == 200


class TestTenantAuthorization:
    async def test_tenant_mismatch_403_and_admin_experiments(self, auth_app, engine) -> None:
        _wrapper, client = auth_app
        tenant_a, tenant_b = uuid4(), uuid4()
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        async with factory() as session:
            key_a = await _issue_key(session, role="tenant", tenant_id=tenant_a)
            admin_key = await _issue_key(session, role="admin", tenant_id=None)
        headers_a = {"X-API-Key": key_a}
        headers_admin = {"Authorization": f"Bearer {admin_key}"}

        # Tenant A cannot act on tenant B's tenant_id.
        assert (
            await client.post(
                "/index",
                headers=headers_a,
                json={
                    "tenant_id": str(tenant_b),
                    "external_ref": "ref-1",
                    "title": "title",
                    "content": "content",
                    "language": "en",
                },
            )
        ).status_code == 403
        assert (
            await client.post(
                "/search", headers=headers_a, json={"query": "hello", "tenant_id": str(tenant_b)}
            )
        ).status_code == 403
        assert (
            await client.post(
                "/search/click",
                headers=headers_a,
                json={
                    "tenant_id": str(tenant_b),
                    "query": "hello",
                    "clicked_doc_id": str(uuid4()),
                },
            )
        ).status_code == 403

        # Experiments are admin-only.
        assert (await client.get("/experiments", headers=headers_a)).status_code == 403
        assert (await client.get("/experiments", headers=headers_admin)).status_code == 200

        # Admin can index on behalf of any explicit tenant.
        response = await client.post(
            "/index",
            headers=headers_admin,
            json={
                "tenant_id": str(tenant_b),
                "external_ref": "ref-admin",
                "title": "title",
                "content": "content",
                "language": "en",
            },
        )
        assert response.status_code == 201

    async def test_document_delete_and_status_isolation(self, auth_app, engine) -> None:
        _wrapper, client = auth_app
        tenant_a, tenant_b = uuid4(), uuid4()
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        async with factory() as session:
            key_a = await _issue_key(session, role="tenant", tenant_id=tenant_a)
            key_b = await _issue_key(session, role="tenant", tenant_id=tenant_b)

        # tenant_id omitted from the body → inherited from AuthContext.
        created = await client.post(
            "/index",
            headers={"X-API-Key": key_a},
            json={
                "external_ref": "doc-a",
                "title": "Secret A",
                "content": "Only tenant A may see this",
                "language": "en",
            },
        )
        assert created.status_code == 201, created.text
        token = created.json()["wait_for_index_token"]

        headers_b = {"X-API-Key": key_b}
        assert (await client.get(f"/index/status/{token}", headers=headers_b)).status_code == 404
        assert (await client.delete(f"/index/{token}", headers=headers_b)).status_code == 404

        headers_a = {"X-API-Key": key_a}
        assert (await client.get(f"/index/status/{token}", headers=headers_a)).status_code == 200
        assert (await client.delete(f"/index/{token}", headers=headers_a)).status_code == 204

    async def test_user_profile_and_gdpr_delete_isolation(self, auth_app, engine) -> None:
        _wrapper, client = auth_app
        tenant_a, tenant_b = uuid4(), uuid4()
        user_a, user_b = uuid4(), uuid4()
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        async with factory() as session:
            key_a = await _issue_key(session, role="tenant", tenant_id=tenant_a)
            key_b = await _issue_key(session, role="tenant", tenant_id=tenant_b)
            admin_key = await _issue_key(session, role="admin", tenant_id=None)
            vector = "[" + ",".join(["0.1"] * 1024) + "]"
            await session.execute(
                text(
                    "INSERT INTO users (id, tenant_id, profile_vector, profile_version, click_count) "
                    "VALUES (:id, :tenant_id, CAST(:vector AS vector), 3, 7)"
                ),
                [
                    {"id": user_a, "tenant_id": tenant_a, "vector": vector},
                    {"id": user_b, "tenant_id": tenant_b, "vector": vector},
                ],
            )
            await session.commit()

        headers_b = {"X-API-Key": key_b}
        assert (await client.get(f"/users/{user_a}/profile", headers=headers_b)).status_code == 404
        assert (await client.delete(f"/users/{user_a}", headers=headers_b)).status_code == 404

        headers_a = {"X-API-Key": key_a}
        exported = await client.get(f"/users/{user_a}/profile", headers=headers_a)
        assert exported.status_code == 200
        assert exported.json()["tenant_id"] == str(tenant_a)
        assert exported.json()["click_count"] == 7

        deleted = await client.delete(f"/users/{user_a}", headers=headers_a)
        assert deleted.status_code == 200
        async with factory() as session:
            row = (
                await session.execute(
                    text("SELECT click_count, profile_version FROM users WHERE id = :id"),
                    {"id": user_a},
                )
            ).one()
            assert row.click_count == 0
            assert row.profile_version == 0

        headers_admin = {"X-API-Key": admin_key}
        assert (
            await client.get(f"/users/{user_b}/profile", headers=headers_admin)
        ).status_code == 200

    async def test_click_uses_auth_tenant(self, auth_app, engine, search_events_table) -> None:
        _wrapper, client = auth_app
        tenant_a, tenant_b = uuid4(), uuid4()
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        async with factory() as session:
            key_a = await _issue_key(session, role="tenant", tenant_id=tenant_a)
            key_b = await _issue_key(session, role="tenant", tenant_id=tenant_b)

        payload = {"query": "hello", "clicked_doc_id": str(uuid4())}
        assert (
            await client.post("/search/click", headers={"X-API-Key": key_a}, json=payload)
        ).status_code == 200
        assert (
            await client.post(
                "/search/click",
                headers={"X-API-Key": key_b},
                json={**payload, "tenant_id": str(tenant_a)},
            )
        ).status_code == 403

        async with factory() as session:
            rows = (
                (await session.execute(text("SELECT tenant_id FROM search_events"))).scalars().all()
            )
        assert rows == [tenant_a]

    async def test_db_stores_only_hashes_and_list_hides_key(self, auth_app, engine) -> None:
        _wrapper, client = auth_app
        factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        async with factory() as session:
            raw_key = await _issue_key(
                session, role="tenant", tenant_id=uuid4(), name="hashed-only"
            )
            row = (
                await session.execute(text("SELECT key_hash, key_prefix, name FROM api_keys"))
            ).one()
            assert raw_key not in row.key_hash
            assert raw_key not in row.key_prefix
            assert raw_key not in row.name
            listed = await api_keys.list_api_keys(session)
            assert len(listed) == 1
            assert raw_key not in repr(listed[0])
            assert listed[0].key_hash not in repr(listed[0])
