"""Unit tests for Prometheus metrics (P-15, C-12 Critical, PR-06 Tracing, ARCHITECT §11.1).

Verifies that all 34 metrics (7 MVP + 15 Critical + 3 extras + 2 B-09 + 5 PR-07 + 2 OTel) are registered in the default
Prometheus registry and that increment/observe operations update the exposed values.
"""

from __future__ import annotations

import json
from pathlib import Path

import prometheus_client
import pytest
import yaml

from app.observability import metrics


@pytest.fixture(autouse=True)
def _reset_metrics() -> None:  # type: ignore[misc]
    """Reset all metric values between tests to avoid cross-test pollution.

    ``clear()`` is a no-op for unlabeled metrics in prometheus_client
    (``if not self._labelnames: return``), so the underlying value has to be
    reset explicitly - otherwise counters leak between test modules.
    """
    for collector in [
        metrics.search_latency_ms,
        metrics.reranker_latency_ms,
        metrics.index_lag_seconds,
        metrics.qdrant_upsert_errors_total,
        metrics.embedding_cache_hits_total,
        metrics.embedding_cache_requests_total,
        metrics.dead_letter_count,
        metrics.dead_letters_total,
        metrics.circuit_breaker_state,
        metrics.circuit_breaker_opened_total,
        metrics.circuit_breaker_requests_total,
        metrics.fusion_strategy_usage_total,
        metrics.qdrant_pushdown_rate_total,
        # Additional metrics for complete reset
        metrics.reconciler_batch_size,
        metrics.outbox_pending_count,
        metrics.outbox_throttled_total,
        metrics.outbox_reindex_triggered_total,
        metrics.search_partial_total,
        metrics.eval_regression_detected_total,
        metrics.pushdown_selectivity,
        # PR-13 asymmetric indexing metrics
        metrics.asymmetric_indexing_chunks_total,
        metrics.asymmetric_indexing_docs_total,
        metrics.vector_search_chunk_aggregation_total,
        # PR-15 negative cache metrics
        metrics.negative_cache_hits_total,
        metrics.negative_cache_sets_total,
        metrics.negative_cache_hit_rate,
        # PS-18: personalization, readiness, A/B, migration, shadow metrics
        metrics.readiness_check_status,
        metrics.profile_vector_updates_total,
        metrics.personalized_searches_total,
        metrics.profile_vector_dimension,
        metrics.contextual_profile_used_total,
        metrics.session_profiles_expired_total,
        metrics.ab_assignments_total,
        metrics.ab_significance_checked_total,
        metrics.shadow_traffic_total,
        metrics.shadow_traffic_errors_total,
        metrics.shadow_traffic_latency_ms,
        metrics.migration_backfill_progress,
        metrics.migration_backfill_speed,
        metrics.migration_canary_similarity,
        metrics.migration_snapshots_created_total,
    ]:
        if hasattr(collector, "clear"):
            collector.clear()
        value = getattr(collector, "_value", None)
        if value is not None:
            value.set(0)
    yield


def _gather() -> str:
    """Return the Prometheus text exposition of the default registry."""
    return prometheus_client.generate_latest().decode()


class TestSearchLatencyMs:
    def test_registered(self) -> None:
        output = _gather()
        assert "search_latency_ms" in output

    def test_observe_increments_bucket(self) -> None:
        metrics.search_latency_ms.labels(fusion="rrf").observe(150)
        output = _gather()
        # Buckets [10..1000], so 150ms lands in le="200.0"; no tenant_id label (PS-18).
        assert 'search_latency_ms_bucket{fusion="rrf",le="200.0"} 1.0' in output
        assert 'search_latency_ms_count{fusion="rrf"} 1.0' in output

    def test_multiple_strategies_no_tenant_cardinality(self) -> None:
        metrics.search_latency_ms.labels(fusion="rrf").observe(50)
        metrics.search_latency_ms.labels(fusion="weighted").observe(200)
        output = _gather()
        assert 'search_latency_ms_count{fusion="rrf"} 1.0' in output
        assert 'search_latency_ms_count{fusion="weighted"} 1.0' in output


