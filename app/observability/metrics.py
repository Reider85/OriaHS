"""Prometheus metric registry (P-15 full set, ARCHITECT §11.1).

All application-level Prometheus collectors are defined here as module-level
singletons so they register with the default registry exactly once per
process (import caching).  ``prometheus-fastapi-instrumentator`` handles the
standard ``http_requests_total`` / ``http_request_duration_seconds`` metrics
automatically — those are NOT declared here.

Naming convention: ``_total`` suffix for counters, ``_bucket``/``_sum``/``_count``
for histograms.  Grafana dashboards (P-16) reference these exact names.

PS-18 label policy: Prometheus labels must come from small, bounded allowlists.
``tenant_id``, ``user_id``, ``request_id``, ``query``, ``doc_id``, ``path``,
``experiment_id`` and ``migration_id`` are forbidden as labels — per-tenant
analytics lives in PostgreSQL (``tenant_search_stats``,
``search_outbox_dead_digest``) and in structured logs with ``tenant_id``.
"""

from collections.abc import Sequence

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from prometheus_client import Counter, Gauge, Histogram

# PS-18: labels that would create unbounded cardinality or leak PII into
# Prometheus series. Enforced by tests/unit/test_metrics_test.py.
FORBIDDEN_LABELS: frozenset[str] = frozenset(
    {
        "tenant_id",
        "user_id",
        "request_id",
        "query",
        "query_text",
        "doc_id",
        "path",
        "experiment_id",
        "migration_id",
    }
)

# PS-18: bounded allowlists for labels whose values are normalized/derived
# from user-supplied strings (instead of echoing raw identifiers).
BOUNDED_LABEL_VALUES: dict[str, frozenset[str]] = {
    "context_type": frozenset({"default", "time_of_day", "device", "session"}),
    "dependency": frozenset({"postgres", "qdrant", "redis", "outbox_lag"}),
}


def context_type_label(context_key: str) -> str:
    """Normalize a personalization ``context_key`` into a bounded label (PS-18).

    Session keys embed an arbitrary ``session_id`` (``session:<id>``), so only
    the context category is exported to Prometheus.
    """
    if context_key.startswith("time-of-day:"):
        return "time_of_day"
    if context_key.startswith("device:"):
        return "device"
    if context_key.startswith("session:"):
        return "session"
    return "default"


# ---------------------------------------------------------------------------
# Search latency — filled by SearchOrchestrator after every /search (P-11)
# Buckets in milliseconds (ARCHITECT §11.1: p99 ≤ 120 ms target)
# ---------------------------------------------------------------------------
search_latency_ms = Histogram(
    "search_latency_ms",
    "End-to-end search latency in milliseconds (lexical + vector + fusion).",
    labelnames=["fusion"],  # bounded: "rrf", "weighted"
    buckets=[10, 25, 50, 100, 150, 200, 300, 500, 1000, 2000],
)

# ---------------------------------------------------------------------------
# Reranker latency — filled by RerankerService after every rerank (C-12)
# Buckets in milliseconds (C-12: p99 ≤ 350 ms for 50 pairs on GPU)
# ---------------------------------------------------------------------------
reranker_latency_ms = Histogram(
    "reranker_latency_ms",
    "Cross-encoder reranking latency in milliseconds (per query).",
    labelnames=["device", "mock"],
    buckets=[10, 25, 50, 100, 200, 300, 500, 1000],
)

# ---------------------------------------------------------------------------
# Fusion strategy usage — filled by SearchOrchestrator after every search (C-12)
# Имя с _total: prometheus_client сам дописывает _total к экспонируемому имени
# Counter, поэтому без суффикса Python-имя и метрика в Grafana/Prometheus
# расходились бы (а любой promql по fusion_strategy_usage не нашёл бы серию).
# ---------------------------------------------------------------------------
fusion_strategy_usage_total = Counter(
    "fusion_strategy_usage_total",
    "Total search requests by fusion strategy.",
    labelnames=["strategy"],  # "rrf", "weighted", "rerank", "weighted+rerank"
)

