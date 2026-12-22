"""Unit tests for OpenTelemetry distributed tracing (PR-06).

Verifies that:
- setup_tracing initializes OTel SDK with correct configuration
- span context manager creates spans with attributes
- trace_id is properly generated and correlated with logs
- user_id hashing works for privacy
- tracing_enabled=False disables spans (no-op)
- OTel metrics counters increment correctly
"""

import hashlib
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from fastapi import FastAPI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.config import FeatureFlags, RerankerConfig, TracingConfig
from app.observability import metrics
from app.observability.tracing import (
    CountingSpanExporter,
    _PIISafeSpanProcessor,
    hash_user_id,
    setup_tracing,
    span,
)


def _recording_tracer():
    """Return a tracer backed by a real SDK provider (recording spans)."""
    provider = TracerProvider()
    return provider.get_tracer("test")


def _capture_tracer(tracer_obj, name: str) -> InMemorySpanExporter:
    """Redirect a module-level ProxyTracer to an isolated recording tracer."""
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer_obj._real_tracer = provider.get_tracer(name)
    return exporter


@pytest.fixture
def mock_app():
    """Mock FastAPI application."""
    return MagicMock(spec=FastAPI)


@pytest.fixture
def mock_tracer_provider():
    """Mock OTel TracerProvider."""
    return MagicMock(spec=TracerProvider)


@pytest.fixture
def mock_exporter():
    """Mock OTLP SpanExporter."""
    return MagicMock()


@pytest.fixture
def mock_fastapi_instrumentor():
    """Mock FastAPIInstrumentor."""
    with patch("app.observability.tracing.FastAPIInstrumentor") as mock:
        yield mock


@pytest.fixture
def mock_redis_instrumentor():
    """Mock RedisInstrumentor."""
    with patch("app.observability.tracing.RedisInstrumentor") as mock:
        yield mock


@pytest.fixture
def mock_logging_handler():
    """Mock OTel LoggingHandler."""
    with patch("app.observability.tracing.LoggingHandler") as mock:
        yield mock


def test_hash_user_id():
    """Test user_id hashing for privacy."""
    # Test UUID
    uuid_str = "123e4567-e89b-12d3-a456-426614174000"
    hashed = hash_user_id(uuid_str)
    expected = hashlib.sha256(uuid_str.encode()).hexdigest()
    assert hashed == expected
    assert len(hashed) == 64  # SHA256 hex length

    # Test None
    assert hash_user_id(None) == hashlib.sha256(b"").hexdigest()

    # Test string
    assert hash_user_id("test_user") == hashlib.sha256(b"test_user").hexdigest()


def test_setup_tracing_disabled(mock_app, mock_fastapi_instrumentor, mock_redis_instrumentor):
    """Test that tracing setup is skipped when disabled."""
    config = TracingConfig()
    feature_flags = FeatureFlags(tracing_enabled=False)

    setup_tracing(mock_app, config, feature_flags)

    # Verify instrumentations were not called
    mock_fastapi_instrumentor.return_value.instrument_app.assert_not_called()
    mock_redis_instrumentor.return_value.instrument.assert_not_called()


def test_setup_tracing_enabled(mock_app, mock_fastapi_instrumentor, mock_redis_instrumentor):
    """Test that tracing setup works when enabled."""
    config = TracingConfig(
        otel_endpoint="http://test-collector:4317",
        sample_rate=0.1,
    )
    feature_flags = FeatureFlags(tracing_enabled=True)

    setup_tracing(mock_app, config, feature_flags)

    # Verify instrumentations were called
    mock_fastapi_instrumentor.return_value.instrument_app.assert_called_once()
    mock_redis_instrumentor.return_value.instrument.assert_called_once()


def test_span_context_manager():
    """Test span context manager creates and ends spans."""
    tracer = _recording_tracer()

    with span(tracer, "test.span", attributes={"key": "value"}) as span_obj:
        assert span_obj is not None
        assert span_obj.name == "test.span"
        span_obj.set_attribute("test_attr", "test_value")

    # Span should be ended after context exit
    assert span_obj.is_recording() is False


def test_span_context_manager_no_attributes():
    """Test span context manager without attributes."""
    tracer = _recording_tracer()

    with span(tracer, "test.span") as span_obj:
        assert span_obj is not None
        assert span_obj.name == "test.span"


