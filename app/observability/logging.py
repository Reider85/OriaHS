"""Structured JSON logging setup (ARCHITECT §11.4, P-15).

Provides ``setup_logging()`` to configure structlog into a unified
JSON output with contextvars-injected ``request_id``, ``tenant_id``, and
``trace_id`` fields.  ``get_logger(name)`` returns a structlog-bound logger
that automatically merges these context fields into every log entry.

The ``trace_id`` is a placeholder equal to ``request_id``; it will be
replaced by a real OTel trace ID in Production-Ready (ARCHITECT §11.2).
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from collections.abc import Mapping, MutableMapping
from datetime import UTC, datetime
from types import TracebackType
from typing import Any

import structlog

from app.utils.pii import redact_event_dict, redact_log_record

request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")
tenant_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("tenant_id", default="")
trace_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="")


def _redact_processor(
    logger: Any, method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Structlog processor masking PII and secrets (PS-03)."""
    return redact_event_dict(event_dict)


class _PIIRedactionFilter(logging.Filter):
    """Stdlib logging filter masking PII and secrets in LogRecords (PS-03)."""

    def filter(self, record: logging.LogRecord) -> bool:
        redact_log_record(record)
        return True


_original_make_record = logging.Logger.makeRecord
_record_hook_installed = False


def _redacting_make_record(
    self: logging.Logger,
    name: str,
    level: int,
    fn: str,
    lno: int,
    msg: object,
    args: tuple[object, ...] | Mapping[str, object],
    exc_info: tuple[type[BaseException], BaseException, TracebackType | None]
    | tuple[None, None, None]
    | None,
    func: str | None = None,
    extra: Mapping[str, object] | None = None,
    sinfo: str | None = None,
) -> logging.LogRecord:
    """Redact stdlib LogRecords after extras are attached and before any handler sees them."""
    record = _original_make_record(
        self, name, level, fn, lno, msg, args, exc_info, func, extra, sinfo
    )
    redact_log_record(record)
    return record


def _json_renderer(logger: Any, method_name: str, event_dict: MutableMapping[str, Any]) -> str:
    """Render the event dict as a single-line JSON string."""
    event_dict["timestamp"] = datetime.now(UTC).isoformat()
    event_dict["level"] = method_name.upper()
    event_dict["request_id"] = request_id_ctx.get("")
    event_dict["tenant_id"] = tenant_id_ctx.get("")

    # Use real OTel trace_id if available, fallback to placeholder
    try:
        from opentelemetry import trace

        current_span = trace.get_current_span()
        if current_span and current_span.get_span_context().trace_id:
            # Format as 32-char hex string (OTel format)
            event_dict["trace_id"] = f"{current_span.get_span_context().trace_id:032x}"
        else:
            event_dict["trace_id"] = trace_id_ctx.get("")
    except Exception:
        # Fallback to contextvar if OTel not available
        event_dict["trace_id"] = trace_id_ctx.get("")

    return json.dumps(event_dict, default=str, ensure_ascii=False)


def setup_logging(level: str = "INFO") -> None:
    """Configure structlog for structured JSON output.

    Call once at application startup (``create_app()`` or CLI ``__main__``).
    """
    # Most application modules use stdlib logging.getLogger. Filters on the
    # root logger do not see records propagated from children, so install an
    # idempotent makeRecord hook that redacts after extras are attached (PS-03).
    global _record_hook_installed
    if not _record_hook_installed:
        logging.Logger.makeRecord = _redacting_make_record  # type: ignore[method-assign]
        _record_hook_installed = True
    root_logger = logging.getLogger()
    if not any(isinstance(f, _PIIRedactionFilter) for f in root_logger.filters):
        root_logger.addFilter(_PIIRedactionFilter())

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            _redact_processor,
            _json_renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str = "") -> Any:
    """Return a structlog logger bound to *name*.

    Every log entry will automatically include ``request_id``, ``tenant_id``,
    and ``trace_id`` from the current contextvars.
    """
    return structlog.get_logger(name)


__all__ = [
    "get_logger",
    "request_id_ctx",
    "setup_logging",
    "tenant_id_ctx",
    "trace_id_ctx",
]