# ---------------------------------------------------------------------------
# Indexing lag — filled by ReconcilerWorker every poll cycle
# ---------------------------------------------------------------------------
index_lag_seconds = Gauge(
    "index_lag_seconds",
    "Seconds since the oldest pending/failed search_outbox row was created.",
)

# ---------------------------------------------------------------------------
# Readiness probe status (PS-18) — updated by HealthChecker.run_all.
# 0=ok, 1=degraded, 2=fail; dependency is a fixed 4-value allowlist.
# /health/ready is excluded from http_requests_total by Instrumentator, so
# this gauge is the scrapeable signal for postgres/qdrant/redis readiness.
# ---------------------------------------------------------------------------
readiness_check_status = Gauge(
    "readiness_check_status",
    "Last /health/ready probe status per dependency (0=ok, 1=degraded, 2=fail).",
    labelnames=["dependency"],
)

# ---------------------------------------------------------------------------
# Qdrant upsert errors — incremented in ReconcilerWorker on upsert failure
# ---------------------------------------------------------------------------
qdrant_upsert_errors_total = Counter(
    "qdrant_upsert_errors_total",
    "Total Qdrant upsert/delete failures in the reconciler.",
    labelnames=["error_type"],
)

# ---------------------------------------------------------------------------
# Embedding cache hit/miss counters — incremented in EmbeddingCache (P-06)
# Rate is computed in Grafana: rate(hits[5m]) / rate(requests[5m])
# ---------------------------------------------------------------------------
embedding_cache_hits_total = Counter(
    "embedding_cache_hits_total",
    "Embedding cache lookups that returned a cached vector.",
)

embedding_cache_requests_total = Counter(
    "embedding_cache_requests_total",
    "Total embedding cache lookup attempts (hits + misses).",
)

# ---------------------------------------------------------------------------
# Negative cache metrics — filled by EmbeddingCache (P-15)
# ---------------------------------------------------------------------------
negative_cache_hits_total = Counter(
    "negative_cache_hits_total",
    "Total negative cache lookups that returned a cached null result.",
)

negative_cache_sets_total = Counter(
    "negative_cache_sets_total",
    "Total negative cache entries set (broken/invalid text entries).",
)

negative_cache_misses_total = Counter(
    "negative_cache_misses_total",
    "Total negative cache lookups that missed (not found in negative cache).",
)

# Negative cache hit rate gauge (updated on each lookup)
_negative_cache_hits = 0
_negative_cache_misses = 0

negative_cache_hit_rate = Gauge(
    "negative_cache_hit_rate",
    "Negative cache hit rate (hits / (hits + misses)).",
)


def record_negative_cache_event(hit: bool) -> None:
    """Record negative cache lookup event (hit or miss).

    Updates the hit rate gauge accordingly.
    """
    global _negative_cache_hits, _negative_cache_misses

    if hit:
        _negative_cache_hits += 1
        negative_cache_hits_total.inc()
    else:
        _negative_cache_misses += 1
        negative_cache_misses_total.inc()

    total = _negative_cache_hits + _negative_cache_misses
    if total > 0:
        rate = _negative_cache_hits / total
        negative_cache_hit_rate.set(rate)


def reset_negative_cache_stats() -> None:
    """Reset negative cache metrics (for testing)."""
    global _negative_cache_hits, _negative_cache_misses
    _negative_cache_hits = 0
    _negative_cache_misses = 0
    negative_cache_hit_rate.set(0.0)
    # prometheus_client counters cannot be decremented; reset their internal
    # single-sample value directly so tests start from a clean slate.
    negative_cache_hits_total._value.set(0)
    negative_cache_misses_total._value.set(0)
    negative_cache_sets_total._value.set(0)


# ---------------------------------------------------------------------------
# OpenTelemetry tracing metrics — incremented by CountingSpanExporter
# ---------------------------------------------------------------------------
otel_spans_exported_total = Counter(
    "otel_spans_exported_total",
    "Total spans successfully exported to OTel collector.",
    labelnames=["job"],
)

otel_export_errors_total = Counter(
    "otel_export_errors_total",
    "Total span export failures (retries or errors).",
    labelnames=["job", "error_type"],
)