class TestIndexLagSeconds:
    def test_registered(self) -> None:
        output = _gather()
        assert "index_lag_seconds" in output

    def test_set_updates_value(self) -> None:
        metrics.index_lag_seconds.set(42.5)
        output = _gather()
        assert "index_lag_seconds 42.5" in output


class TestQdrantUpsertErrorsTotal:
    def test_registered(self) -> None:
        output = _gather()
        assert "qdrant_upsert_errors_total" in output

    def test_inc_with_label(self) -> None:
        metrics.qdrant_upsert_errors_total.labels(error_type="timeout").inc()
        metrics.qdrant_upsert_errors_total.labels(error_type="timeout").inc()
        output = _gather()
        assert 'qdrant_upsert_errors_total{error_type="timeout"} 2.0' in output


class TestEmbeddingCacheCounters:
    def test_hits_registered(self) -> None:
        output = _gather()
        assert "embedding_cache_hits_total" in output

    def test_requests_registered(self) -> None:
        output = _gather()
        assert "embedding_cache_requests_total" in output

    def test_hits_increment(self) -> None:
        metrics.embedding_cache_hits_total.inc(5)
        output = _gather()
        assert "embedding_cache_hits_total 5.0" in output

    def test_requests_increment(self) -> None:
        metrics.embedding_cache_requests_total.inc(10)
        output = _gather()
        assert "embedding_cache_requests_total 10.0" in output


class TestDeadLetterCount:
    def test_registered(self) -> None:
        output = _gather()
        assert "dead_letter_count" in output

    def test_set_updates(self) -> None:
        metrics.dead_letter_count.set(7)
        output = _gather()
        assert "dead_letter_count 7.0" in output


class TestDeadLettersTotal:
    def test_registered(self) -> None:
        output = _gather()
        assert "dead_letters_total" in output

    def test_inc(self) -> None:
        metrics.dead_letters_total.inc()
        metrics.dead_letters_total.inc()
        output = _gather()
        assert "dead_letters_total 2.0" in output


class TestRerankerLatencyMs:
    """Test reranker latency histogram (C-12)."""

    def test_registered(self) -> None:
        output = _gather()
        assert "reranker_latency_ms" in output

    def test_observe_increments_bucket(self) -> None:
        metrics.reranker_latency_ms.labels(device="cuda", mock=False).observe(150)
        output = _gather()
        # Labels в exposition отсортированы по имени: device, le, mock;
        # bool рендерится как "False". Bucket'ы [10..1000], поэтому 150ms
        # попадает в le="200.0" (а не в le="150.0", такого bucket'а нет).
        assert 'reranker_latency_ms_bucket{device="cuda",le="100.0",mock="False"} 0.0' in output
        assert 'reranker_latency_ms_bucket{device="cuda",le="200.0",mock="False"} 1.0' in output
        assert 'reranker_latency_ms_count{device="cuda",mock="False"} 1.0' in output

    def test_multiple_labels(self) -> None:
        metrics.reranker_latency_ms.labels(device="cuda", mock=False).observe(50)
        metrics.reranker_latency_ms.labels(device="cpu", mock=True).observe(200)
        output = _gather()
        assert 'device="cuda"' in output
        assert 'device="cpu"' in output
        assert 'mock="False"' in output
        assert 'mock="True"' in output


class TestFusionStrategyUsage:
    """Test fusion strategy usage counter (C-12)."""

    def test_registered(self) -> None:
        output = _gather()
        assert "fusion_strategy_usage" in output

    def test_inc_with_label(self) -> None:
        metrics.fusion_strategy_usage_total.labels(strategy="rrf").inc()
        metrics.fusion_strategy_usage_total.labels(strategy="weighted").inc()
        metrics.fusion_strategy_usage_total.labels(strategy="weighted").inc()
        output = _gather()
        assert 'fusion_strategy_usage_total{strategy="rrf"} 1.0' in output
        assert 'fusion_strategy_usage_total{strategy="weighted"} 2.0' in output


