"""Tests for Production-Ready configuration (PR-00).

Tests all new config sections and feature flags from PROD-PROMPTS.md.
Modelled after test_critical_config_test.py.
"""

import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from app.config import (
    DEV_KEY_PEPPER,
    DEV_PII_HASH_KEY,
    ABTestingConfig,
    AdaptiveKConfig,
    AppConfig,
    AuthConfig,
    ChaosConfig,
    FeatureFlags,
    IncrementalFacetsConfig,
    LangIdConfig,
    MigrationConfig,
    MMRConfig,
    NegativeCacheConfig,
    PersonalizationConfig,
    PostgresConfig,
    QdrantConfig,
    RedisConfig,
    SearchEventsConfig,
    SecurityConfig,
    ShadowTrafficConfig,
    TracingConfig,
)


class TestPersonalizationConfig:
    """Test PersonalizationConfig default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = PersonalizationConfig()

        assert config.ema_alpha_new == 0.5
        assert config.ema_alpha_established == 0.05
        assert config.new_user_click_threshold == 10
        assert config.profile_weight == 0.3
        assert config.fused_weight == 0.7
        assert config.cold_start_enabled is True
        assert config.profile_dimension == 1024
        assert config.gdpr_delete_endpoint_enabled is True

    def test_env_override(self):
        """Test environment variable override."""
        with pytest.raises(ValidationError):
            PersonalizationConfig(ema_alpha_new=2.0)  # Outside bounds

        with pytest.raises(ValidationError):
            PersonalizationConfig(profile_weight=1.5)  # Outside bounds


class TestABTestingConfig:
    """Test ABTestingConfig default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = ABTestingConfig()

        assert config.sticky_hash_buckets == 1000
        assert config.sequential_testing_enabled is True
        assert config.significance_level == 0.05
        assert config.min_samples_per_variant == 100
        assert config.max_parallel_experiments == 3

    def test_env_override(self):
        """Test environment variable override."""
        with pytest.raises(ValidationError):
            ABTestingConfig(sticky_hash_buckets=-1)  # Invalid


class TestTracingConfig:
    """Test TracingConfig default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = TracingConfig()

        assert config.otel_endpoint == "http://otel-collector:4317"
        assert config.service_name == "oriahs"
        assert config.export_interval_ms == 5000
        assert config.sample_rate == 1.0

    def test_env_override(self):
        """Test environment variable override."""
        os.environ["TRACING_OTEL_ENDPOINT"] = "http://custom:1234"
        config = TracingConfig()
        assert config.otel_endpoint == "http://custom:1234"
        del os.environ["TRACING_OTEL_ENDPOINT"]


class TestMigrationConfig:
    """Test MigrationConfig default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = MigrationConfig()

        assert config.backfill_batch_size == 1000
        assert config.backfill_speed_doc_per_hour == 50000
        assert config.canary_percentage == 0.01
        assert config.canary_min_similarity == 0.6
        assert config.canary_max_similarity == 0.95
        assert config.snapshot_retention_days == 30
        assert config.snapshot_s3_bucket == "oriahs-qdrant-snapshots"
        assert config.rollback_timeout_minutes == 30


class TestShadowTrafficConfig:
    """Test ShadowTrafficConfig default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = ShadowTrafficConfig()

        assert config.enabled is False
        assert config.strategies == []
        assert config.log_variant is True
        assert config.experiment_id is None
        assert config.sample_rate == 1.0

    def test_env_override(self):
        """Test environment variable override."""
        os.environ["SHADOW_EXPERIMENT_ID"] = "shadow-exp-123"
        os.environ["SHADOW_SAMPLE_RATE"] = "0.1"
        config = ShadowTrafficConfig()
        assert config.experiment_id == "shadow-exp-123"
        assert config.sample_rate == 0.1
        del os.environ["SHADOW_EXPERIMENT_ID"]
        del os.environ["SHADOW_SAMPLE_RATE"]

    def test_sample_rate_bounds(self):
        """Test sample_rate validation bounds."""
        with pytest.raises(ValidationError):
            ShadowTrafficConfig(sample_rate=-0.1)  # Below 0

        with pytest.raises(ValidationError):
            ShadowTrafficConfig(sample_rate=1.1)  # Above 1


class TestChaosConfig:
    """Test ChaosConfig default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = ChaosConfig()

        assert config.schedule_cron == "0 6 * * 0"
        assert config.environment == "staging"
        assert config.qdrant_kill_seconds == 60
        assert config.reranker_delay_ms == 1000
        assert config.redis_fill_percentage == 0.95