# ---------------------------------------------------------------------------
# Dead-letter gauge — periodically refreshed by ReconcilerWorker
# ---------------------------------------------------------------------------
dead_letter_count = Gauge(
    "dead_letter_count",
    "Current number of search_outbox rows in the 'dead' state.",
)

# ---------------------------------------------------------------------------
# Dead-letter counter — incremented when a row transitions to 'dead' (P-13)
# ---------------------------------------------------------------------------
dead_letters_total = Counter(
    "dead_letters_total",
    "Total search_outbox rows moved to the 'dead' state after max_attempts.",
)

# ---------------------------------------------------------------------------
# Outbox pending count — updated by ReconcilerWorker (P-16)
# ---------------------------------------------------------------------------
outbox_pending_count = Gauge(
    "outbox_pending_count",
    "Current number of search_outbox rows in 'pending' or 'failed' status.",
)

# ---------------------------------------------------------------------------
# Reconciler batch size — updated by ReconcilerWorker (P-16)
# ---------------------------------------------------------------------------
reconciler_batch_size = Gauge(
    "reconciler_batch_size",
    "Batch size used by ReconcilerWorker (configurable, default 500).",
)

# ---------------------------------------------------------------------------
# Circuit breaker metrics — updated by RerankerCircuitBreaker (C-03)
# ---------------------------------------------------------------------------
circuit_breaker_state = Gauge(
    "circuit_breaker_state",
    "Current circuit breaker state (0=closed, 1=half_open, 2=open).",
    labelnames=["component"],  # "reranker"
)

circuit_breaker_opened_total = Counter(
    "circuit_breaker_opened_total",
    "Total circuit breaker open transitions (closed → open).",
    labelnames=["component", "reason"],  # "reranker", "error_rate", "latency"
)

circuit_breaker_requests_total = Counter(
    "circuit_breaker_requests_total",
    "Circuit breaker call results",
    labelnames=["component", "result"],  # "reranker", "success", "error", "rejected"
)

# ---------------------------------------------------------------------------
# Evaluation metrics — updated by NightlyEvalJob (C-07)
# ---------------------------------------------------------------------------
eval_recall_at_10 = Gauge(
    "eval_recall_at_10",
    "Recall@10 score for evaluation strategies.",
    labelnames=["strategy", "dataset_version"],
)

eval_ndcg_at_10 = Gauge(
    "eval_ndcg_at_10",
    "nDCG@10 score for evaluation strategies.",
    labelnames=["strategy", "dataset_version"],
)

eval_mrr = Gauge(
    "eval_mrr",
    "Mean Reciprocal Rank for evaluation strategies.",
    labelnames=["strategy", "dataset_version"],
)

eval_runs_total = Counter(
    "eval_runs_total",
    "Total evaluation runs completed.",
    labelnames=["strategy"],
)

eval_regression_detected_total = Counter(
    "eval_regression_detected_total",
    "Total evaluation runs that detected regressions.",
)

# ---------------------------------------------------------------------------
# Degraded mode metrics — updated by SearchOrchestrator (C-09)
# ---------------------------------------------------------------------------
search_degraded_total = Counter(
    "search_degraded_total",
    "Total degraded search requests.",
    labelnames=["reason"],  # "qdrant_unavailable", "deadline_exceeded", "vector_disabled"
)

search_partial_total = Counter(
    "search_partial_total",
    "Number of searches that returned partial results due to timeout",
)

# PR-13 asymmetric indexing metrics
asymmetric_indexing_chunks_total = Counter(
    "asymmetric_indexing_chunks_total",
    "Total number of document chunks created during asymmetric indexing.",
    labelnames=["section_type"],  # "document", "weighted", "body"
)
asymmetric_indexing_docs_total = Counter(
    "asymmetric_indexing_docs_total",
    "Total number of documents processed by asymmetric indexing strategy.",
    labelnames=["chunking_type"],  # "single", "weighted", "multi"
)
vector_search_chunk_aggregation_total = Counter(
    "vector_search_chunk_aggregation_total",
    "Total number of times max(score) aggregation was applied to collapse duplicate chunks per document.",
)