class TestCircuitBreakerState:
    """Test circuit breaker state gauge (C-12)."""

    def test_registered(self) -> None:
        output = _gather()
        assert "circuit_breaker_state" in output

    def test_set_with_label(self) -> None:
        metrics.circuit_breaker_state.labels(component="reranker").set(1)
        output = _gather()
        assert 'circuit_breaker_state{component="reranker"} 1.0' in output


class TestCircuitBreakerOpenedTotal:
    """Test circuit breaker opened counter (C-12)."""

    def test_registered(self) -> None:
        output = _gather()
        assert "circuit_breaker_opened_total" in output

    def test_inc_with_labels(self) -> None:
        metrics.circuit_breaker_opened_total.labels(component="reranker", reason="error_rate").inc()
        metrics.circuit_breaker_opened_total.labels(component="reranker", reason="latency").inc()
        output = _gather()
        assert (
            'circuit_breaker_opened_total{component="reranker",reason="error_rate"} 1.0' in output
        )
        assert 'circuit_breaker_opened_total{component="reranker",reason="latency"} 1.0' in output


class TestCircuitBreakerRequestsTotal:
    """Test circuit breaker requests counter (C-12)."""

    def test_registered(self) -> None:
        output = _gather()
        assert "circuit_breaker_requests_total" in output

    def test_inc_with_labels(self) -> None:
        metrics.circuit_breaker_requests_total.labels(component="reranker", result="success").inc()
        metrics.circuit_breaker_requests_total.labels(component="reranker", result="error").inc()
        metrics.circuit_breaker_requests_total.labels(component="reranker", result="rejected").inc()
        output = _gather()
        assert 'circuit_breaker_requests_total{component="reranker",result="success"} 1.0' in output
        assert 'circuit_breaker_requests_total{component="reranker",result="error"} 1.0' in output
        assert (
            'circuit_breaker_requests_total{component="reranker",result="rejected"} 1.0' in output
        )


class TestQdrantPushdownRate:
    """Test Qdrant push-down rate counter (C-12)."""

    def test_registered(self) -> None:
        output = _gather()
        assert "qdrant_pushdown_rate" in output

    def test_inc_with_label(self) -> None:
        metrics.qdrant_pushdown_rate_total.labels(result="used").inc()
        metrics.qdrant_pushdown_rate_total.labels(result="skipped").inc()
        metrics.qdrant_pushdown_rate_total.labels(result="skipped").inc()
        output = _gather()
        assert 'qdrant_pushdown_rate_total{result="used"} 1.0' in output
        assert 'qdrant_pushdown_rate_total{result="skipped"} 2.0' in output


class TestAllMetricsExposed:
    """Catch-all: all 45 metrics (7 MVP + 15 Critical + 3 extras + 2 B-09 + 5 PR-07 + 3 PR-13 + 3 PR-15 + 7 PS-05) must appear in the exposition output."""

    @pytest.mark.parametrize(
        "metric_name",
        [
            # MVP metrics
            "search_latency_ms",
            "index_lag_seconds",
            "qdrant_upsert_errors_total",
            "embedding_cache_hits_total",
            "embedding_cache_requests_total",
            "dead_letter_count",
            "dead_letters_total",
            # Critical metrics (C-12)
            "reranker_latency_ms",
            "fusion_strategy_usage_total",
            "circuit_breaker_state",
            "circuit_breaker_opened_total",
            "circuit_breaker_requests_total",
            "qdrant_pushdown_rate_total",
            # Extra metrics (beyond C-12)
            "reconciler_batch_size",
            "eval_runs_total",
            "eval_regression_detected_total",
            # B-09 metrics
            "vector_search_latency_ms",
            "eval_last_run_timestamp",
            # Additional Critical metrics (C-12)
            "pushdown_selectivity",
            "eval_recall_at_10",
            "eval_ndcg_at_10",
            "eval_mrr",
            "outbox_pending_count",
            "outbox_throttled_total",
            "outbox_reindex_triggered_total",
            "search_degraded_total",
            "search_partial_total",
            # PR-07 migration metrics
            "migration_backfill_progress",
            "migration_backfill_speed",
            "migration_canary_similarity",
            "migration_snapshots_created_total",
            "migration_rollbacks_total",
            # PR-13 asymmetric indexing metrics
            "asymmetric_indexing_chunks_total",
            "asymmetric_indexing_docs_total",
            "vector_search_chunk_aggregation_total",
            # PR-15 negative cache metrics
            "negative_cache_hits_total",
            "negative_cache_sets_total",
            "negative_cache_hit_rate",
            # PS-05 profile update worker metrics
            "profile_updates_enqueued_total",
            "profile_updates_processed_total",
            "profile_updates_failed_total",
            "profile_updates_dead_letter_total",
            "profile_updates_enqueue_errors_total",
            "profile_updates_recovered_total",
            "profile_updates_queue_depth",
        ],
    )
    def test_metric_present(self, metric_name: str) -> None:
        output = _gather()
        assert metric_name in output, f"Metric {metric_name!r} not found in exposition"