class TestAdaptiveKConfig:
    """Test AdaptiveKConfig default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = AdaptiveKConfig()

        assert config.small_tenant_doc_threshold == 10000
        assert config.large_tenant_doc_threshold == 1000000
        assert config.short_query_len_threshold == 5
        assert config.long_query_len_threshold == 20
        assert config.k_small == 30
        assert config.k_large == 100


class TestIncrementalFacetsConfig:
    """Test IncrementalFacetsConfig default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = IncrementalFacetsConfig()

        assert config.cache_ttl_seconds == 600
        assert config.cache_key_prefix == "facets"


class TestNegativeCacheConfig:
    """Test NegativeCacheConfig default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = NegativeCacheConfig()

        assert config.null_ttl_seconds == 60
        assert config.enabled is True


class TestFeatureFlagsEnvOverride:
    """Test FeatureFlags default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = FeatureFlags()

        # Critical phase flags
        assert config.vector_search_enabled is True
        assert config.rerank_enabled is True
        assert config.weighted_fusion_enabled is True
        assert config.pushdown_enabled is True
        assert config.throttle_enabled is True

        # Production-Ready phase flags
        assert config.personalization_enabled is True
        assert config.ab_testing_enabled is True
        assert config.diversify_enabled is True
        assert config.context_personalization_enabled is True
        assert config.tracing_enabled is True
        assert config.migration_framework_enabled is True
        assert config.shadow_traffic_enabled is False  # Default off
        assert config.adaptive_k_enabled is True
        assert config.incremental_facets_enabled is True
        assert config.negative_cache_enabled is True
        assert config.asymmetric_indexing_enabled is True

    def test_env_override(self):
        """Test environment variable override."""
        os.environ["SHADOW_TRAFFIC_ENABLED"] = "true"
        config = FeatureFlags()
        assert config.shadow_traffic_enabled is True
        del os.environ["SHADOW_TRAFFIC_ENABLED"]


class TestAppConfigIntegration:
    """Test AppConfig integration with all new sections."""

    def test_all_sections_present(self):
        """Test all Production-Ready config sections are present in AppConfig."""
        config = AppConfig()

        # Check new sections exist
        assert hasattr(config, "personalization")
        assert hasattr(config, "ab_testing")
        assert hasattr(config, "tracing")
        assert hasattr(config, "migration")
        assert hasattr(config, "shadow_traffic")
        assert hasattr(config, "chaos")
        assert hasattr(config, "adaptive_k")
        assert hasattr(config, "incremental_facets")
        assert hasattr(config, "negative_cache")
        assert hasattr(config, "feature_flags")

        # Check they're the correct types
        assert isinstance(config.personalization, PersonalizationConfig)
        assert isinstance(config.ab_testing, ABTestingConfig)
        assert isinstance(config.tracing, TracingConfig)
        assert isinstance(config.migration, MigrationConfig)
        assert isinstance(config.shadow_traffic, ShadowTrafficConfig)
        assert isinstance(config.chaos, ChaosConfig)
        assert isinstance(config.adaptive_k, AdaptiveKConfig)
        assert isinstance(config.incremental_facets, IncrementalFacetsConfig)
        assert isinstance(config.negative_cache, NegativeCacheConfig)
        assert isinstance(config.feature_flags, FeatureFlags)

    def test_cached_settings_identity(self):
        """Test that get_settings() returns the same instance (cached)."""
        config1 = get_settings()
        config2 = get_settings()
        assert config1 is config2