# Personalization metrics (PR-01, PS-18: bounded labels only)
profile_vector_updates_total = Counter(
    "profile_vector_updates_total",
    "Total number of profile vector updates (EMA aggregation)",
)
profile_vector_update_errors_total = Counter(
    "profile_vector_update_errors_total",
    "Total number of skipped profile updates caused by missing documents or embedding errors (PS-04)",
    ["reason"],  # document_not_found, tenant_mismatch, empty_text, embedding_failed, invalid_vector
)
personalized_searches_total = Counter(
    "personalized_searches_total",
    "Total number of personalized searches",
    ["cold_start"],  # "true", "false"
)
profile_vector_dimension = Gauge(
    "profile_vector_dimension",
    "Dimension of user profile vectors (should be 1024)",
)

# GDPR compliance (PS-06): unlabeled to keep cardinality bounded (PS-18)
gdpr_deletes_total = Counter(
    "gdpr_deletes_total",
    "Total GDPR profile resets (default + contextual profiles).",
)

# Contextual personalization metrics (PR-05, PS-18): `context_type` is a
# bounded category normalized by context_type_label(), never raw context_key.
contextual_profile_used_total = Counter(
    "contextual_profile_used_total",
    "Total number of contextual profiles used for personalization",
    ["context_type"],
)
session_profiles_expired_total = Counter(
    "session_profiles_expired_total",
    "Total number of expired session profiles cleaned up",
)

# Profile update worker metrics (PS-05): bounded label sets only (PS-18)
profile_updates_enqueued_total = Counter(
    "profile_updates_enqueued_total",
    "Total number of click events enqueued into the profile_updates Redis Stream",
)
profile_updates_processed_total = Counter(
    "profile_updates_processed_total",
    "Total number of profile update messages successfully processed by the worker",
)
profile_updates_failed_total = Counter(
    "profile_updates_failed_total",
    "Total number of failed profile update attempts",
    ["error_type"],  # bounded: embedding, database, redis, validation, other
)
profile_updates_dead_letter_total = Counter(
    "profile_updates_dead_letter_total",
    "Total number of profile updates dead-lettered after max retries",
)
profile_updates_enqueue_errors_total = Counter(
    "profile_updates_enqueue_errors_total",
    "Total number of profile_updates enqueue failures (recovered from search_events)",
)
profile_updates_recovered_total = Counter(
    "profile_updates_recovered_total",
    "Total number of click events recovered from search_events into the profile stream",
)
profile_updates_queue_depth = Gauge(
    "profile_updates_queue_depth",
    "Current depth of the profile_updates Redis Stream",
    ["kind"],  # bounded: stream, pending
)

# ---------------------------------------------------------------------------
# Push-down filter metrics — updated by SearchOrchestrator (C-10)
# ---------------------------------------------------------------------------
qdrant_pushdown_rate_total = Counter(
    "qdrant_pushdown_rate_total",
    "Push-down filter usage decisions.",
    labelnames=[
        "result"
    ],  # "used", "skipped", "too_large", "no_filters", "disabled", "not_selective"
)

# Legacy alias for backward compatibility
pushdown_total = qdrant_pushdown_rate_total

pushdown_selectivity = Gauge(
    "pushdown_selectivity",
    "Last selectivity estimate for push-down filter decision.",
)

# ---------------------------------------------------------------------------
# Throttle metrics — updated by OutboxThrottle (C-11)
# ---------------------------------------------------------------------------
outbox_throttled_total = Counter(
    "outbox_throttled_total",
    "Total index requests throttled (202 Accepted).",
)

outbox_reindex_triggered_total = Counter(
    "outbox_reindex_triggered_total",
    "Total full reindex triggers from outbox overflow.",
)

# ---------------------------------------------------------------------------
# Vector search latency — filled by vector_search after every vector channel call (B-09)
# Buckets in milliseconds (C-10: push-down p99 ≤ 50ms)
# ---------------------------------------------------------------------------
vector_search_latency_ms = Histogram(
    "vector_search_latency_ms",
    "Vector channel (Qdrant kNN) latency in milliseconds.",
    labelnames=["pushdown"],  # "true", "false"
    buckets=[5, 10, 25, 50, 100, 200, 500, 1000],
)