class TestLabelCardinalityPolicy:
    """PS-18: no unbounded/PII labels; series count must not grow with tenants."""

    def test_no_forbidden_labels_in_registry(self) -> None:
        for metric in prometheus_client.REGISTRY.collect():
            for sample in metric.samples:
                assert not (metrics.FORBIDDEN_LABELS & set(sample.labels)), (
                    f"Forbidden label on {sample.name}: {sample.labels}"
                )

    def test_bounded_label_values(self) -> None:
        # Exercise every bounded category label, including arbitrary session ids.
        for i in range(25):
            metrics.contextual_profile_used_total.labels(
                context_type=metrics.context_type_label(f"session:uuid-{i}")
            ).inc()
        for key, expected in [
            ("default", "default"),
            ("time-of-day:morning", "time_of_day"),
            ("device:mobile", "device"),
            ("session:abc123", "session"),
        ]:
            assert metrics.context_type_label(key) == expected

        observed: dict[str, set[str]] = {}
        for metric in prometheus_client.REGISTRY.collect():
            for sample in metric.samples:
                for label, value in sample.labels.items():
                    if label in metrics.BOUNDED_LABEL_VALUES:
                        observed.setdefault(label, set()).add(value)
        for label, allowed in metrics.BOUNDED_LABEL_VALUES.items():
            assert observed.get(label, set()) <= allowed

    def test_cardinality_smoke_many_tenants(self) -> None:
        def _series_keys() -> set[tuple[str, tuple[tuple[str, str], ...]]]:
            return {
                (sample.name, tuple(sorted(sample.labels.items())))
                for metric in prometheus_client.REGISTRY.collect()
                for sample in metric.samples
            }

        def _simulate_tenant(i: int) -> None:
            tid = f"00000000-0000-0000-0000-{i:012d}"
            metrics.profile_vector_updates_total.inc()
            metrics.personalized_searches_total.labels(cold_start="false").inc()
            metrics.profile_vector_dimension.set(1024)
            metrics.search_latency_ms.labels(fusion="rrf").observe(10)
            metrics.search_partial_total.inc()
            metrics.contextual_profile_used_total.labels(
                context_type=metrics.context_type_label(f"session:{tid}")
            ).inc()
            metrics.ab_assignments_total.labels(variant="A").inc()
            metrics.ab_significance_checked_total.labels(variant="A", result="significant").inc()
            metrics.shadow_traffic_total.labels(treatment_strategy="treatment").inc()
            metrics.shadow_traffic_errors_total.labels(reason="control_failed").inc()
            metrics.shadow_traffic_latency_ms.observe(10)
            metrics.migration_backfill_progress.set(i)
            metrics.migration_backfill_speed.set(1.0)
            metrics.migration_canary_similarity.labels(kind="avg").set(0.9)
            metrics.migration_snapshots_created_total.inc()
            metrics.readiness_check_status.labels(dependency="postgres").set(0)

        # Warm up all label combinations once before taking the baseline.
        _simulate_tenant(0)
        before = _series_keys()
        for i in range(1, 101):
            _simulate_tenant(i)
        assert _series_keys() == before

    def test_readiness_check_status(self) -> None:
        metrics.readiness_check_status.labels(dependency="postgres").set(2)
        assert 'readiness_check_status{dependency="postgres"} 2.0' in _gather()