class TestFeatureFlags:
    """Test FeatureFlags default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = FeatureFlags()

        # Critical phase flags
        assert config.vector_search_enabled is True
        assert config.rerank_enabled is True
        assert config.weighted_fusion_enabled is True
        assert config.pushdown_enabled is True
        assert config.adaptive_k_enabled is True
        assert config.throttle_enabled is True

        # Production-Ready phase flags
        assert config.personalization_enabled is True
        assert config.ab_testing_enabled is True
        assert config.diversify_enabled is True
        assert config.context_personalization_enabled is True
        assert config.tracing_enabled is True
        assert config.migration_framework_enabled is True
        assert config.shadow_traffic_enabled is False
        assert config.adaptive_k_enabled is True
        assert config.incremental_facets_enabled is True
        assert config.negative_cache_enabled is True
        assert config.asymmetric_indexing_enabled is True
        assert config.mixed_language_enabled is True  # PR-12

    def test_mixed_language_flag(self):
        """Test mixed language feature flag."""
        config = FeatureFlags(mixed_language_enabled=False)
        assert config.mixed_language_enabled is False


class TestMMRConfig:
    """Test MMRConfig default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""

        config = MMRConfig()

        assert config.default_lambda == 0.7
        assert config.adaptive_enabled is True
        assert config.diversity_threshold == 0.3
        assert config.lambda_step == 0.1
        assert config.min_lambda == 0.5

    def test_env_override(self):
        """Test environment variable override."""

        with pytest.raises(ValidationError):
            MMRConfig(default_lambda=1.5)  # Outside bounds

        with pytest.raises(ValidationError):
            MMRConfig(min_lambda=-0.1)  # Below 0


class TestLangIdConfig:
    """Test LangIdConfig default values and env override."""

    def test_default_values(self):
        """Test default values match PROD-PROMPTS.md."""
        config = LangIdConfig()

        assert config.fasttext_confidence_threshold == 0.7
        assert config.model_path is None
        assert config.auto_download is True
        assert config.fallback_language == "en"

    def test_env_override(self):
        """Test environment variable override."""
        with pytest.raises(ValidationError):
            LangIdConfig(fasttext_confidence_threshold=1.5)  # Outside bounds

        with pytest.raises(ValidationError):
            LangIdConfig(fasttext_confidence_threshold=-0.1)  # Below 0

    def test_custom_model_path(self):
        """Test custom model path configuration."""
        config = LangIdConfig(model_path="/custom/path/model.ftz")
        assert config.model_path == "/custom/path/model.ftz"

    def test_custom_fallback_language(self):
        """Test custom fallback language."""
        config = LangIdConfig(fallback_language="ru")
        assert config.fallback_language == "ru"

    def test_disable_auto_download(self):
        """Test disabling auto-download."""
        config = LangIdConfig(auto_download=False)
        assert config.auto_download is False


def get_settings():
    """Import AppConfig with proper path for testing."""
    from app.config import get_settings

    return get_settings()


# ===== PS-16: production config and DB/client pool/timeouts =====

_PROD_SECRET = "unique-secret-value-0123456789abcdef0123456789"


def _safe_prod_config(**overrides: object) -> AppConfig:
    """Build a valid prod AppConfig entirely from explicit nested configs."""
    params: dict[str, object] = {
        "environment": "prod",
        "debug": False,
        "grafana_password": _PROD_SECRET,
        "postgres": PostgresConfig(password=_PROD_SECRET),
        "redis": RedisConfig(password=_PROD_SECRET),
        "migration": MigrationConfig(
            snapshot_s3_access_key=_PROD_SECRET,
            snapshot_s3_secret_key=_PROD_SECRET,
        ),
        "search_events": SearchEventsConfig(
            hash_query_text=True,
            pii_hash_key=_PROD_SECRET,
            s3_access_key=_PROD_SECRET,
            s3_secret_key=_PROD_SECRET,
        ),
        "auth": AuthConfig(enabled=True, allow_anonymous_dev=False, key_pepper=_PROD_SECRET),
        "security": SecurityConfig(
            cors_origins=["https://example.com"],
            metrics_token=_PROD_SECRET,
        ),
        "qdrant": QdrantConfig(url="http://qdrant:6333", api_key=_PROD_SECRET),
    }
    params.update(overrides)
    return AppConfig(**params)


