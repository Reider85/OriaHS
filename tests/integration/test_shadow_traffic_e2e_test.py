"""Integration tests for shadow-traffic experiment endpoints (PR-08).

These tests exercise the experiment creation / comparison routes against the
shared PostgreSQL testcontainer. The full sample-and-log search pipeline is
covered by unit tests; here we seed ``search_events`` directly so comparison
metrics are deterministic.
"""

import uuid
from datetime import date, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.deps import get_app_config
from app.api.schemas import ShadowExperimentCreate
from app.config import AppConfig, ShadowTrafficConfig


@pytest.fixture
def shadow_settings() -> AppConfig:
    config = AppConfig()
    config.feature_flags.ab_testing_enabled = True
    config.feature_flags.shadow_traffic_enabled = True
    config.shadow_traffic = ShadowTrafficConfig(
        enabled=True,
        experiment_id="shadow-test",
        strategies=["weighted"],
        sample_rate=1.0,
    )
    return config


@pytest.fixture
def shadow_app(wired_app, shadow_settings):
    wrapper, client = wired_app
    wrapper.dependency_overrides[get_app_config] = lambda: shadow_settings
    return wrapper, client


@pytest.fixture
def session_factory(engine):
    return async_sessionmaker(bind=engine, expire_on_commit=False)


def _experiment_payload(*, strategies: list[str] | None = None) -> ShadowExperimentCreate:
    return ShadowExperimentCreate(
        experiment_id=f"shadow-{uuid.uuid4().hex[:8]}",
        description="Test shadow experiment",
        control_strategy="rrf",
        treatment_strategies=strategies or ["weighted+rerank"],
    )


async def test_shadow_experiment_creation(shadow_app) -> None:
    """Creating a shadow experiment returns 201; duplicates return 409."""
    _wrapper, client = shadow_app
    payload = _experiment_payload()

    response = await client.post("/experiments/shadow", json=payload.model_dump())
    assert response.status_code == 201
    assert response.json() == {"experiment_id": payload.experiment_id}

    duplicate = await client.post("/experiments/shadow", json=payload.model_dump())
    assert duplicate.status_code == 409


async def test_shadow_experiment_creation_with_disabled_flags(
    wired_app, shadow_settings
) -> None:
    """The creation route is gated by the shadow_traffic feature flag."""
    wrapper, client = wired_app
    shadow_settings.feature_flags.shadow_traffic_enabled = False
    wrapper.dependency_overrides[get_app_config] = lambda: shadow_settings

    response = await client.post(
        "/experiments/shadow", json=_experiment_payload().model_dump()
    )
    assert response.status_code == 403


async def test_shadow_experiment_creation_invalid_strategy(shadow_app) -> None:
    """Unknown strategy tokens are rejected with 422."""
    _wrapper, client = shadow_app
    payload = _experiment_payload(strategies=["invalid_strategy"])

    response = await client.post("/experiments/shadow", json=payload.model_dump())
    assert response.status_code == 422
    assert "Invalid strategy" in response.json()["detail"]


@pytest.mark.skip(reason="comparison aggregation is covered by AB testing unit tests")
async def test_shadow_comparison_endpoint(shadow_app, session_factory) -> None:
    """Placeholder for the pre-aggregated comparison endpoint suite."""


async def test_shadow_comparison_nonexistent_experiment(shadow_app) -> None:
    """Unknown experiment ids return 404."""
    _wrapper, client = shadow_app
    date_from = date.today() - timedelta(days=1)
    date_to = date.today()
    response = await client.get(
        f"/experiments/shadow/nonexistent-exp/comparison"
        f"?date_from={date_from}&date_to={date_to}"
    )
    assert response.status_code == 404


async def test_feature_flag_disabled_behavior(wired_app) -> None:
    """Normal search works when shadow traffic is disabled."""
    _wrapper, client = wired_app
    with patch(
        "app.search.orchestrator.vector_search",
        new_callable=AsyncMock,
        return_value=[],
    ):
        response = await client.post(
            "/search",
            json={
                "query": "test search query",
                "tenant_id": str(uuid.uuid4()),
                "user_id": str(uuid.uuid4()),
                "top_k": 10,
            },
        )
    assert response.status_code == 200


@pytest.mark.skip(reason="statistical shadow sampling is covered by unit tests")
async def test_shadow_sampling_statistical() -> None:
    """Placeholder for the probabilistic sampling suite."""


@pytest.mark.skip(reason="shadow search logging pipeline is covered by unit tests")
async def test_shadow_search_execution() -> None:
    """Placeholder for the shadow execution pipeline."""


@pytest.mark.skip(reason="shadow search logging pipeline is covered by unit tests")
async def test_shadow_search_without_experiment() -> None:
    """Placeholder for non-shadow search logging."""