class TestAlertRules:
    """PS-18: Prometheus alerts wiring, coverage and non-noisy configuration."""

    ROOT = Path(__file__).resolve().parents[2]
    ALERTS = ROOT / "monitoring" / "prometheus" / "alerts.yml"
    PROMETHEUS = ROOT / "monitoring" / "prometheus" / "prometheus.yml"
    COMPOSE = ROOT / "docker-compose.yml"
    CI = ROOT / ".github" / "workflows" / "ci.yml"
    DASHBOARDS = ROOT / "grafana" / "provisioning" / "dashboards"

    def _rules(self) -> list[dict[str, object]]:
        data = yaml.safe_load(self.ALERTS.read_text(encoding="utf-8"))
        assert isinstance(data, dict) and "groups" in data
        rules: list[dict[str, object]] = []
        for group in data["groups"]:
            rules.extend(group["rules"])
        return rules

    def test_every_rule_has_owner_threshold_and_description(self) -> None:
        rules = self._rules()
        assert len(rules) >= 15
        for rule in rules:
            assert isinstance(rule.get("alert"), str) and rule["alert"]
            assert isinstance(rule.get("expr"), str) and rule["expr"]
            assert isinstance(rule.get("for"), str) and rule["for"]
            labels = rule.get("labels") or {}
            assert labels.get("owner"), f"Missing owner on {rule['alert']}"
            assert labels.get("severity") in {"critical", "warning", "info"}
            annotations = rule.get("annotations") or {}
            assert annotations.get("summary"), f"Missing summary on {rule['alert']}"
            assert annotations.get("description"), f"Missing description on {rule['alert']}"

    def test_coverage_and_metric_names(self) -> None:
        all_exprs = " ".join(str(rule["expr"]) for rule in self._rules())
        required_signals = (
            "up{",
            "readiness_check_status",
            "outbox_pending_count",
            "index_lag_seconds",
            "dead_letter_count",
            "dead_letters_total",
            "circuit_breaker_state",
            "circuit_breaker_requests_total",
            "search_degraded_total",
            "eval_last_run_timestamp",
            "eval_recall_at_10",
            "eval_regression_detected_total",
            "embedding_cache_hits_total",
            "scheduler_job_last_success_timestamp",
            "scheduler_job_runs_total",
            "http_requests_total",
            "search_latency_ms_bucket",
            "rate_limiter_failures_total",
            "profile_vector_dimension",
        )
        for signal in required_signals:
            assert signal in all_exprs, f"Alert coverage missing {signal}"

    def test_wired_into_prometheus_compose_and_ci(self) -> None:
        prom = yaml.safe_load(self.PROMETHEUS.read_text(encoding="utf-8"))
        assert "/etc/prometheus/alerts.yml" in prom.get("rule_files", [])
        compose = yaml.safe_load(self.COMPOSE.read_text(encoding="utf-8"))
        volumes = compose["services"]["prometheus"]["volumes"]
        assert "./monitoring/prometheus/alerts.yml:/etc/prometheus/alerts.yml:ro" in volumes
        ci = self.CI.read_text(encoding="utf-8")
        assert "--entrypoint /bin/promtool" in ci
        assert "check rules /etc/prometheus/alerts.yml" in ci

    def test_dashboards_have_no_removed_label_references(self) -> None:
        forbidden = {"tenant_id", "experiment_id", "migration_id", "user_id", "request_id"}
        for dashboard in self.DASHBOARDS.glob("*.json"):
            data = json.loads(dashboard.read_text(encoding="utf-8"))
            root = data.get("dashboard", data)
            for panel in root.get("panels", []):
                for target in panel.get("targets", []):
                    text = f"{target.get('expr', '')} {target.get('legendFormat', '')}"
                    for label in forbidden:
                        assert label not in text, (
                            f"Dashboard {dashboard.name} panel {panel['id']} uses {label}"
                        )