class TestPoolAndTimeoutConfig:
    """Postgres/Qdrant/Redis pool and timeout settings (PS-16)."""

    def test_postgres_defaults(self):
        cfg = PostgresConfig()
        assert cfg.pool_size == 10
        assert cfg.max_overflow == 20
        assert cfg.pool_timeout_seconds == 30
        assert cfg.pool_recycle_seconds == 1800
        assert cfg.pool_pre_ping is True
        assert cfg.connect_timeout_seconds == 5
        assert cfg.command_timeout_seconds == 30
        assert cfg.statement_timeout_ms == 30000

    def test_postgres_env_override_and_bounds(self, monkeypatch):
        monkeypatch.setenv("POSTGRES_POOL_SIZE", "25")
        monkeypatch.setenv("POSTGRES_STATEMENT_TIMEOUT_MS", "15000")
        cfg = PostgresConfig()
        assert cfg.pool_size == 25
        assert cfg.statement_timeout_ms == 15000

        with pytest.raises(ValidationError):
            PostgresConfig(pool_size=0)
        with pytest.raises(ValidationError):
            PostgresConfig(statement_timeout_ms=0)

    def test_qdrant_defaults_and_override(self, monkeypatch):
        assert QdrantConfig().timeout_seconds == 10
        assert QdrantConfig().search_timeout_seconds == 1.5
        monkeypatch.setenv("QDRANT_TIMEOUT_SECONDS", "20")
        monkeypatch.setenv("QDRANT_SEARCH_TIMEOUT_SECONDS", "2.5")
        cfg = QdrantConfig()
        assert cfg.timeout_seconds == 20
        assert cfg.search_timeout_seconds == 2.5

        with pytest.raises(ValidationError):
            QdrantConfig(timeout_seconds=0)

    def test_redis_defaults_and_override(self, monkeypatch):
        cfg = RedisConfig()
        assert cfg.socket_timeout_seconds == 5.0
        assert cfg.socket_connect_timeout_seconds == 2.0
        assert cfg.health_check_interval_seconds == 30
        assert cfg.retry_on_timeout is True

        monkeypatch.setenv("REDIS_SOCKET_TIMEOUT_SECONDS", "9.5")
        monkeypatch.setenv("REDIS_RETRY_ON_TIMEOUT", "false")
        cfg = RedisConfig()
        assert cfg.socket_timeout_seconds == 9.5
        assert cfg.retry_on_timeout is False

        with pytest.raises(ValidationError):
            RedisConfig(socket_connect_timeout_seconds=0)