# ---------------------------------------------------------------------------
# Nightly eval timestamp — filled by NightlyEvalJob after each run (B-09)
# ---------------------------------------------------------------------------
eval_last_run_timestamp = Gauge(
    "eval_last_run_timestamp",
    "Unix timestamp of the last completed nightly eval run.",
)

# ---------------------------------------------------------------------------
# Search events metrics — PR-02 partitioning and archiving
# ---------------------------------------------------------------------------
search_events_inserted_total = Counter(
    "search_events_inserted_total",
    "Total search events inserted.",
    labelnames=["fusion_strategy"],
)

search_events_clicks_total = Counter(
    "search_events_clicks_total",
    "Total click events recorded.",
)

search_events_partitions_archived_total = Counter(
    "search_events_partitions_archived_total",
    "Total partitions archived to S3 Parquet.",
)

search_events_partitions_dropped_total = Counter(
    "search_events_partitions_dropped_total",
    "Total partitions dropped after archival.",
)

search_events_rows_total = Gauge(
    "search_events_rows_total",
    "Total rows across all search_events partitions.",
)

# ---------------------------------------------------------------------------
# A/B testing metrics — filled by ABTestingService and SearchOrchestrator (PR-03)
# ---------------------------------------------------------------------------
ab_experiments_active = Gauge(
    "ab_experiments_active",
    "Number of currently active A/B experiments.",
)

ab_assignments_total = Counter(
    "ab_assignments_total",
    "Total user assignments to experiment variants (PS-18: aggregated).",
    labelnames=["variant"],
)

ab_significance_checked_total = Counter(
    "ab_significance_checked_total",
    "Total statistical significance checks for experiments (PS-18: aggregated).",
    labelnames=["variant", "result"],
)

# ---------------------------------------------------------------------------
# MMR diversification metrics — filled by SearchOrchestrator (PR-04)
# ---------------------------------------------------------------------------
mmr_diversify_total = Counter(
    "mmr_diversify_total",
    "Total MMR diversification operations.",
    labelnames=["adaptive"],  # "true", "false"
)

mmr_diversity_score = Gauge(
    "mmr_diversity_score",
    "Diversity score from last MMR operation (mean(1 - max_sim)).",
)

mmr_lambda_param = Gauge(
    "mmr_lambda_param",
    "Lambda parameter used in last MMR operation.",
)

# ---------------------------------------------------------------------------
# Adaptive K metrics — filled by SearchOrchestrator (PR-10, ARCHITECT 6.4)
# ---------------------------------------------------------------------------
adaptive_k_used_total = Counter(
    "adaptive_k_used_total",
    "Total searches where adaptive K was applied, by tenant size bucket.",
    labelnames=["bucket"],  # "small", "medium", "large"
)

adaptive_k_lexical = Gauge(
    "adaptive_k_lexical",
    "K_lexical used in the last adaptive-K search.",
)

adaptive_k_vector = Gauge(
    "adaptive_k_vector",
    "K_vector used in the last adaptive-K search.",
)

# ---------------------------------------------------------------------------
# Migration framework metrics — filled by MigrationService (PR-07)
# ---------------------------------------------------------------------------
migration_backfill_progress = Gauge(
    "migration_backfill_progress",
    "Backfill progress in documents (latest migration; PS-18: no migration_id label).",
)

migration_backfill_speed = Gauge(
    "migration_backfill_speed",
    "Backfill speed in documents per hour (latest migration).",
)

migration_canary_similarity = Gauge(
    "migration_canary_similarity",
    "Canary reindex similarity scores.",
    labelnames=["kind"],  # "avg", "min", "max"
)

migration_snapshots_created_total = Counter(
    "migration_snapshots_created_total",
    "Total Qdrant snapshots created for migrations.",
)

migration_rollbacks_total = Counter(
    "migration_rollbacks_total",
    "Total migration rollbacks performed.",
)

# ---------------------------------------------------------------------------
# API hardening (PS-02) — rate limiter rejections and Redis failures
# ---------------------------------------------------------------------------
rate_limit_rejections_total = Counter(
    "rate_limit_rejections_total",
    "Total requests rejected by the Redis token-bucket rate limiter.",
    labelnames=["route"],
)

