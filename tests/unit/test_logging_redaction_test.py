"""Unit tests for PII/secret redaction in structlog and stdlib logs (PS-03)."""

import io
import json
import logging
import sys
from unittest.mock import patch

from app.config import FeatureFlags, TracingConfig
from app.observability.logging import get_logger, setup_logging
from app.observability.tracing import setup_tracing

SECRET_QUERY = "секретный запрос"


def _capture_logs(action) -> str:
    buf = io.StringIO()
    old_stdout = sys.stdout
    sys.stdout = buf
    try:
        action()
    finally:
        sys.stdout = old_stdout
    return buf.getvalue()


class TestStructlogRedaction:
    def test_query_not_in_structlog_output(self):
        setup_logging(level="DEBUG")
        output = _capture_logs(
            lambda: get_logger("test.privacy").info("search", query=SECRET_QUERY)
        )
        entry = json.loads(output.strip())
        assert SECRET_QUERY not in output
        assert entry["query"] == "[REDACTED]"

    def test_all_sensitive_keys_redacted(self):
        setup_logging(level="DEBUG")
        sensitive = {
            "query_text": SECRET_QUERY,
            "title": "Private title",
            "content": "Private body",
            "profile_vector": [0.1, 0.2, 0.3],
            "authorization": "Bearer super-secret",
            "x-api-key": "key-12345",
            "api_key": "key-67890",
            "password": "hunter2",
            "secret": "s3-crd",
            "token": "tok-xyz",
        }
        output = _capture_logs(
            lambda: get_logger("test.privacy").warning("event with pii", **sensitive)
        )
        entry = json.loads(output.strip())
        for key, value in sensitive.items():
            assert entry[key] == "[REDACTED]"
            assert str(value) not in output
        assert entry["event"] == "event with pii"

    def test_exception_traceback_scrubbed(self):
        setup_logging(level="DEBUG")

        def log_exception():
            try:
                raise RuntimeError(f"query='{SECRET_QUERY}' failed")
            except RuntimeError:
                get_logger("test.privacy").exception("query failed")

        output = _capture_logs(log_exception)
        assert SECRET_QUERY not in output

    def test_redaction_persists_after_setup_tracing(self):
        setup_logging(level="DEBUG")
        buf = io.StringIO()
        old_stderr = sys.stderr
        sys.stderr = buf
        try:
            with (
                patch("app.observability.tracing.FastAPIInstrumentor"),
                patch("app.observability.tracing.RedisInstrumentor"),
            ):
                setup_tracing(
                    object(),
                    TracingConfig(),
                    FeatureFlags(tracing_enabled=True),
                )
            get_logger("test.tracing.privacy").info("search", query=SECRET_QUERY)
        finally:
            sys.stderr = old_stderr
        assert SECRET_QUERY not in buf.getvalue()


class TestStdlibLogRedaction:
    def test_root_filter_masks_extra_and_args(self):
        setup_logging(level="DEBUG")
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        handler.setFormatter(
            logging.Formatter("%(message)s request_id=%(request_id)s query_text=%(query_text)s")
        )
        root = logging.getLogger()
        old_level = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(handler)
        try:
            logging.getLogger("app.test.privacy").info(
                "query=%s", SECRET_QUERY, extra={"query_text": SECRET_QUERY, "request_id": "r-1"}
            )
        finally:
            root.removeHandler(handler)
            root.setLevel(old_level)
        output = buf.getvalue()
        assert SECRET_QUERY not in output
        assert "r-1" in output
        assert "[REDACTED]" in output

    def test_filter_is_idempotent(self):
        setup_logging(level="INFO")
        setup_logging(level="INFO")
        filters = [
            f for f in logging.getLogger().filters if f.__class__.__name__ == "_PIIRedactionFilter"
        ]
        assert len(filters) == 1