class TestAppConfigProdValidation:
    """Fail-fast production validation (PS-01, PS-02, PS-03, PS-16)."""

    def test_valid_dev_and_staging_allow_defaults(self):
        for env in ("dev", "staging"):
            cfg = AppConfig(environment=env)
            cfg.validate_prod()

    def test_valid_prod_config_passes(self):
        cfg = _safe_prod_config()
        cfg.validate_prod()
        assert cfg.environment == "prod"
        assert cfg.debug is False

    def test_valid_prod_loopback_qdrant_without_api_key(self):
        cfg = _safe_prod_config(qdrant=QdrantConfig(url="http://localhost:6333"))
        cfg.validate_prod()

    @pytest.mark.parametrize(
        ("field", "overrides"),
        [
            ("DEBUG", {"debug": True}),
            ("POSTGRES_PASSWORD", {"postgres": PostgresConfig(password="")}),
            ("POSTGRES_PASSWORD", {"postgres": PostgresConfig(password="postgres")}),
            ("REDIS_PASSWORD", {"redis": RedisConfig(password="")}),
            ("REDIS_PASSWORD", {"redis": RedisConfig(password="redis")}),
            (
                "MIGRATION_SNAPSHOT_S3_ACCESS_KEY",
                {
                    "migration": MigrationConfig(
                        snapshot_s3_access_key="minioadmin",
                        snapshot_s3_secret_key=_PROD_SECRET,
                    )
                },
            ),
            (
                "MIGRATION_SNAPSHOT_S3_SECRET_KEY",
                {
                    "migration": MigrationConfig(
                        snapshot_s3_access_key=_PROD_SECRET,
                        snapshot_s3_secret_key="minioadmin",
                    )
                },
            ),
            (
                "SEARCH_EVENTS_S3_ACCESS_KEY",
                {"search_events": SearchEventsConfig(s3_access_key="minioadmin")},
            ),
            (
                "SEARCH_EVENTS_S3_SECRET_KEY",
                {"search_events": SearchEventsConfig(s3_secret_key="minioadmin")},
            ),
            ("AUTH_ENABLED", {"auth": AuthConfig(enabled=False, key_pepper=_PROD_SECRET)}),
            (
                "AUTH_ALLOW_ANONYMOUS_DEV",
                {"auth": AuthConfig(allow_anonymous_dev=True, key_pepper=_PROD_SECRET)},
            ),
            ("AUTH_KEY_PEPPER", {"auth": AuthConfig(key_pepper=DEV_KEY_PEPPER)}),
            (
                "SEARCH_EVENTS_HASH_QUERY_TEXT",
                {"search_events": SearchEventsConfig(hash_query_text=False)},
            ),
            ("PII_HASH_KEY", {"search_events": SearchEventsConfig(pii_hash_key=DEV_PII_HASH_KEY)}),
            ("QDRANT_API_KEY", {"qdrant": QdrantConfig(url="http://qdrant:6333")}),
            (
                "CORS_ORIGINS",
                {"security": SecurityConfig(cors_origins=["*"], metrics_token=_PROD_SECRET)},
            ),
            ("METRICS_TOKEN", {"security": SecurityConfig(cors_origins=["https://example.com"])}),
            ("GRAFANA_PASSWORD", {"grafana_password": "admin"}),
        ],
    )
    def test_prod_rejects_unsafe_settings_with_field_name(self, field, overrides):
        with pytest.raises(ValidationError) as exc_info:
            _safe_prod_config(**overrides)
        message = str(exc_info.value)
        assert field in message
        # Values of secrets are never printed, only field names.
        assert _PROD_SECRET not in message

    def test_prod_error_lists_all_problematic_fields_at_once(self):
        with pytest.raises(ValidationError) as exc_info:
            AppConfig(environment="prod")
        message = str(exc_info.value)
        for field in (
            "POSTGRES_PASSWORD",
            "REDIS_PASSWORD",
            "MIGRATION_SNAPSHOT_S3_ACCESS_KEY",
            "MIGRATION_SNAPSHOT_S3_SECRET_KEY",
            "SEARCH_EVENTS_S3_ACCESS_KEY",
            "SEARCH_EVENTS_S3_SECRET_KEY",
            "AUTH_KEY_PEPPER",
            "PII_HASH_KEY",
            "METRICS_TOKEN",
            "GRAFANA_PASSWORD",
        ):
            assert field in message

    def test_validate_prod_raises_runtime_error_with_field_names(self):
        cfg = _safe_prod_config()
        cfg.grafana_password = "admin"
        with pytest.raises(RuntimeError, match="GRAFANA_PASSWORD"):
            cfg.validate_prod()


