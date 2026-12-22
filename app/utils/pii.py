"""Privacy helpers: keyed query hashing and PII redaction (PS-03, ARCHITECT §10.4).

Search queries are PII. ``hash_query`` produces a stable, irreversible
HMAC-SHA256 digest under ``PII_HASH_KEY`` so search/click events can still be
correlated without storing raw text. ``redact_event_dict`` and
``redact_log_record`` scrub sensitive fields before logs or traces leave the
process — including under DEBUG.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import unicodedata
from collections.abc import MutableMapping
from typing import Any

from pydantic import SecretStr

REDACTED = "[REDACTED]"

# Keys explicitly forbidden in logs and span attributes (PS-03).
SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "query",
        "query_text",
        "title",
        "content",
        "profile_vector",
        "authorization",
        "x-api-key",
        "x_api_key",
        "api_key",
        "password",
        "secret",
        "token",
    }
)

# Safe companions of sensitive keys (language, length, hash are allowed in traces).
SAFE_KEYS: frozenset[str] = frozenset(
    {
        "query_lang",
        "query_hash",
        "query_len",
        "query_length",
        "content_type",
        "content_length",
        "profile_version",
    }
)

_SENSITIVE_TOKENS: frozenset[str] = frozenset(
    {"query", "title", "content", "vector", "password", "secret", "token", "authorization"}
)

# Scrub "key=value" / "key: value" fragments embedded in free-form messages
# (e.g. SQL errors with bound parameters or formatted log strings).
_SENSITIVE_FRAGMENT = re.compile(
    r"(?i)\b("
    + "|".join(re.escape(key) for key in sorted(SENSITIVE_KEYS, key=len, reverse=True))
    + r")\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;}\]]+)"
)

_STDLIB_RECORD_ATTRS: frozenset[str] = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


def normalize_query(text: str) -> str:
    """Normalize a query for stable HMAC digests across clients and encodings.

    Applies Unicode NFC normalization, casefolding and whitespace collapsing.
    """
    collapsed = " ".join(unicodedata.normalize("NFC", text).casefold().split())
    return collapsed


def hash_query(query_text: str, key: SecretStr | str) -> str:
    """Return ``sha256:<hex>`` keyed HMAC-SHA256 digest of *query_text*.

    The same normalized query under the same key always yields the same digest;
    there is no per-call salt. A missing key is a configuration error.
    """
    secret = key.get_secret_value() if isinstance(key, SecretStr) else key
    if not secret:
        raise ValueError("PII_HASH_KEY must not be empty")
    digest = hmac.new(
        secret.encode("utf-8"),
        normalize_query(query_text).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"sha256:{digest}"


def is_sensitive_key(key: Any) -> bool:
    """Whether a log/span attribute name must be masked."""
    normalized = str(key).lower().replace("-", "_")
    if normalized in SAFE_KEYS:
        return False
    if normalized in SENSITIVE_KEYS or normalized.replace("_", "-") in SENSITIVE_KEYS:
        return True
    return bool(set(normalized.split("_")) & _SENSITIVE_TOKENS)


def _scrub_str(value: str) -> str:
    return _SENSITIVE_FRAGMENT.sub(lambda match: f"{match.group(1)}={REDACTED}", value)


def redact_value(value: Any) -> Any:
    """Recursively redact sensitive keys and embedded key=value fragments."""
    if isinstance(value, MutableMapping):
        return redact_event_dict(value)
    if isinstance(value, dict):
        return {k: REDACTED if is_sensitive_key(k) else redact_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)
    if isinstance(value, str):
        return _scrub_str(value)
    return value


def redact_event_dict(event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """Mask sensitive fields in a structlog event dict (in place)."""
    for key, value in list(event_dict.items()):
        if is_sensitive_key(key):
            event_dict[key] = REDACTED
        else:
            event_dict[key] = redact_value(value)
    return event_dict


def redact_log_record(record: logging.LogRecord) -> None:
    """Mask sensitive fields in a stdlib ``LogRecord`` (in place)."""
    # Resolve %-formatting first so secrets passed via args are scrubbed too,
    # and so rewriting msg cannot break subsequent getMessage() calls.
    try:
        message = record.getMessage()
    except Exception:
        message = str(record.msg)
    record.msg = _scrub_str(message)
    record.args = ()
    if record.exc_info:
        import traceback

        try:
            # Formatter prefers exc_text over exc_info; scrub it before handlers render it.
            record.exc_text = _scrub_str("".join(traceback.format_exception(*record.exc_info)))
        except Exception:
            record.exc_info = None
    for key, value in list(record.__dict__.items()):
        if key == "message":
            record.__dict__[key] = _scrub_str(str(value))
        elif key in _STDLIB_RECORD_ATTRS:
            continue
        elif is_sensitive_key(key):
            record.__dict__[key] = REDACTED
        else:
            record.__dict__[key] = redact_value(value)


__all__ = [
    "REDACTED",
    "SENSITIVE_KEYS",
    "hash_query",
    "is_sensitive_key",
    "normalize_query",
    "redact_event_dict",
    "redact_log_record",
    "redact_value",
]