@pytest.mark.asyncio
async def test_embed_query_span():
    """Test that embed_query creates a span."""
    from app.embedding import service as embedding_module
    from app.embedding.service import EmbeddingService

    # Mock the cache to return None (cache miss)
    with patch.object(EmbeddingService, "embed_texts") as mock_embed:
        mock_embed.return_value = np.array([[0.1, 0.2, 0.3]])

        exporter = _capture_tracer(embedding_module.tracer, "embedding.service")
        service = EmbeddingService()

        await service.embed_query("test query")

        span_names = [span.name for span in exporter.get_finished_spans()]
        assert "embedding.query" in span_names


@pytest.mark.asyncio
async def test_rerank_span():
    """Test that rerank creates a span."""
    import uuid

    from app.reranker import service as reranker_module
    from app.reranker.schemas import RerankCandidate
    from app.reranker.service import RerankerService

    exporter = _capture_tracer(reranker_module.tracer, "reranker.service")
    service = RerankerService(config=RerankerConfig(mock_mode=True))

    candidates = [RerankCandidate(doc_id=uuid.uuid4(), text="test", score=0.5)]
    await service.rerank("query", candidates)

    rerank_spans = [s for s in exporter.get_finished_spans() if s.name == "rerank"]
    assert len(rerank_spans) == 1
    assert rerank_spans[0].attributes.get("device") == "cpu"


def test_counting_span_exporter_increment():
    """Test that CountingSpanExporter increments Prometheus counters."""
    mock_wrapped = MagicMock()
    mock_wrapped.export.return_value = 0  # Success

    exporter = CountingSpanExporter(mock_wrapped, "test-job")
    before = metrics.otel_spans_exported_total.labels(job="test-job")._value.get()

    # Mock spans
    spans = [MagicMock(), MagicMock()]

    # Export should increment counter and delegate
    result = exporter.export(spans)

    # Verify counter was incremented
    after = metrics.otel_spans_exported_total.labels(job="test-job")._value.get()
    assert after == before + 2

    # Verify delegation
    mock_wrapped.export.assert_called_once_with(spans)
    assert result == 0


def test_counting_span_exporter_error():
    """Test that CountingSpanExporter handles errors."""
    mock_wrapped = MagicMock()
    mock_wrapped.export.side_effect = RuntimeError("Test error")

    exporter = CountingSpanExporter(mock_wrapped, "test-job")
    metric = metrics.otel_export_errors_total.labels(job="test-job", error_type="RuntimeError")
    before = metric._value.get()

    # Mock spans
    spans = [MagicMock()]

    # Export should raise and increment error counter
    with pytest.raises(RuntimeError):
        exporter.export(spans)

    # Verify error counter was incremented
    assert metric._value.get() == before + 1


def test_counting_span_exporter_shutdown():
    """Test that CountingSpanExporter shutdowns wrapped exporter."""
    mock_wrapped = MagicMock()

    exporter = CountingSpanExporter(mock_wrapped, "test-job")
    exporter.shutdown()

    mock_wrapped.shutdown.assert_called_once()


def test_metrics_integration():
    """Test that metrics are properly integrated."""
    # Verify the new metrics exist
    assert hasattr(metrics, "otel_spans_exported_total")
    assert hasattr(metrics, "otel_export_errors_total")

    # Verify they're counters
    assert hasattr(metrics.otel_spans_exported_total, "inc")
    assert hasattr(metrics.otel_export_errors_total, "inc")


def test_tracer_provider_initialization():
    """Test that tracer provider is properly initialized with sampling."""
    config = TracingConfig(sample_rate=0.5)
    feature_flags = FeatureFlags(tracing_enabled=True)

    with (
        patch("app.observability.tracing.TracerProvider") as mock_provider,
        patch("app.observability.tracing.OTLPSpanExporter") as mock_exporter,
        patch("app.observability.tracing.BatchSpanProcessor") as mock_processor,
    ):
        mock_provider.return_value = MagicMock()
        mock_exporter.return_value = MagicMock()
        mock_processor.return_value = MagicMock()

        setup_tracing(MagicMock(), config, feature_flags)

        # Verify provider was created with correct sampling
        mock_provider.assert_called_once()

        args, kwargs = mock_provider.call_args
        assert "sampler" in kwargs

        # Verify processor was added
        mock_provider.return_value.add_span_processor.assert_called_once()


