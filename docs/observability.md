# Observability: метрики, labels, алерты (PS-18)

**ARCHITECT §11.1, PS-18** — источник истины для Prometheus-метрик, политики label-кардинальности и алертов.

## Label-политика (обязательная)

Prometheus-метки должны происходить из **малого фиксированного allowlist**. Нельзя использовать в качестве labels значения, растущие вместе с числом тенантов, пользователей, запросов или документов:

| Запрещено в labels | Где хранить вместо этого |
|---|---|
| `tenant_id`, `user_id` | `tenant_search_stats`, `search_outbox_dead_digest`, `search_events`, структурированные JSON-логи с `tenant_id` / `user_id` |
| `request_id`, `trace_id` | `X-Request-ID` ответа, `contextvars` → JSON-логи, OTel/Tempo |
| `query`, `query_text`, `title`, `content` | хеш `query_hash` (keyed HMAC, PS-03); сырой текст не хранится |
| `doc_id` | БД (`documents`, `search_events`) и логи |
| `path` с параметрами | шаблонный `handler` из `prometheus-fastapi-instrumentator` (`/documents/{doc_id}` или `none` для нешаблонных путей) |
| `experiment_id`, `migration_id` | таблицы A/B-экспериментов и `model_migrations`, логи |

Политика задана константами `FORBIDDEN_LABELS` и `BOUNDED_LABEL_VALUES` в `app/observability/metrics.py` и проверяется тестами `tests/unit/test_metrics_test.py`:

- `test_no_forbidden_labels_in_registry` — ни один sample в `/metrics` не содержит запрещённых меток;
- `test_cardinality_smoke_many_tenants` — 100 «тенантов» не увеличивают число временных рядов;
- `test_bounded_label_values` — значения deriving-меток (`context_type`, `dependency`) ограничены allowlist.

### Допустимые labels

| Label | Источник / допустимые значения |
|---|---|
| `fusion`, `strategy` | `"rrf"`, `"weighted"`, `"weighted+rerank"` |
| `cold_start`, `pushdown`, `adaptive`, `mock` | `"true"`, `"false"` / `"True"`, `"False"` |
| `result`, `status`, `reason`, `outcome`, `error_type` | внутренние перечисления и имена классов исключений |
| `component`, `dependency` | фиксированный реестр: `component="reranker"`, `dependency ∈ {postgres, qdrant, redis, outbox_lag}` |
| `context_type` | нормализация `context_key` функцией `context_type_label()`: `default`, `time_of_day`, `device`, `session` (сырой `session:<id>` не экспортируется) |
| `route`, `job`, `bucket`, `kind`, `variant` | фиксированные карты/реестры (`route ∈ {search, search_click, index}`, `job` — реестр PS-17, `bucket ∈ {small, medium, large}`, `kind ∈ {stream, pending, avg, min, max}`) |
| `handler` (instrumentator) | шаблонный путь FastAPI или `none` |

Имена всех метрик сохранены для совместимости с дашбордами; убраны только unbounded labels. Пер-тенантный разбор dead-letter по-прежнему доступен в дашборде `mvp-dead-letters.json` через Postgres-таблицу `search_outbox_dead_digest` (не Prometheus).

## Основные метрики

| Группа | Метрики |
|---|---|
| Search | `search_latency_ms{fusion}`, `fusion_strategy_usage_total{strategy}`, `search_degraded_total{reason}`, `search_partial_total`, `vector_search_latency_ms{pushdown}` |
| Readiness | `readiness_check_status{dependency}` (`0=ok`, `1=degraded`, `2=fail`, обновляется в `HealthChecker.run_all`; `/health/ready` исключён из `http_requests_total`) |
| Outbox / indexing | `index_lag_seconds`, `outbox_pending_count`, `dead_letter_count`, `dead_letters_total`, `qdrant_upsert_errors_total{error_type}`, `reconciler_batch_size` |
| Reranker / circuit breaker | `reranker_latency_ms{device,mock}`, `circuit_breaker_state{component}`, `circuit_breaker_opened_total{component,reason}`, `circuit_breaker_requests_total{component,result}` |
| Eval | `eval_recall_at_10{strategy,dataset_version}`, `eval_ndcg_at_10`, `eval_mrr`, `eval_runs_total`, `eval_regression_detected_total`, `eval_last_run_timestamp` |
| Cache | `embedding_cache_hits_total`, `embedding_cache_requests_total`, `negative_cache_*`, `incremental_facets_cache_*` |
| Personalization | `profile_vector_updates_total`, `profile_vector_update_errors_total{reason}`, `personalized_searches_total{cold_start}`, `profile_vector_dimension`, `contextual_profile_used_total{context_type}`, `session_profiles_expired_total`, `gdpr_deletes_total` |
| Scheduler (PS-17) | `scheduler_job_runs_total{job,status}`, `scheduler_job_duration_seconds{job}`, `scheduler_job_last_success_timestamp{job}` (отдельный endpoint `SCHEDULER_METRICS_PORT`, job `oriahs-scheduler`) |
| Rate limit (PS-02) | `rate_limit_rejections_total{route}`, `rate_limiter_failures_total{outcome}` |