class TestEngineAndClientsUseConfig:
    """Pool/timeout configuration is applied to engine and clients (PS-16)."""

    def test_create_engine_passes_pool_and_timeouts(self, monkeypatch):
        from app.db import session as db_session

        cfg = PostgresConfig()
        fake_settings = SimpleNamespace(debug=False, environment="prod", postgres=cfg)
        monkeypatch.setattr(db_session, "settings", fake_settings)
        with patch.object(db_session, "create_async_engine") as engine_factory:
            db_session.create_engine()
        engine_factory.assert_called_once()
        kwargs = engine_factory.call_args.kwargs
        assert kwargs["echo"] is False
        assert kwargs["pool_size"] == cfg.pool_size
        assert kwargs["max_overflow"] == cfg.max_overflow
        assert kwargs["pool_timeout"] == cfg.pool_timeout_seconds
        assert kwargs["pool_recycle"] == cfg.pool_recycle_seconds
        assert kwargs["pool_pre_ping"] is cfg.pool_pre_ping
        assert kwargs["connect_args"] == {
            "timeout": cfg.connect_timeout_seconds,
            "command_timeout": cfg.command_timeout_seconds,
            "server_settings": {
                "statement_timeout": str(cfg.statement_timeout_ms),
                "application_name": "oriahs",
            },
        }

    def test_create_engine_echo_never_enabled_in_prod(self, monkeypatch):
        from app.db import session as db_session

        fake_settings = SimpleNamespace(debug=True, environment="prod", postgres=PostgresConfig())
        monkeypatch.setattr(db_session, "settings", fake_settings)
        with patch.object(db_session, "create_async_engine") as engine_factory:
            db_session.create_engine()
        assert engine_factory.call_args.kwargs["echo"] is False

    def test_real_engine_pool_inspection(self, monkeypatch):
        from app.db import session as db_session

        cfg = PostgresConfig(pool_size=7, max_overflow=3)
        monkeypatch.setattr(
            db_session, "settings", SimpleNamespace(debug=False, environment="dev", postgres=cfg)
        )
        engine = db_session.create_engine()
        pool = engine.pool
        assert pool.size() == 7
        assert pool._max_overflow == 3
        assert pool._timeout == cfg.pool_timeout_seconds
        assert pool._recycle == cfg.pool_recycle_seconds
        assert pool._pre_ping is True

    def test_redis_client_pool_uses_timeouts(self, monkeypatch):
        from app.db import redis_client

        cfg = RedisConfig(
            pool_size=12,
            socket_timeout_seconds=4.0,
            socket_connect_timeout_seconds=1.5,
            health_check_interval_seconds=15,
            retry_on_timeout=False,
        )
        monkeypatch.setattr(redis_client, "settings", SimpleNamespace(redis=cfg))
        redis_client.get_redis_client.cache_clear()
        with patch.object(redis_client.aioredis, "ConnectionPool") as pool_factory:
            redis_client.get_redis_client()
        kwargs = pool_factory.from_url.call_args.kwargs
        assert kwargs["max_connections"] == 12
        assert kwargs["socket_timeout"] == 4.0
        assert kwargs["socket_connect_timeout"] == 1.5
        assert kwargs["health_check_interval"] == 15
        assert kwargs["retry_on_timeout"] is False
        redis_client.get_redis_client.cache_clear()

    def test_qdrant_clients_use_timeout(self, monkeypatch):
        from app.search import qdrant_client

        cfg = QdrantConfig(url="http://qdrant:6333", api_key=_PROD_SECRET, timeout_seconds=17)
        monkeypatch.setattr(qdrant_client, "settings", SimpleNamespace(qdrant=cfg))
        qdrant_client.get_qdrant_client.cache_clear()
        qdrant_client.get_async_qdrant_client.cache_clear()
        with (
            patch.object(qdrant_client, "QdrantClient") as sync_cls,
            patch.object(qdrant_client, "AsyncQdrantClient") as async_cls,
        ):
            qdrant_client.get_qdrant_client()
            qdrant_client.get_async_qdrant_client()
        expected = {"url": cfg.url, "timeout": 17, "api_key": _PROD_SECRET}
        assert sync_cls.call_args.kwargs == expected
        assert async_cls.call_args.kwargs == expected
        qdrant_client.get_qdrant_client.cache_clear()
        qdrant_client.get_async_qdrant_client.cache_clear()
