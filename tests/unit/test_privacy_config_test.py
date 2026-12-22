"""Unit tests for privacy configuration and production validation (PS-03)."""

import pytest

from app.config import (
    DEV_PII_HASH_KEY,
    AppConfig,
    AuthConfig,
    SearchEventsConfig,
    SecurityConfig,
)
from app.utils.pii import hash_query


class TestSearchEventsPrivacyConfig:
    def test_hash_query_text_default_true(self):
        config = SearchEventsConfig()
        assert config.hash_query_text is True
        assert config.pii_hash_key.get_secret_value() == DEV_PII_HASH_KEY

    def test_pii_hash_key_env_alias(self, monkeypatch):
        key = "explicit-env-pii-key-0123456789abcdef"
        monkeypatch.setenv("PII_HASH_KEY", key)
        config = SearchEventsConfig()
        assert config.pii_hash_key.get_secret_value() == key
        assert hash_query("hello", config.pii_hash_key) == hash_query("hello", key)

    def test_prefixed_pii_hash_key_env_alias(self, monkeypatch):
        key = "prefixed-env-pii-key-0123456789abcdef"
        monkeypatch.setenv("SEARCH_EVENTS_PII_HASH_KEY", key)
        config = SearchEventsConfig()
        assert config.pii_hash_key.get_secret_value() == key

    def test_hash_query_text_env_override(self, monkeypatch):
        monkeypatch.setenv("SEARCH_EVENTS_HASH_QUERY_TEXT", "false")
        assert SearchEventsConfig().hash_query_text is False


class TestProdValidation:
    def test_prod_rejects_unhashed_queries(self):
        config = SearchEventsConfig(
            hash_query_text=False, pii_hash_key="strong-secret-key-0123456789abcdef"
        )
        with pytest.raises(RuntimeError, match="SEARCH_EVENTS_HASH_QUERY_TEXT"):
            config.validate_prod(environment="prod")

    def test_prod_rejects_dev_default_key(self):
        config = SearchEventsConfig(hash_query_text=True)
        with pytest.raises(RuntimeError, match="PII_HASH_KEY"):
            config.validate_prod(environment="production")

    def test_prod_rejects_short_key(self):
        config = SearchEventsConfig(hash_query_text=True, pii_hash_key="too-short")
        with pytest.raises(RuntimeError, match="PII_HASH_KEY"):
            config.validate_prod(environment="prod")

    def test_prod_accepts_explicit_key_and_hashing(self):
        config = SearchEventsConfig(
            hash_query_text=True, pii_hash_key="strong-secret-key-0123456789abcdef"
        )
        config.validate_prod(environment="prod")

    def test_dev_allows_unhashed_queries(self):
        config = SearchEventsConfig(hash_query_text=False)
        config.validate_prod(environment="dev")
        config.validate_prod(environment="staging")

    def test_app_config_validate_prod_wires_search_events(self):
        app_config = AppConfig()
        app_config.environment = "prod"
        app_config.auth = AuthConfig(
            enabled=True, allow_anonymous_dev=False, key_pepper="strong-auth-key-0123456789abcdef"
        )
        app_config.security = SecurityConfig(metrics_token="metrics-secret")
        app_config.search_events = SearchEventsConfig(hash_query_text=False)
        with pytest.raises(RuntimeError, match="SEARCH_EVENTS_HASH_QUERY_TEXT"):
            app_config.validate_prod()