def test_logging_handler_setup():
    """Test that OTel logging handler is set up."""
    config = TracingConfig()
    feature_flags = FeatureFlags(tracing_enabled=True)

    import logging as real_logging

    with (
        patch("app.observability.tracing.stdlib_logging") as mock_logging,
        patch("app.observability.tracing.structlog"),
    ):
        mock_logging.INFO = real_logging.INFO
        mock_logging.getLogger.return_value.getEffectiveLevel.return_value = real_logging.INFO

        setup_tracing(MagicMock(), config, feature_flags)

        # Verify logging handler was added to root logger
        mock_logging.getLogger.return_value.addHandler.assert_called_once()


def test_structlog_processor_added():
    """Test that OTel log processor is added to structlog."""
    config = TracingConfig()
    feature_flags = FeatureFlags(tracing_enabled=True)

    with patch("app.observability.tracing.structlog") as mock_structlog:
        setup_tracing(MagicMock(), config, feature_flags)

        # Verify OTel processor was added
        processors = mock_structlog.configure.call_args[1]["processors"]
        assert any("otel_log_processor" in str(p) for p in processors)


class TestTracingIntegration:
    """Integration tests for tracing components."""

    def test_trace_id_format(self):
        """Test that trace_id is 32-char hex string."""
        tracer = _recording_tracer()

        with span(tracer, "test.span") as span_obj:
            # OTel trace_id is uint64, format as 32-char hex
            trace_id_hex = f"{span_obj.get_span_context().trace_id:032x}"
            assert len(trace_id_hex) == 32
            assert all(c in "0123456789abcdef" for c in trace_id_hex)

    def test_parent_child_spans(self):
        """Test that parent-child span relationships work."""
        tracer = _recording_tracer()

        with span(tracer, "parent") as parent:
            with span(tracer, "child") as child:
                # Child should have parent context
                assert child.parent.span_id == parent.get_span_context().span_id
                assert child.parent.trace_id == parent.get_span_context().trace_id

    def test_span_attributes_types(self):
        """Test that span attributes are properly typed."""
        tracer = _recording_tracer()

        attributes = {
            "string": "test",
            "int": 42,
            "float": 3.14,
            "bool": True,
            "none": None,
        }

        with span(tracer, "test", attributes=attributes) as span_obj:
            # Verify attributes are set
            assert span_obj.attributes["string"] == "test"
            assert span_obj.attributes["int"] == 42
            assert span_obj.attributes["float"] == 3.14
            assert span_obj.attributes["bool"] is True
            assert span_obj.attributes["none"] is None


class TestTracingPIIRedaction:
    """Spans must never carry raw query, content or secrets (PS-03)."""

    def test_span_strips_sensitive_attributes_and_resolves_callables(self):
        provider = TracerProvider()
        exporter = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        tracer = provider.get_tracer("test.privacy")

        with span(
            tracer,
            "search.request",
            attributes={
                "query": "секретный запрос",
                "query_text": "секретный запрос",
                "content": "private document body",
                "authorization": "Bearer secret",
                "query_len": 17,
                "query_lang": "ru",
                "query_hash": "sha256:deadbeef",
                "cold_start": lambda: True,
            },
        ):
            pass

        attrs = exporter.get_finished_spans()[0].attributes or {}
        assert "query" not in attrs
        assert "query_text" not in attrs
        assert "content" not in attrs
        assert "authorization" not in attrs
        assert attrs["query_len"] == 17
        assert attrs["query_lang"] == "ru"
        assert attrs["query_hash"] == "sha256:deadbeef"
        assert attrs["cold_start"] is True
        assert "секретный запрос" not in str(attrs)

    def test_safe_span_processor_scrubs_url_and_late_attributes(self):
        provider = TracerProvider()
        exporter = InMemorySpanExporter()
        provider.add_span_processor(_PIISafeSpanProcessor(SimpleSpanProcessor(exporter)))
        tracer = provider.get_tracer("test.privacy")

        with tracer.start_as_current_span(
            "http.request",
            attributes={"http.url": "http://localhost/search?q=секретный+запрос"},
        ) as span_obj:
            span_obj.set_attribute("query", "секретный запрос")

        attrs = exporter.get_finished_spans()[0].attributes or {}
        assert attrs["http.url"] == "http://localhost/search"
        assert attrs["query"] == "[REDACTED]"
        assert "секретный" not in str(attrs)