rate_limiter_failures_total = Counter(
    "rate_limiter_failures_total",
    "Total Redis failures in the rate limiter, by applied fallback policy.",
    labelnames=["outcome"],  # "fail_open", "fail_closed"
)

# ---------------------------------------------------------------------------
# Chaos engineering weekly runner (PR-09, PS-08)
# ---------------------------------------------------------------------------
chaos_scenarios_passed_total = Counter(
    "chaos_scenarios_passed_total",
    "Total successful chaos engineering scenarios.",
    labelnames=["scenario"],
)

chaos_scenarios_failed_total = Counter(
    "chaos_scenarios_failed_total",
    "Total failed chaos engineering scenarios.",
    labelnames=["scenario"],
)

chaos_last_run_timestamp = Gauge(
    "chaos_last_run_timestamp",
    "Unix timestamp of the last chaos engineering weekly run.",
)

# ---------------------------------------------------------------------------
# Maintenance scheduler (PS-17) — job label comes from a fixed allowlist
# ---------------------------------------------------------------------------
scheduler_job_runs_total = Counter(
    "scheduler_job_runs_total",
    "Total scheduler job executions by outcome.",
    labelnames=["job", "status"],  # status: success, error, skipped
)

scheduler_job_duration_seconds = Histogram(
    "scheduler_job_duration_seconds",
    "Duration of scheduler job executions in seconds.",
    labelnames=["job"],
    buckets=[0.1, 0.5, 1, 5, 15, 60, 300, 600, 1800, 3600],
)

scheduler_job_last_success_timestamp = Gauge(
    "scheduler_job_last_success_timestamp",
    "Unix timestamp of the last successful run of each scheduler job.",
    labelnames=["job"],
)


__all__ = [
    "dead_letter_count",
    "dead_letters_total",
    "embedding_cache_hits_total",
    "embedding_cache_requests_total",
    "index_lag_seconds",
    "readiness_check_status",
    "outbox_pending_count",
    "qdrant_upsert_errors_total",
    "reconciler_batch_size",
    "search_latency_ms",
    "reranker_latency_ms",
    "fusion_strategy_usage_total",
    "circuit_breaker_state",
    "circuit_breaker_opened_total",
    "circuit_breaker_requests_total",
    "eval_recall_at_10",
    "eval_ndcg_at_10",
    "eval_mrr",
    "eval_runs_total",
    "eval_regression_detected_total",
    "search_degraded_total",
    "search_partial_total",
    "qdrant_pushdown_rate_total",
    "pushdown_selectivity",
    "outbox_throttled_total",
    "outbox_reindex_triggered_total",
    "vector_search_latency_ms",
    "eval_last_run_timestamp",
    "search_events_inserted_total",
    "search_events_clicks_total",
    "search_events_partitions_archived_total",
    "search_events_partitions_dropped_total",
    "search_events_rows_total",
    "ab_experiments_active",
    "ab_assignments_total",
    "ab_significance_checked_total",
    "mmr_diversify_total",
    "mmr_diversity_score",
    "mmr_lambda_param",
    # PR-13 asymmetric indexing metrics
    "asymmetric_indexing_chunks_total",
    "asymmetric_indexing_docs_total",
    "vector_search_chunk_aggregation_total",
    # Adaptive K metrics (PR-10)
    "adaptive_k_used_total",
    "adaptive_k_lexical",
    "adaptive_k_vector",
    # Migration framework metrics (PR-07)
    "migration_backfill_progress",
    "migration_backfill_speed",
    "migration_canary_similarity",
    "migration_snapshots_created_total",
    "migration_rollbacks_total",
    # OpenTelemetry tracing metrics
    "otel_spans_exported_total",
    "otel_export_errors_total",
    # Shadow traffic metrics (PR-08)
    "shadow_traffic_total",
    "shadow_traffic_errors_total",
    "shadow_traffic_latency_ms",
    # Negative cache metrics (PR-15)
    "negative_cache_hits_total",
    "negative_cache_sets_total",
    "negative_cache_hit_rate",
    # API hardening metrics (PS-02)
    "rate_limit_rejections_total",
    "rate_limiter_failures_total",
    # GDPR compliance (PS-06)
    "gdpr_deletes_total",
    # Incremental facets cache (PR-11, PS-07)
    "incremental_facets_cache_hits_total",
    "incremental_facets_cache_misses_total",
    "incremental_facets_cache_errors_total",
    "incremental_facets_cache_evictions_total",
    "incremental_facets_merge_total",
    # Chaos engineering (PR-09, PS-08)
    "chaos_scenarios_passed_total",
    "chaos_scenarios_failed_total",
    "chaos_last_run_timestamp",
    # Maintenance scheduler (PS-17)
    "scheduler_job_runs_total",
    "scheduler_job_duration_seconds",
    "scheduler_job_last_success_timestamp",
]