## Валидация `X-Request-ID`

`RequestIDMiddleware` (`app/api/middleware/request_id.py`) принимает входящий `X-Request-ID` **только** при `re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value)`. Любой другой заголовок (CRLF, кавычки, пробелы, unicode, длина > 64) заменяется на `uuid4()`; сырое значение заголовка никогда не пишется в логи или спаны. Проверки: `tests/unit/test_request_id_test.py`.

## Алерты Prometheus

Правила: `monitoring/prometheus/alerts.yml`, подключены через `rule_files` в `monitoring/prometheus/prometheus.yml` и смонтированы в `docker-compose.yml` (`prometheus`). Пороги фиксированы в файле (Prometheus не раскрывает `${ENV}` внутри rule files); каждое правило имеет `for`, `labels.owner`, `labels.severity`, `annotations.summary` и `description`.

| Алерт | Условие | `for` | Severity / owner |
|---|---|---|---|
| `ServiceDown` | `up{job=~"oriahs-api\|oriahs-scheduler\|qdrant\|prometheus"} == 0` | 2m | critical / platform |
| `DependencyReadinessFailed` | `readiness_check_status{dependency=~"postgres\|qdrant\|redis"} == 2` | 3m | critical / platform |
| `OutboxPendingGrowing` | `outbox_pending_count > 10000` | 15m | warning / indexing |
| `IndexLagHigh` | `index_lag_seconds > 900` | 10m | warning / indexing |
| `DeadLetterBacklog` | `dead_letter_count > 0` | 10m | warning / indexing |
| `DeadLetterRateHigh` | `increase(dead_letters_total[15m]) > 10` | 5m | critical / indexing |
| `CircuitBreakerOpen` | `circuit_breaker_state{component="reranker"} == 2` | 2m | critical / search |
| `CircuitBreakerRejectionsHigh` | `sum(rate(circuit_breaker_requests_total{result="rejected"}[5m])) > 1` | 5m | warning / search |
| `SearchDegradedRateHigh` | доля `search_degraded_total` > 5% от `fusion_strategy_usage_total` | 10m | warning / search |
| `NightlyEvalStale` | `time() - eval_last_run_timestamp > 93600` (26h) | 15m | warning / search |
| `EvalRecallRegression` | `eval_recall_at_10 - (offset 1d) < -0.02` | 10m | warning / search |
| `EvalRegressionDetected` | `increase(eval_regression_detected_total[1h]) > 0` | 0m | info / search |
| `EmbeddingCacheHitRateLow` | hit ratio < 0.2 при активном трафике | 15m | warning / embedding |
| `SchedulerJobStale` | last success старше расписания (24h → 26h, 1h → 3h) | 10m | warning / platform |
| `SchedulerJobErrors` | `increase(scheduler_job_runs_total{status="error"}[30m]) > 0` | 10m | warning / platform |
| `High5xxRate` | доля `http_requests_total{status=~"5.."}` > 1% | 5m | critical / api |
| `SearchLatencyP99High` | `histogram_quantile(0.99, search_latency_ms_bucket) > 120` (SLO ARCHITECT §11.1) | 10m | warning / search |
| `ProfileVectorDimensionInvalid` | `profile_vector_dimension != 1024` | 10m | warning / personalization |
| `RateLimiterFailOpenSpike` | `increase(rate_limiter_failures_total{outcome="fail_open"}[10m]) > 10` | 5m | warning / api |

### Проверка правил

В CI (`.github/workflows/ci.yml`, job `prometheus-rules`) и локально при наличии Docker:

```bash
docker run --rm --entrypoint /bin/promtool \
  -v "$PWD/monitoring/prometheus:/etc/prometheus:ro" \
  prom/prometheus:v2.54.1 check rules /etc/prometheus/alerts.yml
```

Без Docker структура правил, покрытие сигналов и подключение в Prometheus/compose/CI проверяются unit-тестом `tests/unit/test_metrics_test.py::TestAlertRules`.

## Дашборды Grafana

`grafana/provisioning/dashboards/` (11 JSON-дашбордов) не ссылаются на удалённые labels в PromQL:

- `mvp-search-latency.json` — p99 по `fusion` вместо `tenant_id`;
- `prod-ab-testing.json` / `prod-migration.json` — агрегированные ряды без `experiment_id` / `migration_id`;
- `mvp-overview.json` — добавлены панели rate limit и `scheduler_job_*`;
- `mvp-dead-letters.json` — Postgres `rawSql` с `tenant_id` сохранён (не Prometheus-метка).
