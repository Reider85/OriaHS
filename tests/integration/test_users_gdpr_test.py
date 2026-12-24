"""Integration tests for real GDPR user endpoints (PS-06, ARCHITECT §10.4).

Uses testcontainers PostgreSQL + pgvector and Redis to verify real profile
export, tenant isolation, contextual profile deletion, audit-row preservation,
idempotency and metric instrumentation.
"""

from uuid import uuid4

import numpy as np
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.auth import AuthContext, get_auth_context
from app.observability import metrics
from app.utils.pgvector import pgvector_literal


def _vector(seed: float) -> list[float]:
    return np.linspace(seed, seed + 0.5, 1024, dtype=np.float32).tolist()


async def _seed_user(session, user_id, tenant_id, *, vector, click_count, version) -> None:
    await session.execute(
        text(
            "INSERT INTO users (id, tenant_id, profile_vector, profile_version, click_count) "
            "VALUES (:id, :tenant_id, CAST(:vector AS vector), :version, :click_count)"
        ),
        {
            "id": user_id,
            "tenant_id": tenant_id,
            "vector": pgvector_literal(vector),
            "version": version,
            "click_count": click_count,
        },
    )


async def _seed_context_profile(session, user_id, context_key, vector) -> None:
    await session.execute(
        text(
            "INSERT INTO user_context_profiles "
            "(user_id, context_key, profile_vector, click_count, profile_version) "
            "VALUES (:user_id, :context_key, CAST(:vector AS vector), 2, 2)"
        ),
        {
            "user_id": user_id,
            "context_key": context_key,
            "vector": pgvector_literal(vector),
        },
    )


@pytest.mark.integration
async def test_gdpr_export_and_delete_tenant_isolation(wired_app, async_redis, engine):
    """Tenant A can export/delete only its own user; default + contexts are reset."""
    wrapper, client = wired_app
    tenant_a, tenant_b = uuid4(), uuid4()
    user_a, user_b = uuid4(), uuid4()
    vector_a, vector_b = _vector(-0.5), _vector(0.2)

    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as session:
        await _seed_user(session, user_a, tenant_a, vector=vector_a, click_count=7, version=3)
        await _seed_user(session, user_b, tenant_b, vector=vector_b, click_count=5, version=2)
        await _seed_context_profile(session, user_a, "session:s1", vector_a)
        await _seed_context_profile(session, user_a, "device:mobile", vector_a)
        await _seed_context_profile(session, user_b, "session:s2", vector_b)
        await session.commit()

    wrapper.dependency_overrides[get_auth_context] = lambda: AuthContext(
        tenant_id=tenant_b, role="tenant", key_id=uuid4()
    )
    assert (await client.get(f"/users/{user_a}/profile")).status_code == 404
    assert (await client.delete(f"/users/{user_a}")).status_code == 404

    wrapper.dependency_overrides[get_auth_context] = lambda: AuthContext(
        tenant_id=tenant_a, role="tenant", key_id=uuid4()
    )
    exported = await client.get(f"/users/{user_a}/profile")
    assert exported.status_code == 200
    data = exported.json()
    assert data["user_id"] == str(user_a)
    assert data["tenant_id"] == str(tenant_a)
    assert data["click_count"] == 7
    assert data["profile_version"] == 3
    assert len(data["profile_vector"]) == 1024
    np.testing.assert_allclose(data["profile_vector"], vector_a, atol=1e-6)

    before = metrics.gdpr_deletes_total._value.get()
    deleted = await client.delete(f"/users/{user_a}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}
    assert metrics.gdpr_deletes_total._value.get() == before + 1

    # Idempotent repeat call.
    repeated = await client.delete(f"/users/{user_a}")
    assert repeated.status_code == 200
    assert repeated.json() == {"deleted": True}

    after_export = await client.get(f"/users/{user_a}/profile")
    assert after_export.status_code == 200
    assert after_export.json()["click_count"] == 0
    assert after_export.json()["profile_version"] == 0
    assert after_export.json()["profile_vector"] is None

    async with factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT tenant_id, profile_vector, click_count, profile_version FROM users WHERE id = :id"
                ),
                {"id": user_a},
            )
        ).one()
        assert row.tenant_id == tenant_a
        assert row.profile_vector is None
        assert row.click_count == 0
        assert row.profile_version == 0

        contexts_a = (
            (
                await session.execute(
                    text("SELECT context_key FROM user_context_profiles WHERE user_id = :id"),
                    {"id": user_a},
                )
            )
            .scalars()
            .all()
        )
        assert contexts_a == []

        other = (
            await session.execute(
                text("SELECT click_count, profile_version FROM users WHERE id = :id"),
                {"id": user_b},
            )
        ).one()
        assert other.click_count == 5
        assert other.profile_version == 2
        contexts_b = (
            (
                await session.execute(
                    text("SELECT context_key FROM user_context_profiles WHERE user_id = :id"),
                    {"id": user_b},
                )
            )
            .scalars()
            .all()
        )
        assert set(contexts_b) == {"session:s2"}

    # No user-profile vectors should remain in Redis caches.
    redis_keys = [key.decode() for key in await async_redis.keys("*")]
    assert not any(str(user_a) in key or "profile" in key for key in redis_keys)


@pytest.mark.integration
async def test_admin_unknown_user_is_idempotent_noop(wired_app, engine):
    """Admin key: unknown user GET → 404, DELETE → 200 without creating a row."""
    _wrapper, client = wired_app
    user_id = uuid4()

    assert (await client.get(f"/users/{user_id}/profile")).status_code == 404
    deleted = await client.delete(f"/users/{user_id}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}

    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as session:
        exists = (
            await session.execute(text("SELECT 1 FROM users WHERE id = :id"), {"id": user_id})
        ).first()
        assert exists is None