# ---------------------------------------------------------------------------
# Custom OTel Span Exporter with Prometheus metrics
# ---------------------------------------------------------------------------


class CountingSpanExporter(SpanExporter):
    """OTel SpanExporter that wraps another exporter and increments Prometheus counters.

    This exporter tracks successful exports and errors in Prometheus metrics
    while delegating actual export to the wrapped exporter (e.g., OTLPExporter).
    """

    def __init__(self, wrapped_exporter: SpanExporter, job_name: str = "oriahs"):
        self.wrapped_exporter = wrapped_exporter
        self.job_name = job_name

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Export spans and increment metrics."""
        try:
            # Delegate to wrapped exporter
            result = self.wrapped_exporter.export(spans)

            # Increment success counter
            otel_spans_exported_total.labels(job=self.job_name).inc(len(spans))

            return result
        except Exception as exc:
            # Increment error counter
            error_type = type(exc).__name__
            otel_export_errors_total.labels(job=self.job_name, error_type=error_type).inc()
            raise

    def shutdown(self) -> None:
        """Shutdown the wrapped exporter."""
        self.wrapped_exporter.shutdown()


# ---------------------------------------------------------------------------
# Shadow traffic metrics (PR-08)
# ---------------------------------------------------------------------------
shadow_traffic_total = Counter(
    "shadow_traffic_total",
    "Total number of shadow traffic executions (PS-18: aggregated).",
    ["treatment_strategy"],
)
shadow_traffic_errors_total = Counter(
    "shadow_traffic_errors_total",
    "Total number of shadow traffic errors (PS-18: aggregated).",
    ["reason"],
)
shadow_traffic_latency_ms = Histogram(
    "shadow_traffic_latency_ms",
    "Shadow traffic execution latency in milliseconds",
)

# Language identification metrics (PR-12)
langid_fasttext_used_total = Counter(
    "langid_fasttext_used_total",
    "Total number of FastText language detection calls",
    ["language"],
)
langid_fallback_total = Counter(
    "langid_fallback_total",
    "Total number of fallback language detection calls",
    ["reason"],
)
mixed_queries_detected_total = Counter(
    "mixed_queries_detected_total",
    "Total number of mixed language queries detected",
)
transliteration_used_total = Counter(
    "transliteration_used_total",
    "Total number of transliteration variants used",
)

# ---------------------------------------------------------------------------
# Incremental facets cache metrics (PR-11, PS-07, ARCHITECT §8.5)
# ---------------------------------------------------------------------------
incremental_facets_cache_hits_total = Counter(
    "incremental_facets_cache_hits_total",
    "Total incremental facet cache hits (full match or load-more merge).",
)
incremental_facets_cache_misses_total = Counter(
    "incremental_facets_cache_misses_total",
    "Total incremental facet cache misses resulting in full recomputation.",
)
incremental_facets_cache_errors_total = Counter(
    "incremental_facets_cache_errors_total",
    "Total Redis errors or corrupt payloads in the incremental facet cache.",
)
incremental_facets_cache_evictions_total = Counter(
    "incremental_facets_cache_evictions_total",
    "Total cached facet entries that disappeared before their TTL expired.",
)
incremental_facets_merge_total = Counter(
    "incremental_facets_merge_total",
    "Total load-more requests served via incremental facet merge.",
)
