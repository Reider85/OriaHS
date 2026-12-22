"""Unit tests for keyed query hashing and PII redaction (PS-03)."""

import hashlib
import hmac
import logging

import pytest
from pydantic import SecretStr

from app.utils.pii import (
    REDACTED,
    hash_query,
    is_sensitive_key,
    normalize_query,
    redact_event_dict,
    redact_log_record,
)


class TestHashQuery:
    def test_stable_digest_format(self):
        digest = hash_query("секретный запрос", SecretStr("a-strong-test-key-0123456789abcdef"))
        assert digest.startswith("sha256:")
        assert len(digest) == len("sha256:") + 64
        assert all(c in "0123456789abcdef" for c in digest[7:])

    def test_same_query_same_digest(self):
        key = "a-strong-test-key-0123456789abcdef"
        first = hash_query("bge-m3 hybrid search", key)
        second = hash_query("bge-m3 hybrid search", key)
        assert first == second

    def test_normalization_stability(self):
        key = "a-strong-test-key-0123456789abcdef"
        assert hash_query("  BGE   M3 \n Search ", key) == hash_query("bge m3 search", key)
        # NFC / NFD composition equivalence
        assert hash_query("café", key) == hash_query("café", key)

    def test_different_queries_different_digest(self):
        key = "a-strong-test-key-0123456789abcdef"
        assert hash_query("query A", key) != hash_query("query B", key)

    def test_keyed_hmac_not_plain_sha256(self):
        key = "a-strong-test-key-0123456789abcdef"
        digest = hash_query("test query", key)
        normalized = normalize_query("test query").encode("utf-8")
        expected = "sha256:" + hmac.new(key.encode(), normalized, hashlib.sha256).hexdigest()
        assert digest == expected
        assert digest != "sha256:" + hashlib.sha256(normalized).hexdigest()

    def test_different_keys_different_digest(self):
        query = "same query"
        assert hash_query(query, "key-one-0123456789abcdef0123456789") != hash_query(
            query, "key-two-0123456789abcdef0123456789"
        )

    def test_empty_key_rejected(self):
        with pytest.raises(ValueError, match="PII_HASH_KEY"):
            hash_query("test query", "")
        with pytest.raises(ValueError, match="PII_HASH_KEY"):
            hash_query("test query", SecretStr(""))


class TestSensitiveKeyDetection:
    @pytest.mark.parametrize(
        "key",
        [
            "query",
            "query_text",
            "Query",
            "x-api-key",
            "x_api_key",
            "api_key",
            "authorization",
            "password",
            "s3_secret_key",
            "token",
            "title",
            "content",
            "profile_vector",
        ],
    )
    def test_sensitive_keys_masked(self, key):
        assert is_sensitive_key(key) is True

    @pytest.mark.parametrize(
        "key",
        ["request_id", "tenant_id", "trace_id", "query_lang", "query_hash", "query_len"],
    )
    def test_safe_keys_kept(self, key):
        assert is_sensitive_key(key) is False


class TestRedaction:
    def test_event_dict_recursive(self):
        event = {
            "event": "search",
            "query": "секретный запрос",
            "nested": {"query_text": "sonic secret", "safe": 42},
            "items": [{"content": "doc body", "token": "tok-123"}],
            "query_lang": "ru",
        }
        redact_event_dict(event)
        assert event["query"] == REDACTED
        assert event["nested"]["query_text"] == REDACTED
        assert event["nested"]["safe"] == 42
        assert event["items"][0]["content"] == REDACTED
        assert event["items"][0]["token"] == REDACTED
        assert event["query_lang"] == "ru"
        assert "секретный запрос" not in str(event)
        assert "sonic secret" not in str(event)
        assert "doc body" not in str(event)

    def test_free_form_message_scrubbed(self):
        event = {"event": "Failed: query='секретный запрос' and password=hunter2"}
        redact_event_dict(event)
        assert "секретный запрос" not in event["event"]
        assert "hunter2" not in event["event"]

    def test_stdlib_log_record(self):
        record = logging.LogRecord(
            name="test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="query=%s",
            args=("секретный запрос",),
            exc_info=None,
        )
        record.query_text = "секретный запрос"  # type: ignore[attr-defined]
        record.request_id = "req-123"  # type: ignore[attr-defined]
        redact_log_record(record)
        rendered = record.getMessage()
        assert "секретный запрос" not in rendered
        assert record.query_text == REDACTED  # type: ignore[attr-defined]
        assert record.request_id == "req-123"  # type: ignore[attr-defined]
