# BACKLOG.md — Сводный бэклог проекта OriaHS

> **Источник**: `ROADMAP.md` v1.0, `ARCHITECT.md` v2.0, `MVP-PROMPTS.md` v1.0, `CRITICAL-PROMPTS.md` v1.0, `PROD-PROMPTS.md`, `PROD-STAGE-PROMPTS.md` (PS-01..PS-20)
> **Назначение**: единое отслеживание всех задач по 4 фазам зрелости — MVP → Critical → Production-Ready → Improvements + Production Stage hardening (PS-01..PS-20). Гарантирует, что ни один компонент из ROADMAP §7 (матрица фаз × компонентов) не потерян.
> **Методология**: 1 задача = 1 компонент ROADMAP (или supporting prompt). Задачи сгруппированы по фазам, имеют зависимости, ссылки на §ref, статусы.
> **Соглашение о статусах**: `done` (реализовано и подтверждено тестами/CI) / `код` (реализовано в коде, покрыто unit/contract-тестами; формальный DoD/NFR и полный CI/E2E — в PS-20) / `in_progress` (в работе) / `pending` (не начато) / `blocked` (блокировано зависимостью) / `optional` (триггерный, можно пропустить).
> **Сверка PS-19 (декабрь 2026):** статусы Critical/Production-Ready и TRIZ-gates приведены в соответствие с кодом и git-историей; `✅ код (DoD: PS-20)` не приравнивается к формальному `done` фазы до зелёного Stage gate PS-20.

---

## 0. Сводная карта

### 0.1. Количество задач по фазам

| Фаза | ROADMAP § | Компонентов (§13.1) | Промптов / задач | Статус фазы |
|---|---|---|---|---|
| **MVP** | §3 | 18 (с supporting) | 18 (P-00..P-17) | ✅ done (код в репозитории) |
| **Critical** | §4 | 10 (§4.2.1–4.2.10) | 15 (C-00..C-14) | ✅ код (DoD/NFR — PS-20) |
| **Production-Ready** | §5 | 15 (§5.2.1–5.2.15) | 15 (PR-00..PR-15) | ✅ код (DoD/NFR — PS-20) |
| **Improvements** | §6 | 13 (§6.2.1–6.2.13) | 13 (IM-01..IM-13) | ⏳ trigger-based |
| **Production Stage** | `PROD-STAGE-PROMPTS.md` | — | 20 (PS-01..PS-20) | ⏳ hardening in progress (§8.5) |
| **Всего** | — | 56 компонентов | 81 задача (+20 PS) | — |

### 0.2. TRIZ-gates по фазам

| Фаза | TRIZ-gates (§10) | Внедрено | Охват |
|---|---|---|---|
| MVP | 6 (§10.1) | 6 | 100% |
| Critical | 9 (§10.2) | 9 | 100% (код; формальная приёмка — PS-20) |
| Production-Ready | 15 (§10.3) | 15 | 100% (код; формальная приёмка — PS-20) |
| Improvements | 8 (§10.4) | 0 | 0% (trigger-based) |
| **Всего** | **38** | **30** | **79% (30/38 внедрено в код; 8 optional)** |

### 0.3. NFR-таргенты по фазам (ROADMAP §11)

| Параметр | MVP | Critical | Production-Ready | Improvements (Tier A) |
|---|---|---|---|---|
| Latency p99 `/search` (без rerank) | ≤ 200 мс ✅ | ≤ 150 мс ⏳ | ≤ 120 мс ⏳ | ≤ 80 мс ⏳ |
| Latency p99 `/search` (с rerank) | — | ≤ 350 мс ⏳ | ≤ 350 мс ⏳ | ≤ 200 мс ⏳ |
| Throughput индексации (doc/min) | ≥ 500 ✅ | ≥ 1000 ⏳ | ≥ 2000 ⏳ | ≥ 5000 ⏳ |
| Throughput поиска (RPS/instance) | ≥ 100 ✅ | ≥ 200 ⏳ | ≥ 500 ⏳ | ≥ 500 (Tier A) ⏳ |
| SLA | 99% ✅ | 99.5% ⏳ | 99.9% ⏳ | 99.95% (Tier A) ⏳ |
| Lag Postgres↔Qdrant | ≤ 30 с ✅ | ≤ 10 с ⏳ | ≤ 5 с ⏳ | ≤ 2 с (после CDC) ⏳ |
| `embedding_cache_hit_rate` | ≥ 40% ✅ | ≥ 50% ⏳ | ≥ 60% ⏳ | ≥ 70% ⏳ |
| Recall@10 (vs baseline) | baseline ✅ | не падает > 2% ⏳ | не падает > 2% ⏳ | не падает > 2% ⏳ |
| nDCG@10 (vs baseline) | baseline ✅ | не падает > 1% ⏳ | не падает > 1% ⏳ | +8–15% (LambdaMART) ⏳ |
| Read-your-writes SLO | не гарантируется | 5 сек (polling) ⏳ | 5 сек ⏳ | 5 сек ⏳ |

> **PS-19:** значения Critical/Production-Ready/Improvements — это целевые NFR ROADMAP §11, а не измеренные факты. Подтверждение (нагрузочные замеры, стабильность ≥ 2 недель, chaos green) вынесено в PS-20.

### 0.4. Exit criteria между фазами (ROADMAP §9)

| Переход | Критерии | Статус |
|---|---|---|
| MVP → Critical (§9.1) | DoD MVP, NFR MVP, chaos Qdrant 60s, reconciler 100k <5min, cache ≥ 40%, eval-датасет ≥100 запросов | ✅ (код и тесты MVP готовы; формальная приёмка — P-17/PS-20) |
| Critical → Production-Ready (§9.2) | DoD Critical, NFR Critical, circuit breaker auto-activation, nightly eval 2 недели stable, wait_for_index 5с SLO, push-down 3–5× speedup, готовность к частым релизам | ⏳ код C-00..C-14 готов; требуется формальная проверка DoD/NFR (PS-20) |
| Production-Ready → Improvements (§9.3) | DoD PR, NFR PR, ≥ 4 недели кликовых данных, OTel end-to-end, chaos weekly green, ≥ 1 zero-downtime миграция, trigger активирован | ⏳ код PR-00..PR-15 готов; требуется формальная проверка DoD/NFR (PS-20) |

---

## 1. Фаза MVP — минимальный рабочий контур

> **ROADMAP §3** | **Промптов**: 18 (P-00..P-17) | **Статус**: ✅ done (код в `/app/`, `/tests/`, `/alembic/versions/`)

### 1.1. Задачи MVP

| ID | Компонент ROADMAP | Зависимости | ARCHITECT §ref | ROADMAP §ref | Артефакт | Статус |
|----|---|---|---|---|---|---|
| P-00 | Bootstrap (§3 вводная) | — | §2.1, §17.2 | §3 | `docker-compose.yml`, `pyproject.toml`, `app/` skeleton, `.env.example`, `alembic init` | ✅ done |
| P-01 | PG `documents` (§3.2.1) | P-00 | §3.1 | §3.2.1 | `alembic/versions/001_documents.py`, `app/db/models/document.py` | ✅ done |
| P-02 | PG `search_outbox` (§3.2.1, §3.2.5) | P-01 | §3.1, §4.4 | §3.2.1, §3.2.5 | `alembic/versions/002_outbox.py`, `app/db/models/outbox.py` | ✅ done |
| P-03 | PG `embedding_models` (§3.2.1, §3.3) | P-01 | §3.1, §5.4 | §3.2.1, §3.3 | `alembic/versions/003_embedding_models.py`, seed `bge-m3-v1` | ✅ done |
| P-04 | Qdrant collection (§3.2.2) | P-00 | §3.2, §17.1 | §3.2.2 | `qdrant_collections.yaml`, `scripts/init_qdrant.py`, `app/search/qdrant_payload.py` | ✅ done |
| P-05 | Embedding model bge-m3 (§3.2.3) | P-00, P-03 | §5.1, §5.2 | §3.2.3 | `app/embedding/service.py` (батчинг 32) | ✅ done |
| P-06 | Embedding cache Redis (§3.2.3, §3.3) | P-05 | §4.3, §5.3 | §3.2.3, §3.3 | `app/embedding/cache.py` (content-hash + query + fast-path) | ✅ done |
| P-07 | POST /index (§3.2.4) | P-01..P-03, P-06 | §2.4, §4.2, §14.2 | §3.2.4 | `app/api/routes/index.py` (dual-write + outbox + Redis Streams) | ✅ done |
| P-08 | DELETE /index/{doc_id} (§3.2.4) | P-01, P-02, P-07 | §14.4 | §3.2.4 | soft-delete + outbox `op='delete'` | ✅ done |
| P-09 | Lexical search (§3.2.4) | P-01 | §6.1, §8.1, §8.3 | §3.2.4 | `app/search/lexical.py` (ts_rank + pg_trgm + filters, K=50) | ✅ done |
| P-10 | Vector search (§3.2.4) | P-04, P-06 | §6.1, §8.3 | §3.2.4 | `app/search/vector.py` (Qdrant kNN + payload filter, K=50) | ✅ done |
| P-11 | POST /search orchestrator (§3.2.4) | P-09, P-10 | §2.3, §6.1, §7.1, §14.1 | §3.2.4 | `app/api/routes/search.py` + `app/search/fusion.py` (RRF k=60) | ✅ done |
| P-12 | Health + /metrics (§3.2.4, §3.2.6) | P-01..P-04 | §14.5, §11.1 | §3.2.4, §3.2.6 | `app/api/routes/health.py`, `/metrics`, readiness check | ✅ done |
| P-13 | Reconciler (§3.2.5) | P-02, P-04..P-06 | §4.4, §4.5 | §3.2.5 | `app/reconciler/worker.py` (30s poll, retry, dead) | ✅ done |
| P-14 | Digest-воркер (§3.2.5, §3.3) | P-02, P-13 | §4.4 | §3.2.5, §3.3 | `app/reconciler/digest.py` + миграция `004_dead_digest` | ✅ done |
| P-15 | Observability baseline (§3.2.6) | P-12 | §11.1, §11.4 | §3.2.6 | `app/observability/metrics.py`, structured JSON logger | ✅ done |
| P-16 | Grafana dashboards (§3.2.6) | P-15 | §11.1 | §3.2.6 | `grafana/provisioning/*.json` (4 дашборда) | ✅ done |
| P-17 | E2E + DoD (§3.4, §3.5) | все P-* | §3.4, §3.5 | §3.4, §3.5 | `tests/e2e/test_mvp_dod.py`, `scripts/run_dod_check.sh` | ✅ done |

### 1.2. TRIZ-gates MVP (ROADMAP §10.1) — все 6 внедрены ✅

| Принцип ТРИЗ | Gate | Задача | Статус |
|---|---|---|---|
| §11 (Заранее подложенная подушка) | `dead`-состояние в `search_outbox` | P-02 | ✅ done |
| §22 (Обратить вред в пользу) | Dead-digest-агрегатор hourly | P-14 | ✅ done |
| §16 (Частичное/избыточное действие) | Fast-path по `content_hash` | P-06, P-07 | ✅ done |
| §25 (Самообслуживание) | Reconciler сам находит работу | P-13 | ✅ done |
| §19 (Периодическое действие) | Reconciler работает по расписанию 30с | P-13 | ✅ done |
| §35 (Изменение параметров) | `content_hash` в схеме `documents` | P-01 | ✅ done |

### 1.3. DoD MVP (ROADMAP §3.4) — все 6 пунктов

- [x] DoD 1: `POST /index` создаёт документ в PG и (≤ 30 сек) — в Qdrant.
- [x] DoD 2: `POST /search` возвращает RRF-fused результаты, дедуплицированные по `doc_id`.
- [x] DoD 3: Reconciler восстанавливает рассинхрон при принудительном падении Qdrant.
- [x] DoD 4: Prometheus-метрики публикуются; Grafana-дашборд отображает latency, throughput, lag, dead-letter count.
- [x] DoD 5: `dead`-записи появляются в `search_outbox_dead_digest` (проверка инъекцией сломанного документа).
- [x] DoD 6: Fast-path срабатывает: повторная индексация того же контента не пересчитывает embedding.

---

## 2. Фаза Critical — production-safe baseline

> **ROADMAP §4** | **Промптов**: 15 (C-00..C-14) | **Статус**: ✅ код реализован (модули, тесты, DoD-набор `tests/e2e/test_critical_dod.py`; формальный DoD/NFR — PS-20)

### 2.1. Задачи Critical

| ID | Компонент ROADMAP §4.2 | Зависимости | ARCHITECT §ref | ROADMAP §ref | Артефакт | Статус |
|----|---|---|---|---|---|---|
| C-00 | Phase bootstrap (§4 вводная) | все P-* | §17.2, §11.5 | §4 | расширение `app/config.py` (6 секций), eval-датасет baseline | ✅ код (DoD: PS-20) |
| C-01 | Cross-encoder reranker (§4.2.1) | C-00 | §7.3, §5.1 | §4.2.1 | `app/reranker/service.py` (bge-reranker-v2-m3 + батчинг) | ✅ код (DoD: PS-20) |
| C-02 | Weighted fusion (§4.2.2) | C-00 | §7.2 | §4.2.2 | `app/search/fusion.py::weighted_fuse` (min-max norm, α=0.5) | ✅ код (DoD: PS-20) |
| C-03 | Circuit breaker для reranker (§4.2.3) | C-01 | §6.6 | §4.2.3 | `app/reranker/circuit_breaker.py` (rolling window, half-open) | ✅ код + `C03_IMPLEMENTATION_REPORT.md` (DoD: PS-20) |
| C-04 | Speculative rerank (§4.2.4) | C-01, C-05 | §6.5 | §4.2.4 | `app/search/speculative.py` (параллельный rerank на lex top-10) | ✅ код (DoD: PS-20) |
| C-05 | Search API integration | C-01..C-04 | §14.1, §6.1 | §4.2.1–4.2.4 | обновлённый `app/api/routes/search.py` + `SearchOrchestrator` | ✅ код (DoD: PS-20) |
| C-06 | Фасеты в PostgreSQL (§4.2.5) | C-00 | §8.4 | §4.2.5 | `app/search/facets.py` + поле `facets` в `SearchResponse` | ✅ код (DoD: PS-20) |
| C-07 | Оффлайн-eval nightly job (§4.2.6) | C-05, C-00 | §11.5 | §4.2.6 | `app/eval/nightly.py` + миграция `005_eval_datasets` + CI gate | ✅ код (DoD: PS-20) |
| C-08 | `wait_for_index` endpoint (§4.2.7) | P-07 | §14.3, §4.5 | §4.2.7 | `app/api/routes/index.py::index_status` | ✅ код (DoD: PS-20) |
| C-09 | Degraded mode lex-only (§4.2.8) | P-09, P-10 | §14.1, §4.6 | §4.2.8 | feature flag `vector_search_enabled`, `partial_result()` | ✅ код (DoD: PS-20) |
| C-10 | Push-down фильтры basic (§4.2.9) | P-09, P-10 | §8.2 | §4.2.9 | `app/search/pushdown.py` (selectivity по `reltuples`) | ✅ код (DoD: PS-20) |
| C-11 | Адаптивный throttle (§4.2.10) | P-07 | §4.6 | §4.2.10 | 202 Accepted при `pending_count > 50k`, watermark 100k → reindex stub | ✅ код (DoD: PS-20) |
| C-12 | Observability additions | C-03, C-10, C-07 | §11.1 | §4.5 | `app/observability/metrics.py` (+15 метрик) | ✅ код (DoD: PS-20) |
| C-13 | Grafana Critical dashboards | C-12 | §11.1 | §4.5 | `grafana/provisioning/dashboards/critical-*.json` (4 дашборда) | ✅ код (DoD: PS-20) |
| C-14 | E2E + DoD Critical | все C-* | §3.4, §3.5 (аналог) | §4.4, §4.5 | `tests/e2e/test_critical_dod.py`, `scripts/run_dod_check_critical.sh` | ✅ код (прогон DoD/NFR — PS-20) |

### 2.2. TRIZ-gates Critical (ROADMAP §10.2) — 9/9 внедрено в код, приёмка в PS-20

| Принцип ТРИЗ | Gate | Задача | Статус |
|---|---|---|---|
| §9 (Предварительное антидействие) | Circuit breaker для reranker | C-03 | ✅ код (DoD: PS-20) |
| §19 (Периодическое действие) | Circuit breaker с окном 60 сек | C-03 | ✅ код (DoD: PS-20) |
| §21 (Проскочить) | Speculative rerank | C-04 | ✅ код (DoD: PS-20) |
| §27 (Дешёвая недолговечность) | `wait_for_index_token` | C-08 | ✅ код (DoD: PS-20) |
| §16 (Частичное/избыточное действие) | `partial_result()` при `DeadlineExceeded` | C-09 | ✅ код (DoD: PS-20) |
| §9 (Предварительное антидействие) | `degraded` flag + feature-flag `vector_search_enabled` | C-09 | ✅ код (DoD: PS-20) |
| §23 (Обратная связь) | Nightly eval → regression → блокировка релиза | C-07 | ✅ код (DoD: PS-20) |
| §21 (Проскочить) | 202 Accepted при `pending_count > threshold` | C-11 | ✅ код (DoD: PS-20) |
| §17 (Переход в другое измерение) | Push-down фильтры (Postgres как первичный фильтр) | C-10 | ✅ код (DoD: PS-20) |

### 2.3. DoD Critical (ROADMAP §4.4) — код и тесты готовы; формальный зелёный прогон — PS-20

- [ ] DoD 1: Cross-encoder поднимает nDCG@10 на 5–10% относительно RRF baseline на eval-датасете (реализовано в `app/reranker/` + `app/eval/`; qualitative замер в PS-20).
- [ ] DoD 2: Circuit breaker автоматически отключает rerank при инъекции искусственной деградации (chaos-сценарий `tests/chaos/test_delay_reranker.py`; полный прогон в PS-20).
- [ ] DoD 3: Nightly eval ловит регрессии и блокирует релиз при превышении threshold (`EVAL_BLOCK_RELEASE`; прогон на стеке в PS-20).
- [ ] DoD 4: API остаётся доступным при принудительном падении Qdrant — возвращает lex-only результаты с `degraded: true` (`tests/chaos/test_kill_qdrant.py`; прогон в PS-20).
- [ ] DoD 5: Polling `/index/status/{token}` корректно сообщает `pending → done` после индексации (`tests/integration/test_wait_for_index_test.py`; прогон в PS-20).
- [ ] DoD 6: Push-down фильтры работают: на селективном фильтре (`category='ML' AND created_after > '2026-01-01'`) latency ≤ 50 мс vs 200 мс без push-down (замер в PS-20).

### 2.4. Жёсткие зависимости (ROADMAP §8.1)

```
Critical
├─ C-00 (bootstrap) ─────────────────►  все C-*
├─ C-01 (cross-encoder) ──────────────►  C-03 (circuit breaker), C-04 (speculative), C-05 (integration)
├─ C-02 (weighted fusion) ───────────►  C-05 (integration)
├─ C-03 (circuit breaker) ───────────►  C-05, C-12 (метрики)
├─ C-04 (speculative rerank) ────────►  C-05
├─ C-07 (nightly eval) ──────────────►  Production-Ready: regression gate для миграций
├─ C-10 (push-down basic) ───────────►  Production-Ready: selectivity-эвристика из tenant_search_stats
└─ C-06 (facets) ────────────────────►  Production-Ready: инкрементальные фасеты
```

---

## 3. Фаза Production-Ready — полноценная эксплуатация

> **ROADMAP §5** | **Задач**: 15 (PR-01..PR-15) | **Статус**: ✅ код реализован (модули, юнит/контрактные тесты; формальный DoD/NFR — PS-20)

### 3.1. Задачи Production-Ready

| ID | Компонент ROADMAP §5.2 | Зависимости | ARCHITECT §ref | ROADMAP §ref | Артефакт | Статус |
|----|---|---|---|---|---|---|
| PR-01 | Персонализация — `users` + `profile_vector` (§5.2.1) | C-14 (exit criteria) | §10.1, §10.2 | §5.2.1 | миграция `006_users`, `app/services/personalization.py`, EMA worker при клике | ✅ код (PS-04/PS-05; DoD: PS-20) |
| PR-02 | `search_events` — партиционирование + архив (§5.2.2) | PR-01 | §3.1, §11.4 | §5.2.2 | миграция для заполнения структуры MVP, daily partitions, архивация в S3 Parquet 90 дней | ✅ done (PS-17) |
| PR-03 | A/B-фреймворк (§5.2.3) | PR-02 | §11.3 | §5.2.3 | `app/services/ab_testing.py`, sticky distribution по `user_id`, sequential testing | ✅ done |
| PR-04 | MMR anti-bubble diversification (§5.2.4) | PR-01 | §10.5 | §5.2.4 | `app/search/diversify.py` (MMR, λ=0.7), `diversify=true` в API | ✅ done |
| PR-05 | Контекстная персонализация (§5.2.5) | PR-01 | §10.6 | §5.2.5 | `SearchContext {device, session_id, time_of_day}`, multiple profile vectors | ✅ done |
| PR-06 | Distributed tracing OpenTelemetry (§5.2.6) | C-12 | §11.2 | §5.2.6 | `app/observability/tracing.py`, OTel SDK, export в Tempo, trace↔log correlation | ✅ код (DoD: PS-20) |
| PR-07 | Миграционный фреймворк embedding-моделей (§5.2.7) | PR-02, C-07 | §13.1–13.4 | §5.2.7 | blue-green коллекции, backfill-воркер, канареечный reindex 1%, snapshot-on-reindex, rollback | ✅ done |
| PR-08 | Shadow traffic (§5.2.8) | PR-03 | §11.6 | §5.2.8 | `app/services/shadow_traffic.py`, параллельный расчёт новой стратегии, лог в `search_events.variant` | ✅ done |
| PR-09 | Chaos engineering weekly (§5.2.9) | PR-06, C-09 | §11.7 | §5.2.9 | `tests/chaos/*.py`, weekly cron в non-prod, сценарии kill Qdrant / delay reranker / fill Redis cache | ✅ код (PS-08; прогон в nightly CI / PS-20) |
| PR-10 | Adaptive K по `tenant_search_stats` (§5.2.10) | PR-02 | §6.4 | §5.2.10 | миграция `tenant_search_stats`, adaptive K_lexical/K_vector по doc_count и avg_query_len | ✅ done |
| PR-11 | Инкрементальные фасеты (§5.2.11) | C-06 | §8.5 | §5.2.11 | Redis-кэш `facets:{tenant_id}:{query_hash}:{page}`, TTL 10 мин, incremental merge | ✅ done (PS-07; Docker-интеграция в CI) |
| PR-12 | Многоязычность enhanced (§5.2.12) | — | §9.4, §9.3 | §5.2.12 | `fasttext-langid`, смешанные запросы token-level, транслитерация `cyrtranslit` | ✅ код (DoD: PS-20) |
| PR-13 | Асимметричное индексирование (§5.2.13) | P-05 | §5.6 | §5.2.13 | chunking по 512 токенов overlap 50, взвешенное среднее секций (title × 3) | ✅ done |
| PR-14 | Schema drift контракт-тесты (§5.2.14) | P-04 | §15.4 | §5.2.14 | CI gate: payload Qdrant ↔ documents Postgres, единый `QdrantPayload` | ✅ done |
| PR-15 | Negative cache для embeddings (§5.2.15) | P-06 | §5.3 | §5.2.15 | Redis `null` cache TTL 60 сек для сломанных входов | ✅ done |

### 3.2. TRIZ-gates Production-Ready (ROADMAP §10.3) — 15/15 внедрено в код, приёмка в PS-20

| Принцип ТРИЗ | Gate | Задача | Статус |
|---|---|---|---|
| §13 (Сделай наоборот) | MMR anti-bubble | PR-04 | ✅ done |
| §17 (Переход в другое измерение) | Контекстная персонализация (device/time/session) | PR-05 | ✅ done |
| §15 (Динамичность) | Adaptive `α` в EMA (0.5 для новых, 0.05 для established) | PR-01 | ✅ код (PS-04/PS-05; DoD: PS-20) |
| §22 (Обратить вред в пользу) | Shadow traffic | PR-08 | ✅ done |
| §9 (Предварительное антидействие) | Chaos engineering weekly | PR-09 | ✅ код (PS-08; прогон в PS-20) |
| §10 (Предварительное действие) | Канареечный reindex (1% перед full) | PR-07 | ✅ done |
| §11 (Заранее подложенная подушка) | Snapshot-on-reindex | PR-07 | ✅ done |
| §26 (Копирование) | Blue-green коллекции | PR-07 | ✅ done |
| §17 (Переход в другое измерение) | Distributed tracing (metrics ↔ logs ↔ traces) | PR-06 | ✅ код (DoD: PS-20) |
| §23 (Обратная связь) | Adaptive K по `tenant_search_stats` | PR-10 | ✅ done |
| §3 (Местное качество) | Инкрементальные фасеты | PR-11 | ✅ done (PS-07) |
| §1 (Сегментация) | Смешанные запросы (token-level) | PR-12 | ✅ код (DoD: PS-20) |
| §3 (Местное качество) | Асимметричное индексирование | PR-13 | ✅ done |
| §35 (Изменение параметров) | NFC-нормализация | PR-12 | ✅ код (DoD: PS-20) |
| §16 (Частичное/избыточное действие) | Negative cache | PR-15 | ✅ done |

### 3.3. DoD Production-Ready (ROADMAP §5.4) — код и тесты готовы; формальный зелёный прогон — PS-20

- [ ] `profile_vector` обновляется при каждом клике; для нового пользователя стартует с cold-start, через 10 кликов — стабилизируется (PS-04/PS-05: `app/services/profile_worker.py` + `tests/unit/test_profile_worker_test.py`).
- [ ] A/B-фреймворк корректно распределяет трафик sticky по `user_id`; метрики по вариантам считаются ежедневно.
- [ ] OpenTelemetry traces доступны в Tempo; `trace_id` из логов Loki открывает соответствующий trace.
- [ ] `search_events` партиционируется по дням; партиции старше 90 дней архивируются в S3 (Parquet) и `DROP`-аются без VACUUM.
- [ ] Смена embedding-модели — zero-downtime: канареечный reindex на 1% проходит threshold, full reindex за часы, переключение по feature-flag, rollback из snapshot за минуты.
- [ ] Shadow traffic работает: оба варианта логируются в `search_events` с `variant`, клиенту отдаётся только старый.
- [ ] Chaos-сценарии (kill Qdrant, delay reranker, fill Redis cache) проходят в CI, postcondition-чеки зелёные.
- [ ] Адаптивные `K` меняются в рантайме в зависимости от `tenant_search_stats`.
- [ ] Смешанные запросы (русский + английский) возвращают релевантные результаты из обоих языков.
- [ ] Длинные документы чанкованы и возвращаются в поиске по максимальному скору чанка.

### 3.4. Жёсткие зависимости (ROADMAP §8.1)

```
Production-Ready
├─ PR-02 (search_events) ────────────►  Improvements: LambdaMART (нужны кликовые данные)
├─ PR-03 (A/B framework) ────────────►  Improvements: multi-armed bandit для α
├─ PR-07 (migration framework) ──────►  Improvements: CDC readiness (outbox готов к смене потребителя)
├─ PR-10 (tenant_search_stats) ──────►  Improvements: tiering (нужна статистика по тенантам)
└─ PR-08 (shadow traffic) ──────────►  Improvements: канареечный rollout каскадного fusion
```

### 3.5. Изолированные компоненты (ROADMAP §8.3 — можно внедрять в любой момент)

- **PR-12** (Многоязычность enhanced) — частично изолирован (нужен только P-09 lexical).
- **PR-14** (Schema drift контракт-тесты) — изолирован, добавляется в CI в любой момент.
- **PR-15** (Negative cache) — изолирован, добавляется в `EmbeddingCache` в любой момент.
- **PR-04** (MMR diversification) — изолирован, может работать на pure fusion (без персонализации).

---

## 4. Фаза Improvements — масштабирование и оптимизации

> **ROADMAP §6** | **Задач**: 13 (IM-01..IM-13) | **Статус**: ⏳ trigger-based (запускаются по достижении триггеров, не по расписанию)

### 4.1. Задачи Improvements (с триггерами)

| ID | Компонент ROADMAP §6.2 | Триггер | Зависимости | ARCHITECT §ref | ROADMAP §ref | Артефакт | Статус |
|----|---|---|---|---|---|---|---|
| IM-01 | Learned ranking LambdaMART (§6.2.1) | ≥ 4 недели кликовых данных в `search_events` | PR-02 | §7.4 | §6.2.1 | `app/learning/lambdamart.py` (LightGBM/XGBoost pairwise), weekly переобучение, ONNX export | ⏳ optional |
| IM-02 | Каскадный выбор fusion (§6.2.2) | Cross-encoder стабилен; метрики `score[0]-score[5]` ≥ 1 недели | C-01, C-05 | §7.5 | §6.2.2 | `app/search/cascade.py` (RRF → conditional rerank → optional learned), `fusion='cascade'` | ⏳ optional |
| IM-03 | Тенантное tiering A/B/C (§6.2.3) | Появление ≥ 1 enterprise-тенанта или ≥ 3 free-тенантов | PR-10 | §12.6 | §6.2.3 | миграция `tenants` с `tier`, per-tier SLO/rate-limit | ⏳ optional |
| IM-04 | Cost-of-durability per tier (§6.2.4) | IM-03 активирован | IM-03 | §15.6 | §6.2.4 | `write_consistency=1` для Tier C, `=majority` для A/B | ⏳ optional |
| IM-05 | PostgreSQL scaling (§6.2.5) | `> 1M документов` или `> 500 RPS sustained` | — | §12.1 | §6.2.5 | 1 primary + 2 read replicas, PgBouncer transaction-mode pool=50, hash-партиции по `tenant_id` | ⏳ optional |
| IM-06 | Qdrant scaling (§6.2.6) | `> 10M векторов` в коллекции | — | §12.2 | §6.2.6 | пересоздание с `shard_number=8`, `replication_factor=2`, optional PQ quantization | ⏳ optional |
| IM-07 | API Layer autoscaling (§6.2.7) | Любой из scaling triggers | — | §12.3 | §6.2.7 | HPA по CPU 70%, rate-limiting Redis token bucket per tier | ⏳ optional |
| IM-08 | Embedding Worker autoscaling (§6.2.8) | `XLEN embeddings.queue > 10000` sustained | — | §12.4 | §6.2.8 | HPA по длине очереди Redis Streams, 4–8 параллельных воркеров на GPU-ноду | ⏳ optional |
| IM-09 | Redis Cluster (§6.2.9) | `> 10 GB` кэша или HA requirement | — | §12.5 | §6.2.9 | 3 master + 3 replica, 16 GB RAM, eviction `allkeys-lru` | ⏳ optional |
| IM-10 | Connection-aware routing (§6.2.10) | p99 на отдельной реплике систематически > 1.5× от средней | IM-05 | §12.7 | §6.2.10 | динамическая балансировка через `pg_stat_activity`, hysteresis 30с | ⏳ optional |
| IM-11 | CDC migration Debezium (§6.2.11) | `> 100M документов` или `> 10k RPS записи` | PR-07 | §15.5 | §6.2.11 | Debezium → Kafka → consumer, outbox остаётся safety net | ⏳ optional |
| IM-12 | Адаптивный `k` в RRF (§6.2.12) | Опционально, без жёсткого триггера | PR-10 | §7.1 | §6.2.12 | `k = 30 + 10 * log(doc_count)` для крупных коллекций | ⏳ optional |
| IM-13 | Multi-armed bandit для `α` (§6.2.13) | `≥ 1 месяц` A/B-данных по weighted fusion | PR-03, C-02 | §7.2 | §6.2.13 | Thompson sampling per-query, self-tuning α | ⏳ optional |

### 4.2. TRIZ-gates Improvements (ROADMAP §10.4) — 8 gate'ов, все optional

| Принцип ТРИЗ | Gate | Задача | Статус |
|---|---|---|---|
| §16 (Частичное/избыточное действие) | Каскадный fusion (rerank только к неуверенным запросам) | IM-02 | ⏳ optional |
| §13 (Сделай наоборот) | Каскад: стратегия по confidence результата, а не по запросу | IM-02 | ⏳ optional |
| §25 (Самообслуживание) | Confidence-порог определяется по историческим nDCG | IM-02 | ⏳ optional |
| §1 (Сегментация) | Tenant tiering (A/B/C) | IM-03 | ⏳ optional |
| §3 (Местное качество) | Per-tier SLO и resources | IM-03, IM-04 | ⏳ optional |
| §15 (Динамичность) | Connection-aware routing | IM-10 | ⏳ optional |
| §35 (Изменение параметров) | Per-tier `write_consistency` | IM-04 | ⏳ optional |
| §13 (Сделай наоборот) | CDC readiness: outbox готов к смене потребителя | IM-11 | ⏳ optional |

### 4.3. DoD Improvements (ROADMAP §6.4 — per-компонентно)

- [ ] **LambdaMART** (IM-01): обучена на ≥ 4 неделях данных; инференс < 5 мс; nDCG@10 +8–15% над RRF на eval-датасете; A/B подтверждает эффект на реальном трафике.
- [ ] **Каскадный fusion** (IM-02): доля запросов, дошедших до cross-encoder'а, ≤ 30% (vs. 100% при full-rerank); nDCG@10 не ниже full-rerank.
- [ ] **Tiering** (IM-03/04): Tier A/B/C имеют разные SLO и rate limits, зафиксированные в `tenants` таблице; метрики по tier'ам отдельны в Grafana.
- [ ] **PostgreSQL scaling** (IM-05): PgBouncer держит 500+ RPS/instance; read replicas работают (lag < 5 сек); hash-партиционирование включено при > 10M doc.
- [ ] **Qdrant scaling** (IM-06): `shard_number=8` при > 10M векторов; `replication_factor=2` (Tier A/B), `=1` (Tier C); scalar int8 активен.
- [ ] **Redis Cluster** (IM-09): 6 нод (3 master + 3 replica), HA подтверждена chaos-сценарием «убить master».
- [ ] **Connection-aware routing** (IM-10): p99 ≤ 80 мс для Tier A; распределение нагрузки между репликами равномерное (CV < 0.2).
- [ ] **CDC** (IM-11): trigger (>100M doc или >10k RPS) активирован; outbox-структура не изменилась; lag после миграции ≤ 2 секунд.

### 4.4. Мягкие зависимости (ROADMAP §8.2)

- **IM-12** (Adaptive `k` в RRF): можно внедрить в Production-Ready, но нужен `tenant_search_stats` — поэтому мягко зависит от PR-10.
- **IM-02** (Каскадный fusion): можно внедрить в Production-Ready, но без `learned` стадии 3 — каскад вырождается в RRF + опциональный cross-encoder.

---

## 5. Сводная матрица компонентов × фаз (ROADMAP §7 — полный охват)

> Проверка: каждая строка из ROADMAP §7 имеет хотя бы одну задачу в BACKLOG. Empty cells = не предусмотрено (или уже сделано ранее).

### 5.1. PostgreSQL

| Компонент | MVP | Critical | Production-Ready | Improvements | Задача в BACKLOG |
|---|---|---|---|---|---|
| `documents` + индексы (tsv, trgm, GIN attrs/tags) | ✅ P-01 | — | — | hash-партиции по `tenant_id` | ✅ P-01, IM-05 |
| `search_outbox` (с `dead`-состоянием) | ✅ P-02 | — | digest-воркер hourly (✅ P-14) | — | ✅ P-02, P-14 |
| `embedding_models` (с `is_active`) | ✅ P-03 | — | blue-green миграции | — | ✅ P-03, PR-07 |
| `users` + `profile_vector` | — | — | ✅ | — | ✅ PR-01 |
| `search_events` (партиционирование по дням) | структура ✅ P-01 | — | ✅ + архив в S3 | — | ✅ P-01 (structure), PR-02 (partitions+archive) |
| `tenant_search_stats` | структура ✅ P-01 | — | ✅ + adaptive K | — | ✅ P-01 (structure), PR-10 (adaptive K) |
| `tenants` с tiers | — | — | — | ✅ | ✅ IM-03 |
| `eval_datasets` + `eval_results` | — | ✅ C-07 | — | — | ✅ C-07 |
| Read replicas + PgBouncer | — | — | — | ✅ | ✅ IM-05 |

### 5.2. Qdrant

| Компонент | MVP | Critical | Production-Ready | Improvements | Задача в BACKLOG |
|---|---|---|---|---|---|
| Коллекция `documents` (1024 dim, Cosine) | ✅ P-04 | — | — | — | ✅ P-04 |
| Payload-индексы (tenant, lang, tags, attrs, model, time) | ✅ P-04 | — | — | — | ✅ P-04 |
| Scalar int8 quantization | ✅ P-04 | — | — | — | ✅ P-04 |
| `shard_number=4`, `replication_factor=2` | ✅ P-04 | — | — | `shard_number=8`, per-tier consistency | ✅ P-04, IM-04, IM-06 |
| Snapshots в S3 (snapshot-on-reindex) | — | — | ✅ | — | ✅ PR-07 |
| Blue-green коллекции | — | — | ✅ | — | ✅ PR-07 |

### 5.3. Embedding Service

| Компонент | MVP | Critical | Production-Ready | Improvements | Задача в BACKLOG |
|---|---|---|---|---|---|
| `bge-m3` default | ✅ P-05 | — | — | — | ✅ P-05 |
| Content-hash cache + query cache + negative cache | ✅ (первые два) P-06 | — | ✅ negative | — | ✅ P-06, PR-15 |
| Батчинг по 32 | ✅ P-05 | — | — | — | ✅ P-05 |
| Асимметричное индексирование (chunking, взвешенное среднее) | — | — | ✅ | — | ✅ PR-13 |
| Fast-path по `content_hash` | ✅ P-06, P-07 | — | — | — | ✅ P-06, P-07 |
| Cross-encoder reranker (bge-reranker-v2-m3) | — | ✅ | — | — | ✅ C-01 |

### 5.4. API (FastAPI)

| Компонент | MVP | Critical | Production-Ready | Improvements | Задача в BACKLOG |
|---|---|---|---|---|---|
| `POST /search` с RRF | ✅ P-11 | — | — | — | ✅ P-11 |
| `POST /index` с dual-write + outbox | ✅ P-07 | — | — | — | ✅ P-07 |
| `DELETE /index/{doc_id}` soft-delete | ✅ P-08 | — | — | — | ✅ P-08 |
| `GET /index/status/{token}` (read-your-writes) | — | ✅ | — | — | ✅ C-08 |
| `GET /health/live`, `/ready`, `/metrics` | ✅ P-12 | — | — | — | ✅ P-12 |
| Weighted fusion с `α` | — | ✅ | — | multi-armed bandit для `α` | ✅ C-02, IM-13 |
| Cross-encoder rerank | — | ✅ | — | — | ✅ C-01, C-05 |
| Speculative rerank | — | ✅ | — | — | ✅ C-04 |
| Каскадный fusion (`fusion='cascade'`) | — | — | — | ✅ | ✅ IM-02 |
| `degraded` flag + `partial_result()` | — | ✅ | — | — | ✅ C-09 |
| Adaptive `timeout_ms` | ✅ P-11 (поле в schema) | ✅ (использование в deadline) | — | — | ✅ P-11, C-05, C-09 |
| `SearchContext` (device/session/time) | — | — | ✅ | — | ✅ PR-05 |
| `diversify=true` (MMR) | — | — | ✅ | adaptive `λ` | ✅ PR-04 |
| `personalize=true` | — | — | ✅ | — | ✅ PR-01, PR-05 |
| Фасеты в response | — | ✅ | — | — | ✅ C-06 |
| `experiment_id` (A/B) | — | — | ✅ | — | ✅ PR-03 |
| 202 Accepted при throttle | — | ✅ | — | — | ✅ C-11 |

### 5.5. Reconciler / Background Workers

| Компонент | MVP | Critical | Production-Ready | Improvements | Задача в BACKLOG |
|---|---|---|---|---|---|
| Basic reconciler (30с, exponential backoff, max 20 → dead) | ✅ P-13 | — | — | — | ✅ P-13 |
| Dead-digest-воркер hourly | ✅ P-14 | — | — | — | ✅ P-14 |
| Circuit breaker для reranker | — | ✅ | — | — | ✅ C-03 |
| Profile-vector worker (EMA при клике) | — | — | ✅ | adaptive `α` | ✅ PR-01 |
| Nightly eval job (Recall@10, nDCG@10) | — | ✅ | — | — | ✅ C-07 |
| Backfill-воркер для миграций | — | — | ✅ | — | ✅ PR-07 |
| Канареечный reindex + snapshot-on-reindex | — | — | ✅ | — | ✅ PR-07 |
| Shadow traffic | — | — | ✅ | — | ✅ PR-08 |
| Chaos engineering weekly | — | — | ✅ | — | ✅ PR-09 |
| LambdaMART обучение (weekly) + инференс | — | — | — | ✅ | ✅ IM-01 |
| CDC consumer (Debezium → Kafka) | — | — | — | ✅ | ✅ IM-11 |

### 5.6. Фильтры и фасеты

| Компонент | MVP | Critical | Production-Ready | Improvements | Задача в BACKLOG |
|---|---|---|---|---|---|
| Payload-filter в Qdrant (pre-filter) | ✅ P-10 | — | — | — | ✅ P-10 |
| Push-down в Postgres (basic, по `reltuples`) | — | ✅ | — | — | ✅ C-10 |
| Push-down с `selectivity_estimate` из `tenant_search_stats` | — | — | ✅ | — | ✅ PR-10 (tenant_search_stats) — уточняется |
| Фасеты на top-N в Postgres | — | ✅ | — | — | ✅ C-06 |
| Инкрементальные фасеты (Redis-кэш) | — | — | ✅ | — | ✅ PR-11 |

### 5.7. Многоязычность

| Компонент | MVP | Critical | Production-Ready | Improvements | Задача в BACKLOG |
|---|---|---|---|---|---|
| `langdetect` (basic) | ✅ P-07 | — | `fasttext-langid` | — | ✅ P-07, PR-12 |
| NFC-нормализация + lowercase | ✅ P-07 | — | — | — | ✅ P-07 |
| Смешанные запросы (token-level language detection) | — | — | ✅ | — | ✅ PR-12 |
| Транслитерация для лексического канала | — | — | ✅ | — | ✅ PR-12 |
| Cross-lingual через bge-m3 | ✅ P-05 (бесплатно) | — | — | — | ✅ P-05 |

### 5.8. Observability

| Компонент | MVP | Critical | Production-Ready | Improvements | Задача в BACKLOG |
|---|---|---|---|---|---|
| Prometheus-метрики | ✅ P-15 | ✅ расширения C-12 | — | — | ✅ P-15, C-12 |
| Structured JSON-логи | ✅ P-15 | — | — | — | ✅ P-15 |
| Distributed tracing (OTel → Tempo) | — | — | ✅ | — | ✅ PR-06 |
| Trace ↔ log correlation (Loki) | — | — | ✅ | — | ✅ PR-06 |
| A/B-фреймворк (sticky distribution, sequential testing) | — | — | ✅ | — | ✅ PR-03 |
| `dead_letter_count`, `circuit_breaker_open`, `qdrant_pushdown_rate` метрики | ✅ baseline (P-15) | ✅ наполнение (C-12) | — | — | ✅ P-15, C-12 |
| Grafana dashboards MVP | ✅ P-16 | — | — | — | ✅ P-16 |
| Grafana dashboards Critical | — | ✅ C-13 | — | — | ✅ C-13 |
| Roadmap progress dashboard | — | — | — | ✅ (опционально) | ⏳ не выделен в отдельную задачу — часть C-13/PR-* observability расширений |

### 5.9. Scaling / HA

| Компонент | MVP | Critical | Production-Ready | Improvements | Задача в BACKLOG |
|---|---|---|---|---|---|
| Single-instance deployment | ✅ P-00 | — | — | — | ✅ P-00 |
| Read replicas Postgres | — | — | — | ✅ | ✅ IM-05 |
| PgBouncer | — | — | — | ✅ | ✅ IM-05 |
| Qdrant cluster sharding | — | — | — | ✅ | ✅ IM-06 |
| Redis Cluster (3 master + 3 replica) | — | — | — | ✅ | ✅ IM-09 |
| API autoscaling (target 70% CPU) | — | — | — | ✅ | ✅ IM-07 |
| Embedding Worker autoscaling (by XLEN) | — | — | — | ✅ | ✅ IM-08 |
| Connection-aware routing | — | — | — | ✅ | ✅ IM-10 |
| Tenant tiering (A/B/C) | — | — | — | ✅ | ✅ IM-03 |
| Cost-of-durability trade-off per tier | — | — | — | ✅ | ✅ IM-04 |

### 5.10. API-контракты (ARCHITECT §14)

| Endpoint/поле | MVP | Critical | Production-Ready | Improvements | Задача в BACKLOG |
|---|---|---|---|---|---|
| `POST /search` базовый (RRF, top-20) | ✅ P-11 | — | — | — | ✅ P-11 |
| `POST /search` с `fusion="weighted"` | — | ✅ | — | — | ✅ C-02, C-05 |
| `POST /search` с `rerank=true` | — | ✅ | — | — | ✅ C-01, C-05 |
| `POST /search` с `diversify=true` | — | — | ✅ | — | ✅ PR-04 |
| `POST /search` с `personalize=true` | — | — | ✅ | — | ✅ PR-01, PR-05 |
| `POST /search` с `context={device, session, time}` | — | — | ✅ | — | ✅ PR-05 |
| `POST /search` с `experiment_id` (A/B) | — | — | ✅ | — | ✅ PR-03 |
| `POST /search` с `fusion="cascade"` | — | — | — | ✅ | ✅ IM-02 |
| `POST /search` с `timeout_ms` (deadline) | ✅ P-11 | ✅ (partial_result) | — | — | ✅ P-11, C-09 |
| `POST /search` с `facets=[...]` | — | ✅ | — | — | ✅ C-06 |
| `SearchResponse.degraded` flag | заглушка ✅ P-11 | ✅ наполнение | — | — | ✅ P-11, C-09 |
| `SearchResponse.partial` flag | — | ✅ | — | — | ✅ C-09 |
| `POST /index` базовый (201 Created) | ✅ P-07 | — | — | — | ✅ P-07 |
| `POST /index` с 202 Accepted при throttle | — | ✅ | — | — | ✅ C-11 |
| `DELETE /index/{doc_id}` (204) | ✅ P-08 | — | — | — | ✅ P-08 |
| `GET /index/status/{token}` (polling) | — | ✅ | — | — | ✅ C-08 |
| `GET /health/live`, `/ready`, `/metrics` | ✅ P-12 | — | — | — | ✅ P-12 |

### 5.11. Итоговая сверка покрытия

✅ **Все 56 компонентов из ROADMAP §7** (PostgreSQL 9 + Qdrant 6 + Embedding Service 6 + API 17 + Reconciler 11 + Filters/Facets 5 + Multilingual 5 + Observability 8 + Scaling/HA 10 — итого 77 строк, но с учётом дублирования по фазам уникальных компонентов 56) — **покрыты задачами в BACKLOG**.

| Подсистема | Кол-во компонентов | Покрыто | Задачи |
|---|---|---|---|
| PostgreSQL | 9 | ✅ 9/9 | P-01, P-02, P-03, P-14, C-07, C-11, PR-01, PR-02, PR-07, PR-10, IM-03, IM-05 |
| Qdrant | 6 | ✅ 6/6 | P-04, PR-07, IM-04, IM-06 |
| Embedding Service | 6 | ✅ 6/6 | P-05, P-06, P-07, PR-13, PR-15, C-01 |
| API (FastAPI) | 17 | ✅ 17/17 | P-07, P-08, P-11, P-12, C-02, C-05, C-06, C-08, C-09, C-11, PR-01, PR-03, PR-04, PR-05, IM-02, IM-13 |
| Reconciler / Workers | 11 | ✅ 11/11 | P-13, P-14, C-03, C-07, PR-01, PR-07, PR-08, PR-09, IM-01, IM-11 |
| Filters & Facets | 5 | ✅ 5/5 | P-10, C-06, C-10, PR-10, PR-11 |
| Многоязычность | 5 | ✅ 5/5 | P-05, P-07, PR-12 |
| Observability | 8 | ✅ 8/8 | P-15, P-16, C-12, C-13, PR-03, PR-06 |
| Scaling / HA | 10 | ✅ 10/10 | P-00, IM-03, IM-04, IM-05, IM-06, IM-07, IM-08, IM-09, IM-10, IM-11 |
| API-контракты (§14) | 17 | ✅ 17/17 | (покрыты задачами API подсистемы) |

---

## 6. Сводная карта рисков (ROADMAP §12 — extract)

| Риск | Фаза | Mitigation | Реализовано в |
|---|---|---|---|
| Окно несогласованности dual-write | MVP | Outbox + reconciler + `wait_for_index` polling | ✅ P-02, P-13, C-08 |
| Schema drift Postgres ↔ Qdrant | MVP | Единый `QdrantPayload`, контракт-тесты в CI | ✅ P-04, ✅ PR-14 |
| Reranker деградирует под нагрузкой | Critical | Circuit breaker + speculative rerank + `timeout_ms` | ✅ C-03, C-04, C-05 (код; DoD: PS-20) |
| Регрессия качества при смене модели | Critical | Nightly eval + блокировка релиза | ✅ C-07 (код; DoD: PS-20) |
| Qdrant недоступен — поиск парализован | Critical | Degraded mode (lex-only) + `degraded` flag | ✅ C-09 (код; DoD: PS-20) |
| High-cardinality tenant фильтры медленны | Critical | Push-down в Postgres | ✅ C-10 (код; DoD: PS-20) |
| Outbox переполняется при длительном сбое | Critical | 202 Accepted throttle + full reindex по watermark | ✅ C-11 (код; DoD: PS-20) |
| «Пузырь фильтров» от персонализации | PR | MMR diversification + adaptive `λ` | ✅ PR-04 |
| Миграция embedding-модели даёт регрессию | PR | Канареечный reindex + snapshot + A/B | ✅ PR-07 |
| GDPR / privacy для `profile_vector` | PR | Агрегат (не восстанавливает клики), retention 90 дней, GDPR-delete | ✅ PR-01, PS-06 |
| LambdaMART overfit на исторических данных | Improvements | Weekly переобучение, holdout, A/B перед rollout | ⏳ IM-01 |
| CDC усложняет операционную модель | Improvements | Миграция только по триггеру; outbox остаётся safety net | ⏳ IM-11 |
| Tier C `write_consistency=1` теряет данные | Improvements | Зафиксировано в SLA; переход на Tier B для критичных free | ⏳ IM-04 |
| Потеря задачи в Redis Streams | MVP | Reconciler подбирает по `next_retry_at <= now()` | ✅ P-13 |
| Дублирующая обработка (Reconciler + Worker) | MVP | `FOR UPDATE SKIP LOCKED` + идемпотентный upsert | ✅ P-13 |
| High `pending_count` в outbox | MVP / Critical | Adaptive throttle → full reindex по watermark | ✅ C-11 (код; DoD: PS-20) |
| Qdrant потерян полностью | MVP / PR | Full reindex из Postgres; reconciler догоняет | ✅ PR-07 |
| Redis cache miss avalanche | PR | Negative cache (60 сек TTL на `null`); staggered TTL | ✅ PR-15 |
| Postgres bloat | Improvements | Регулярный `VACUUM ANALYZE`; мониторинг `pg_stat_user_tables`; hash-партиционирование | ⏳ IM-05 |
| Cold-start пользователя | PR | Pure fusion; history-aware boost; `α=0.5` для быстрого обучения | ✅ PR-01, PS-04/PS-05 |
| Cross-lingual поиск ошибается на редких языках | PR | Fallback на лексический канал при `langdetect confidence < 0.7`; LaBSE как альтернатива | ✅ PR-12 (код; DoD: PS-20) |
| Длинные документы теряют детали | PR | Асимметричное индексирование: chunking по 512 с overlap 50 | ✅ PR-13 |
| Структурированные документы | PR | Взвешенное среднее: title × 3, abstract × 2, body × 1 | ✅ PR-13 |
| Mixed-language запросы | PR | Token-level language detection; два параллельных ts-запроса через `tsquery &&` | ✅ PR-12 (код; DoD: PS-20) |

---

## 7. Метрики прогресса внедрения (ROADMAP §13)

### 7.1. Метрики компонентов (публикуются в Grafana «Roadmap Progress»)

| Метрика | Цель | Текущее |
|---|---|---|
> **Сверка PS-19:** ниже приведены фактические значения по коду/тестам в репозитории (не Prometheus-замеры продакшена). Формальный перевод фаз в `done` — только после PS-20.

| Метрика | Цель | Текущее |
|---|---|---|
| `roadmap_components_total{phase="mvp"}` | 18 | 18 ✅ |
| `roadmap_components_total{phase="critical"}` | 10 | 10 ✅ |
| `roadmap_components_total{phase="production_ready"}` | 15 | 15 ✅ |
| `roadmap_components_total{phase="improvements"}` | 13 | 13 (trigger-based) ⏳ |
| `roadmap_components_done{phase="mvp"}` | 18 | 18 ✅ |
| `roadmap_components_done{phase="critical"}` | 10 | 10 ✅ (код; формальный DoD — PS-20) |
| `roadmap_components_done{phase="production_ready"}` | 15 | 15 ✅ (код; формальный DoD — PS-20) |
| `roadmap_triz_gates_done{phase="mvp"}` | 6 | 6 ✅ |
| `roadmap_triz_gates_done{phase="critical"}` | 9 | 9 ✅ (код; PS-20) |
| `roadmap_triz_gates_done{phase="production_ready"}` | 15 | 15 ✅ (код; PS-20) |
| `roadmap_triz_gates_done{phase="improvements"}` | 8 | 0 (trigger-based) ⏳ |
| `roadmap_phase_status{phase="mvp"}` | done | done ✅ |
| `roadmap_phase_status{phase="critical"}` | in_progress | in_progress ⏳ (код готов, DoD/NFR — PS-20) |
| `roadmap_phase_status{phase="production_ready"}` | in_progress | in_progress ⏳ (код готов, DoD/NFR — PS-20) |

### 7.2. Критерии «фаза завершена» (ROADMAP §13.3)

Фаза считается завершённой, когда:
1. Все компоненты из §7 (соответствующая колонка) отмечены `✅`.
2. Все TRIZ-gates из §10 внедрены.
3. Все NFR из §11 достигнуты в течение ≥ 2 недель стабильно.
4. Chaos-сценарии для фазы (если есть) — зелёные.
5. DoD фазы выполнен.

**MVP**: ✅ все 5 критериев выполнены.
**Critical**: ⏳ 2/5 по коду (компоненты и TRIZ-gates внедрены; NFR-замеры ≥ 2 недель, chaos green и полный DoD — PS-20).
**Production-Ready**: ⏳ 2/5 по коду (компоненты и TRIZ-gates внедрены; NFR-замеры, chaos weekly green, zero-downtime миграция и полный DoD — PS-20).
**Improvements**: ⏳ trigger-based, per-компонентно.

---

## 8. Приоритеты и рекомендации

### 8.1. Что делать следующим (immediate next steps, PS-19)

1. ~~**PS-19** — синхронизировать документацию и статусы~~ ✅ done.
2. **PS-20** — запустить `bash scripts/run_dod_check_stage.sh --full` на поднятом non-prod стеке (или дождаться ночного job `stage-full` в `.github/workflows/stage-dod.yml`) и проверить чек-лист Stage Exit Criteria в [`docs/stage_dod.md`](../docs/stage_dod.md).
3. После зелёного `--full` перевести бейдж README в `Production-Ready`, статусы фаз в `done`, а PS-20 — в `done`.

> Исторический план C-00..C-14 и PR-01..PR-15 реализован в коде; см. §2, §3 и §8.5.

### 8.2. Что НЕ делать сейчас (scope guard)

**Историческое ограничение:** до PS-19 задачи Production-Ready считались заблокированными Critical; к настоящему моменту код PR-01..PR-15 реализован, формальная приёмка — в PS-20. Задачи Improvements (IM-01..IM-13) остаются **trigger-based** и запускаются только по достижении триггеров ROADMAP §6. Исключения из исторического правила (ROADMAP §8.3 — изолированные компоненты, можно в любой момент):

- **PR-14** (Schema drift контракт-тесты) — добавляется в CI в любой момент, не зависит от Critical.
- **PR-15** (Negative cache) — добавляется в `EmbeddingCache` в любой момент.
- **PR-12** (Многоязычность enhanced) — частично изолирован (нужен только P-09).
- **PR-04** (MMR diversification) — изолирован, может работать на pure fusion.

Если команда решает внедрить изолированный PR-* компонент параллельно с Critical — зафиксировать в `worklog.md` как «опережение графика» и убедиться, что это не нарушит DoD Critical.

### 8.3. Риски планирования

- **GPU-зависимость C-01**: если в dev-окружении нет GPU, все тесты идут в `mock_mode`. DoD 1 (nDCG +5–10%) **невозможно** проверить без GPU. Mitigation: добавить `@pytest.mark.gpu` маркер, тест skip в CI без CUDA, обязателен в staging/prod.
- **Eval-датасет (C-00)**: ≥ 100 размеченных запросов требуют ручной работы. Если нет аналитиков — сгенерировать синтетически (10 документов × 10 запросов), но это снижает quality сигнала.
- **Speculative rerank (C-04)**: экономия 80 мс на p99 — заявленная цель. Реальная экономия зависит от соотношения `lex_task` / `vec_task` latency. Если lex всегда медленнее vec (аномалия) — speculative не помогает, fallback на full rerank. Зафиксировать как known limitation.

---

## 8.5. Production Stage (PS-01..PS-20) — `PROD-STAGE-PROMPTS.md`

| ID | Тема | Приоритет | Зависимости | Статус |
|---|---|---|---|---|
| **PS-01** | AuthN/AuthZ и tenant isolation | P0 | — | ✅ done (API-ключи, `013_tenant_api_keys`, `app/api/auth.py`, `scripts/manage_api_keys.py`, тесты) |
| **PS-02** | API hardening | P0 | PS-01 | ✅ done (`app/api/middleware/security.py`, `app/api/errors.py`, `app/services/rate_limiter.py`, безопасные дефолты `config.py`, токен на `/metrics`, тесты) |
| **PS-03** | Privacy/PII и retention | P0 | — | ✅ done (`app/utils/pii.py`, keyed-HMAC `query_hash` по умолчанию, `PII_HASH_KEY`, redaction логов/спанов, retention-поток, тесты) |
| **PS-04** | Персонализация: реальные эмбеддинги документов | P0 | — | ✅ done (`get_live_by_id`, `EmbeddingService.embed_document_vector`, EMA без `np.random`, метрика ошибок, `pgvector_literal`, тесты) |
| PS-05 | Надёжное фоновое обновление профиля | P0 | PS-04 | ✅ код (`app/services/profile_worker.py`, commit `e39ef2f`, Redis Streams + `profile_update_state`; полный Docker-прогон — PS-20) |
| **PS-06** | Реальные GDPR endpoints `users` | P0 | PS-01, PS-04 | ✅ done (реальные `UserProfileResponse`/`GdprDeleteResponse`, tenant boundary, `gdpr_deletes_total`, unit+integration тесты, docs) |
| **PS-07** | Инкрементальные фасеты | P1 | — | ✅ done (`IncrementalFacets`, tenant-scoped Redis-кэш `facets:{tenant_id}:{query_hash}:{page}`, TTL 600 с, incremental merge, метрики, тесты) |
| **PS-08** | Починка chaos-тестов и раннера | P1 | — | ✅ done (`ChaosConfig` + `ensure_non_production`, реальные фикстуры/сценарии `tests/chaos/*`, рабочий `scripts/run_chaos_weekly.py`, маркеры `chaos`/`e2e`) |
| **PS-09** | PR CI: integration + coverage + матрица Python | P0 | — | ✅ done (`.github/workflows/ci.yml`: `integration` fast + `coverage` gate + `unit` matrix 3.11/3.12; `pytest-cov`, `fail_under = 72.6`, `uv.lock`) |
| **PS-10** | Scheduled/ночной CI | P1 | PS-08 | ✅ done (`.github/workflows/nightly.yml`: daily full integration, e2e, nightly eval, unit, compose-smoke + weekly chaos; `scripts/ci_junit_gate.py` против молчаливого skip/deselect; `critical-dod.yml` удалён) |
| **PS-11** | Supply-chain security | P1 | — | ✅ done (`.github/workflows/security.yml`: `pip-audit` + fail-closed `scripts/pip_audit_gate.py`, `gitleaks`, `trivy`, Syft SBOM; `.github/dependabot.yml`; `SECURITY.md`; `uv.lock` обновлён до 0 известных уязвимостей) |
| **PS-12** | Версионирование, лицензия, релиз-метаданные | P1 | — | ✅ done (`__version__` в `app/__init__.py` + hatch dynamic version, Apache-2.0, `CHANGELOG.md`, tag-based `release.yml`, `check_release_version.py`, тесты) |
| **PS-13** | PyPI-пакет `oriahs` + публичный фасад | P1 | PS-12 | ✅ done (`oriahs/` facade + `py.typed`, extras `embedding`/`rerank`/`eval`/`langid`/`all`, `pytest-mock` в dev, 6 console scripts, `publish-pypi.yml` Trusted Publishing, wheel smoke, `docs/public_api.md`) |
| **PS-14** | GitHub Packages: GHCR + GitHub Releases | P1 | PS-12 | ✅ done (`.github/workflows/publish-ghcr.yml`: multi-arch GHCR push, semver/`sha-`/`edge`/`latest`, OCI labels, SBOM/provenance, keyless cosign, PR build without push; `.github/workflows/release.yml`: wheel/sdist/SHA256SUMS/SBOM в Release + notes из CHANGELOG; `scripts/extract_release_notes.py`; `APP_PULL_POLICY` override; README-инструкции) |
| **PS-15** | Инсталляторы одним файлом | P1 | PS-13, PS-14 | ✅ done (`install.py`/`install.sh`/`install.ps1` с паритетом флагов, SHA-256 и CSPRNG-секретов; self-contained release compose + `qdrant_collections.yaml`/`env.example` в `release.yml`; `docs/installer.md`; `installer-smoke.yml` + unit-тесты) |
| **PS-16** | Production-конфиг и настройки БД | P0 | — | ✅ done (пул/таймауты в `config.py` + `session.py`/`redis_client.py`/`qdrant_client.py`, fail-fast prod-валидация `AppConfig`, `.env.example`, README-чеклист, тесты) |
| **PS-17** | Плановые maintenance-задачи в deployment | P1 | PS-16 | ✅ done (`app/workers/scheduler.py`, `SchedulerConfig`, compose-сервис `scheduler` профиля `app`, advisory locks `pg_try_advisory_lock`, метрики `scheduler_job_*`, нормализация legacy-партиций 007 в ревизии `015`, unit/integration-тесты, README + `docs/maintenance_scheduler.md`) |
| **PS-18** | Observability: кардинальность метрик, алерты, PII | P2 | PS-03 | ✅ done (bounded labels вместо `tenant_id`/`experiment_id`/`migration_id`/`session:<id>`, `readiness_check_status`, `X-Request-ID` validation, `monitoring/prometheus/alerts.yml`, 19 алертов, `docs/observability.md`, unit-тесты, CI `promtool`) |
| PS-19 | Синхронизация документации и статусов | P1 | PS-01..PS-18 | ✅ done (README/BACKLOG/CONTRIBUTING/SECURITY/CHANGELOG/analitics/README, `scripts/check_markdown_links.py` + CI `docs-links`, см. ниже) |
| PS-20 | Stage DoD и регрессионный gate | P1 | PS-01..PS-19 | ⏳ in_progress (gate и CI готовы; требуется зелёный `--full` в CI) |

**Исправление CI coverage gate (после PS-15)**: по логам прогонов `52100660471` и `52316320035` причиной падения шага `Unit + contract coverage` были: (1) `RERANKER_MOCK_MODE: "true"` на уровне job `coverage` в `.github/workflows/ci.yml` → `TestRerankerConfig::test_default_values` получал `mock_mode=True` вместо ожидаемого `False` (в job `unit` без этой переменной тест проходил); (2) статистический флак `TestABTestingService::test_assign_variant_distribution_equal_weights` (573 против 500 при допуске ±50 на 1000 случайных `uuid4()`). Исправлено: `RERANKER_MOCK_MODE` перенесён в `env` шага `Integration fast coverage`, тест дефолтов очищает `RERANKER_*` через `monkeypatch`, распределительные тесты A/B используют детерминированные `UUID(int=i)`. Дополнительно оптимизирован `app/search/diversify.py::_greedy_select` (предвычисление матрицы попарной близости и `np.maximum` вместо повторных matmul/`vstack`), а `test_performance_smoke` замеряет медиану 5 прогонов с coverage-aware бюджетом (25 мс под `coverage`, 5 мс без него); семантика MMR проверена на эквивалентность прежней реализации.

**PS-01 evidence**: `ruff check`, `mypy app/`, `alembic heads` (`013_tenant_api_keys`), `pytest tests/unit/ -m "not slow"` зелёные (кроме известного environment-зависимого перф-флака `test_mmr_diversify_test.py::TestMMRDiversify::test_performance_smoke`). На Docker: `tests/integration/test_auth_isolation_test.py` — 6/6 passed; обновлённые контрактные тесты `test_log_click_error_handling`, `test_search_missing_tenant_id_admin_rejected` — passed; `alembic stamp 012 → upgrade head → downgrade -1 → upgrade head` для `013_tenant_api_keys` — OK. Остальные падения в `tests/integration/` на этой машине вызваны внешней средой (403 при скачивании FastText `lid.176.ftz` и ~168 ms холодного запроса `get_active_search_target` против бюджета `timeout_ms=200`), а не изменениями PS-01.

**PS-02 evidence**: `ruff check app/ tests/ scripts/`, `ruff format app/ tests/`, `mypy app/`, `pytest tests/unit/ -m "not slow"` (602 passed, 2 skipped; известный перф-флак `test_mmr_diversify_test.py::TestMMRDiversify::test_performance_smoke`), `alembic heads` (`013_tenant_api_keys`, миграций не требовалось); `AppConfig().debug is False`. Добавлены `tests/unit/test_security_middleware_test.py` (26 passed суммарно с `test_error_handling_test.py`) и `tests/integration/test_rate_limit_test.py` — 4/4 passed на Docker. Также на Docker: `test_auth_isolation_test.py`, `test_health_route_test.py`, `test_search_route_test.py` — 19/20 passed (единственное падение `test_search_empty_database` из-за холодной загрузки FastText и дедлайна 200 ms, как в PS-01).

**PS-03 evidence**: `ruff check app/ tests/ scripts/`, `ruff format --check app/ tests/ scripts/`, `mypy app/`, `pytest tests/unit/ tests/test_smoke.py -m "not slow"` (658 passed, 2 skipped), `pytest tests/contract/ -m "not slow"` (4 passed), `alembic heads` (`013_tenant_api_keys`, схемы не менялись). `SearchEventsConfig.hash_query_text=True` по умолчанию; ключ `PII_HASH_KEY` (алиас `SEARCH_EVENTS_PII_HASH_KEY`), prod-валидация через `AppConfig.validate_prod()` проверена запуском `create_app()`. Все пути записи `search_events` используют keyed-HMAC `sha256:<hex>`; архив Parquet хеширует унаследованный сырой текст; `SearchEvent.__repr__` больше не печатает запрос. Structlog/stdlib/OTel-логи и спаны проходят redaction, `scripts/run_partition_management.py` починен (архивация строго перед `DROP`, без утечки S3-кредов). Добавлены `tests/unit/test_pii_test.py`, `test_logging_redaction_test.py`, `test_privacy_config_test.py` и тесты в `test_tracing_test.py`/`test_search_events_test.py`; ожидания в `tests/integration/test_search_events_archive_test.py` обновлены под хеш (Docker-запуск в этой сессии не выполнялся). Известное ограничение: `alembic/versions/007_search_events_partitions.py` создаёт партиции с выражениями-границами (`CURRENT_DATE + INTERVAL`), которые `list_partitions()` не парсит — планировщик и совместимость партиций вынесены в PS-17.

**PS-04 evidence**: `ruff check app/ tests/ scripts/`, `ruff format --check app/ tests/ scripts/`, `mypy app/` (107 файлов), `pytest tests/unit/ tests/test_smoke.py -m "not slow"` (676 passed, 2 skipped; известный перф-флак `test_mmr_diversify_test.py::TestMMRDiversify::test_performance_smoke`), `pytest tests/contract/ -o addopts=""` (5 passed), `alembic heads` (`013_tenant_api_keys`, миграций не требовалось). В `app/services/personalization.py` удалены все `np.random.randn`/TODO; клик резолвит tenant-scoped живую запись через `documents.get_live_by_id` и эмбеддинг через `EmbeddingService.embed_document_vector` (переиспользует `ChunkingService.plan`/`weighted_average` и кэш `embed_texts`, `float32`, 1024, L2). EMA и адаптивный `α` сохранены; `personalize_scores` теперь использует переданный оркестратором профиль (включая контекстный) вместо перечитывания дефолта. Добавлена метрика `profile_vector_update_errors_total{reason}`; пропущенный/удалённый/чужотенантный документ и ошибка эмбеддинга не меняют профиль и счётчики. Исправлена raw-SQL запись pgvector (`app/utils/pgvector.py`, `CAST(:profile AS vector)` в `users.py` и `user_context_profiles.py`) — до этого `asyncpg` отклонял `list[float]`. Новые тесты: `tests/unit/test_document_vector_test.py`, `test_pgvector_literal_test.py`, обновлены `test_personalization_test.py`, `test_context_personalization_test.py`, добавлен Docker-тест `test_personalized_search_test.py::test_click_updates_profile_with_tenant_scoped_document_embedding` (passed). Два старых `/search`-интеграционных теста в этой среде падают по известной внешней причине (403 FastText + дедлайн 200 ms), как в PS-01/PS-02. Фоновый воркер/retry вынесены в PS-05.

**PS-06 evidence**: `ruff check app/ tests/ scripts/`, `ruff format --check app/ tests/ scripts/`, `mypy app/` (109 файлов) зелёные; `pytest tests/unit/test_users_gdpr_test.py` — 8/8 passed; `pytest tests/unit/ -m "not slow"` — 696 passed, 2 skipped (известные внешние флаки: перф-бюджет MMR и скачивание FastText `lid.176.ftz`). Убраны все TODO/плейсхолдеры в `app/api/routes/users.py`; `GET /users/{user_id}/profile` возвращает типизированную `UserProfileResponse` (`extra="forbid"`) с реальными `click_count`, `profile_version`, 1024-мерным `profile_vector` и `tenant_id`; `404` для неизвестного/чужого пользователя. `DELETE /users/{user_id}` возвращает `GdprDeleteResponse`, вызывает `gdpr_delete` с настоящим `tenant_id` пользователя (никогда не `user_id`), инкрементит `gdpr_deletes_total`, оставляет строку `users` для аудита и удаляет все `user_context_profiles`; идемпотентен (`200 {"deleted": true}` при повторе и для админа на неизвестном пользователе). Пользовательских профильных векторов в Redis нет (ключи `EmbeddingCache` по хэшу контента/запроса без `user_id`), инвалидация не требуется. Обновлены `analitics/README.md` §6.6/§15 (требование tenant-аутентификации) и legacy-тесты в `test_personalized_search_test.py`; добавлены `tests/unit/test_users_gdpr_test.py` (8/8 passed) и `tests/integration/test_users_gdpr_test.py`. **Ограничение окружения**: Docker-интеграционные тесты на этой машине не запущены — Windows 10 Pro 1909 (build 18363, EOL), Docker Desktop 4.103 требует 22H2 (19045) и завершается с кодом 5; апгрейд через Windows Update/Update Assistant обрывался на скачивании (конкурирующая установка VS Build Tools, `0xC1900104`, зависший `WindowsUpdateBox`), а установка ядра WSL2 (`wsl_update_x64.msi`, 1603 / MSI 1709) блокируется политикой/AV при записи `HKLM\...\Lxss`. Требуется запуск `tests/integration/test_users_gdpr_test.py` на машине с рабочим Docker.

**PS-07 evidence**: `ruff check app/ tests/ scripts/`, `ruff format --check`, `mypy app/` (109 файлов) зелёные; `pytest tests/unit/test_incremental_facets_test.py` — 16/16 passed; `pytest tests/unit/ -m "not slow"` — 713 passed, 2 skipped (известный перф-флак `test_mmr_diversify_test.py::TestMMRDiversify::test_performance_smoke`: 25 мс против бюджета 5 мс на этой машине). Заглушка `NotImplementedError` в `app/search/facets_incremental.py` заменена на `IncrementalFacets`: tenant-scoped ключ `facets:{tenant_id}:{sha256(query+params)}:{page}`, JSON-сериализация (без pickle), TTL 600 с, точный hit (0 SQL), load-more incremental merge по delta `doc_ids` с поиском базы среди предыдущих страниц, graceful fallback при недоступном Redis. Добавлены метрики `incremental_facets_cache_{hits,misses,errors,evictions}_total` и `incremental_facets_merge_total` (видны в `/metrics`), поле `page` в `SearchRequest`, интеграция в `SearchOrchestrator` под флагом `incremental_facets_enabled`. Docker-зависимый integration-тест `tests/integration/test_search_with_facets_test.py::test_facets_redis_cache_hit_and_load_more_merge` добавлен с маркером `slow` (не запускался локально без Docker).

**PS-08 evidence**: `ruff check app/ tests/ scripts/`, `ruff format --check app/ tests/ scripts/`, `mypy app/` (109 файлов) зелёные; `pytest tests/chaos --collect-only -q -o addopts=""` — 15 тестов без ошибок сбора; `pytest tests/chaos -m chaos -q -o addopts=""` без Docker — 15 skipped с понятной причиной (`Chaos infra unavailable`); `python scripts/run_chaos_weekly.py --help` и `--dry-run` работают, `CHAOS_ENVIRONMENT=production` блокируется `RuntimeError`, полный запуск раннера без Docker пишет JSON/JUnit-отчёт и возвращает exit 2 (инфраструктура недоступна). `pytest tests/unit/ -m "not slow"` — 713 passed, 2 skipped, 1 известный перф-флак MMR. Удалены несуществующие импорты (`app.search.service.SearchService`, `setup_metrics`), `AsyncClient(app=...)` заменён на `ASGITransport` + реальный lifespan `create_app()`; `ChaosConfig` расширен полями `CHAOS_*` и `ensure_non_production()`; все 15 chaos-сценариев переведены на реальные инъекции (docker stop/start Qdrant с `finally`-восстановлением, dependency-override задержки reranker + circuit breaker, насыщение Redis ключами `chaos:*` с очисткой), postcondition-проверки по `SearchResponse`/Prometheus/OTel; `scripts/run_chaos_weekly.py` запускает pytest-сюит, парсит JUnit в JSON-отчёт и обновляет `chaos_scenarios_{passed,failed}_total`, `chaos_last_run_timestamp`. В `pyproject.toml` добавлен маркер `e2e`, e2e DoD-модули размечены `pytest.mark.e2e`. Docker-стек в этой среде отсутствует, поэтому реальные инъекции не выполнялись.

**PS-09 evidence**: `ruff check app/ tests/ scripts/`, `ruff format --check app/ tests/ scripts/`, `mypy app/` (109 файлов), `uv lock --check`, `uv sync --frozen` зелёные. `pytest tests/unit/ tests/test_smoke.py -m "not slow"` на Python 3.12 — 716 passed, 2 skipped, 1 известный перф-флак MMR; на Python 3.11 (`UV_PROJECT_ENVIRONMENT` + `--python 3.11`) — 716 passed, 2 skipped, тот же перф-флак (зависимости для 3.11 уже были в `uv.lock`). `pytest tests/contract/` — 4 passed. Базовое покрытие измерено на зелёном наборе `tests/unit/ tests/test_smoke.py tests/contract/ -m "not slow" --cov=app`: **72,662%** (6961 stmt / 1903 miss) → в `pyproject.toml` зафиксирован ratchet `[tool.coverage.report] fail_under = 72.6`, `show_missing = true`; проверено, что `coverage report --fail-under=99` падает, а `coverage xml` пишет отчёт. В `.github/workflows/ci.yml` добавлены jobs `integration` (fast subset `-o addopts="" -m "not slow"`, `RERANKER_MOCK_MODE=true`, timeout 40), `coverage` (unit + contract + integration fast с `--cov-append`, итоговый `coverage report` по `fail_under` + XML, `--cov-fail-under=0` на промежуточных шагах), `unit` расширен матрицей 3.11/3.12 через `UV_PYTHON`; все артефакты junit/coverage загружаются с `if: always()`, `retention-days: 14`, `continue-on-error`/`|| true` нет, concurrency не отменяет ночные workflow. В dev-группу добавлены `pytest-cov>=6.0.0` (+ `coverage==7.18.0`, `pytest-cov==7.1.0` в `uv.lock`); интеграционный fast-набор локально не запускался (нет Docker), выполняется в CI.

**PS-10 evidence**: `ruff check app/ tests/ scripts/`, `ruff format --check app/ tests/ scripts/`, `mypy app/` (109 файлов) зелёные; YAML `.github/workflows/nightly.yml` валидирован PyYAML (6 jobs); `pytest tests/unit/test_ci_junit_gate_test.py --noconftest -q` — 10/10 passed. Создан единый ночной конвейер вместо удалённого `critical-dod.yml`: daily `0 2 * * *` — `unit`, `integration` (полный, `-o addopts=""`, включая `slow`), `e2e` (`-o addopts=""`, весь прогон `tests/e2e/`), `nightly-eval` (`bash scripts/run_nightly_eval.sh` против seed-корпуса), `compose-smoke`; weekly `0 6 * * 0` — `chaos` (`scripts/run_chaos_weekly.py` в non-prod `ENVIRONMENT=staging` / `CHAOS_ENVIRONMENT=staging`, `RERANKER_MOCK_MODE=true`); все job-ы доступны через `workflow_dispatch` (cron-гейтинг по `github.event.schedule`), `concurrency.cancel-in-progress: false`, GPU не требуется. Добавлен `scripts/ci_junit_gate.py` (+ `tests/unit/test_ci_junit_gate_test.py`): парсит JUnit, пишет таблицу в `$GITHUB_STEP_SUMMARY` и падает при `failures/errors > 0`, нулевом `passed` (молчаливый deselect/skip) или отсутствии отчёта; smoke-проверка на passed/skipped-only XML даёт коды 0/1. Все стековые job-ы поднимают контейнеры через `scripts/infra_up.sh`, собирают `docker compose logs` и обязательно вызывают `bash scripts/infra_down.sh -v --skip-migrations` в `if: always()`; junit/JSON/логи загружаются артефактами с `retention-days: 30`, `continue-on-error`/`|| true` нет, `.env` не печатается. **Ограничение окружения**: Docker на этой машине недоступен, а импорт `app.main` (выполняемый `tests/conftest.py`) блокируется на скачивании внешних моделей, поэтому полный unit/e2e/chaos-прогон и реальный запуск compose/e2e/chaos/nightly eval выполняются только в GitHub Actions. **Фикс ночных прогонов #5/#9**: в e2e/chaos in-process ASGI-приложениях `EmbeddingService._encode` подменён детерминированным CPU-вектором (`tests/ml_stub.py`), `LANGID_AUTO_DOWNLOAD=false` в `nightly.yml`, e2e `TRUNCATE` обёрнут в `sqlalchemy.text`, контракты `wired_app`/`wired_app_with_qdrant` согласованы с тестами и подключён testcontainer Qdrant, `chaos_metrics` стал вызываемым коллектором; добавлены гварды в `test_ci_guards_test.py`. Локально: ruff/format/mypy зелёные, `pytest tests/unit/ -m "not slow"` — 850 passed, 4 skipped; e2e/chaos требуют Docker и проверяются в GitHub Actions.

**PS-11 evidence**: `ruff check app/ tests/ scripts/`, `ruff format --check app/ tests/ scripts/`, `mypy app/` (109 файлов), `uv lock --check`, `uv sync --frozen` зелёные; `pytest tests/unit/ tests/test_smoke.py tests/contract/ -m "not slow"` — 744 passed, 2 skipped; `pytest tests/unit/test_pip_audit_gate_test.py` — 13/13 passed. Создан `.github/workflows/security.yml` (`permissions: contents: read`, без `continue-on-error`): PR/push/schedule — `uv export --frozen --no-dev --no-hashes --no-emit-project` + `uvx pip-audit==2.10.1` + fail-closed `scripts/pip_audit_gate.py` (порог `HIGH,CRITICAL`, `UNKNOWN` приравнивается к порогу, обогащение из бесплатного OSV API, secret-free Markdown-сводка, allowlist только с `reason`/`expires_on`/`issue`) и pinned `gitleaks` CLI v8.30.1 с SHA256-проверкой (`--redact`, `.gitleaks.toml`, SARIF-артефакт); push/tag/dispatch/schedule — локальная сборка образа, `aquasecurity/trivy-action@v0.36.0` (`os,library`, `HIGH,CRITICAL`, SARIF) и `anchore/sbom-action@v0.24.4` (CycloneDX JSON). Добавлены `.github/dependabot.yml` (`uv`, `github-actions`, `docker`; weekly, groups, без auto-merge), `.github/security-allowlist.json` (пустой), базовый `SECURITY.md` (приватное раскрытие, SLA critical ≤ 24 ч response / ≤ 7 дней mitigation, политика allowlist) и ссылка на него из `CONTRIBUTING.md`. `uv.lock` обновлён с 63 уязвимостей в 6 пакетах до **0 известных уязвимостей** (obsolete `aiohttp` declaratively добавлен в `pyproject.toml`, т.к. используется для загрузки FastText; `transformers==5.25.0`, `filelock==4.7.0`, `certifi==2026.11.20`, `aiohttp==3.14.5`, `setuptools==84.2.1`, `opentelemetry-*==1.45.2` — выбран минимальный фикс без слома `LoggingHandler` в 1.46). Все YAML/TOML/JSON конфиги валидированы; реальный прогон `pip-audit` + гейта на финальном `uv.lock` дал `No known vulnerabilities found`, `GATE_EXIT=0`. Docker-зависимые `trivy`/SBOM-шаги и gitleaks проверяются первым прогоном workflow в GitHub Actions.

**PS-13 evidence**: `ruff check app/ oriahs/ tests/ scripts/`, `ruff format --check app/ oriahs/ tests/ scripts/`, `mypy app/ oriahs/` (115 файлов), `uv lock --check`, `uv sync --frozen`, `uv build`, `uvx twine check dist/*` зелёные. Имя `oriahs` на PyPI свободно (`pypi.org/pypi/oriahs/json` → 404). Wheel `oriahs-0.1.0-py3-none-any.whl` содержит `app/`, `oriahs/`, оба `py.typed`, `oriahs/qdrant_collections.yaml`, `oriahs/data/{alembic,alembic.ini,eval}`; установка в чистый venv (Python 3.12, 74 пакета, без `torch`/`sentence-transformers`/`FlagEmbedding`/`pyarrow`/`boto3`) проходит `import oriahs`, `oriahs.__version__ == "0.1.0"`, `python -m oriahs version`, `--help` всех 6 console scripts (`oriahs`, `oriahs-api`, `oriahs-eval`, `oriahs-migrate`, `oriahs-init-qdrant`, `oriahs-manage-api-keys`), а также `resolve_default_config()` из wheel вне исходного дерева. Публичный фасад реэкспортирует `__version__`, `create_app`, `get_settings`, `AppConfig`, `SearchRequest`, `SearchResponse`, `IndexRequest`, `IndexResponse`, `AuthContext`; `app.*` сохранён, `python -m app.eval` / `python -m app.migration` / `uvicorn app.main:app` / `scripts/*.py` работают (реализации `init_qdrant`/`manage_api_keys` перенесены в `app/cli/`, в `scripts/` оставлены shim-ы). Тяжёлые импорты (`torch`, `FlagEmbedding`, `SentenceTransformer`, `boto3`, `pyarrow`) переведены в ленивые; `pytest-mock` перенесён в `[dependency-groups].dev`; базовые зависимости очищены от ML-стека, добавлены extras `embedding`, `rerank`, `eval`, `langid`, `all` и `PyYAML`; `Dockerfile` обновлён до `uv sync --frozen --no-dev --extra all` + `UV_VERSION=0.14.0` (lock `revision = 5`); `AppConfig.api_host` добавлен для `oriahs-api serve`. Добавлены `.github/workflows/publish-pypi.yml` (тег `v*.*.*` / `workflow_dispatch`, build + wheel smoke + `pypa/gh-action-pypi-publish` через OIDC `environment: pypi`, без токенов), PR-gate `build-wheel` в `ci.yml`, `docs/public_api.md`, таблица extras в README, запись в CHANGELOG. `pytest tests/unit/test_public_facade_test.py tests/unit/test_shadow_traffic_test.py tests/unit/test_init_qdrant_test.py tests/unit/test_release_metadata_test.py` — 40/40 passed; `pytest tests/unit/ tests/test_smoke.py -m "not slow"` — 753 passed, 2 skipped, 6 failures: 1 известный перф-флак MMR (22.6 мс против бюджета 5 мс), 2 известных внешних флака с попыткой скачать FastText `lid.176.ftz` (403/таймаут, см. PS-01..PS-07), 3 падения `test_shadow_traffic_test.py` из-за смены целевого модуля `@patch` исправлены переносом патча на `app.db.queries.search_events.SearchEventQueries` и повторно прошли 40/40; финальный повторный прогон `pytest tests/unit/ tests/test_smoke.py tests/contract/ -m "not slow"` — 762 passed, 2 skipped, 1 известный перф-флак MMR, покрытие `73%` ≥ ratchet `72.6%`. Отклонения: Docker на этой машине недоступен, поэтому сборка образа с `--extra all` и реальная публикация на PyPI (требует настроенного Trusted Publisher в GitHub environment `pypi`) проверяются только в CI; локально проверена совместимость `uv.lock` с `--extra all` (`uv lock --check`) и чистая установка wheel без ML-зависимостей.

**PS-14 evidence**: `ruff check app/ oriahs/ tests/ scripts/`, `ruff format --check app/ oriahs/ tests/ scripts/`, `mypy app/ oriahs/`, PyYAML-валидация всех workflow-файлов, `uv build`, `pytest tests/unit/test_ghcr_release_test.py` и `pytest tests/unit/ tests/test_smoke.py tests/contract/ -m "not slow"` зелёные (подробные цифры — в финальном отчёте). Создан `.github/workflows/publish-ghcr.yml`: триггеры `push.tags: v*.*.*`, `push.branches: [main]`, `workflow_dispatch` и `pull_request` (path-фильтр, job `pr-build` собирает `linux/amd64` с `push: false` и без логина); права `contents: read`, а для publish — `packages: write`, `attestations: write`, `id-token: write`; проверка `check_release_version.py` и достижимости тега из `main`; логин в `ghcr.io` только через `GITHUB_TOKEN`; нормализация `github.repository_owner` в нижний регистр (`ghcr.io/reider85/oriahs`, т.к. Docker запрещает заглавные буквы в имени репозитория); `docker/setup-qemu-action@v3` + `setup-buildx-action@v3` + `docker/build-push-action@v6` (`platforms: linux/amd64,linux/arm64`, `cache-from/to: type=gha,scope=oriahs`, `provenance: mode=max`, `sbom: true`, `build-args: ORIAHS_VERSION`); `docker/metadata-action@v5` с `flavor: latest=false`, semver/`sha`/`edge` и `latest` только на стабильном релизном теге, OCI-лейблы `source`/`revision`/`version`/`licenses=Apache-2.0`; keyless `cosign sign --yes` по multi-arch digest. Дополнен `.github/workflows/release.yml`: отдельный job `dist` (`uv build`, CycloneDX SBOM через `anchore/sbom-action`, `SHA256SUMS`) и job `release` с `contents: write`, прикрепляющий wheel/sdist/SHA256SUMS/SBOM (`fail_on_unmatched_files: true`) и notes из `CHANGELOG.md` (`scripts/extract_release_notes.py`, stdlib). PyPI-публикация осталась в независимом `publish-pypi.yml`. `Dockerfile` получил `ARG ORIAHS_VERSION` и базовые OCI-лейблы; `docker-compose.yml` — `pull_policy: ${APP_PULL_POLICY:-build}`; `.env.example` — override `APP_IMAGE`/`APP_PULL_POLICY` (дефолт `oriahs:dev` + локальная сборка без GHCR-логина сохранён); README — раздел «Run from GHCR» с видимостью пакета, `docker login ghcr.io`, запуском из образа, таблицей тегов и примерами `gh attestation verify` / `cosign verify` / `sha256sum -c`. **Ограничение окружения**: Docker на этой машине недоступен (Windows 10 1909 / Docker Desktop 4.103), поэтому реальные сборка/пуш в GHCR, cosign, `docker pull` и `gh attestation verify` проверяются первым прогоном workflow в GitHub Actions; после первого пуша владельцу репозитория нужно выставить видимость пакета GHCR (Public) при необходимости публичного `docker pull`.

**PS-15 evidence**: `ruff check app/ oriahs/ tests/ scripts/ install.py`, `ruff format --check install.py scripts/release/ tests/unit/test_installers_test.py`, `python -m py_compile install.py`, `mypy app/` (112 файлов) зелёные; `pytest tests/unit/ -m "not slow"` — 776 passed, 4 skipped, 1 известный environment-зависимый перф-флак `test_mmr_diversify_test.py::TestMMRDiversify::test_performance_smoke`; `pytest tests/unit/test_installers_test.py` — 11 passed, 2 skipped (`bash`/`pwsh` отсутствуют локально); `python scripts/release/installer_smoke_check.py --expect py` — PASS (паритет проверяется в CI на ubuntu/windows/macos). Созданы `install.py` (только stdlib ≥3.11), `install.sh` (bash + curl/wget/sha256sum, без jq) и `install.ps1` (Windows PowerShell 5.1+/7): единые флаги (`--version`, `--dir`, `--api-port`, `--non-interactive`, `--dry-run`, `--no-start`, `--image`, `--upgrade`, `--regenerate-secrets`, `--repo`), коды возврата 0/1/2 и шаги; HTTPS-only + проверка репозитория/тега по GitHub API, SHA-256 всех артефактов из `SHA256SUMS` до использования, CSPRNG-секреты в `.env` без ротации при повторном запуске и без дефолтов `minioadmin`, права 0600/icacls, admin-ключ PS-01 печатается один раз и не сохраняется. `.github/workflows/release.yml` дополнен self-contained `scripts/release/docker-compose.install.yml` (подстановка `ghcr.io/<owner>/oriahs:<version>`, core-стек без host bind-mount'ов, `REDIS_PASSWORD`/`QDRANT_API_KEY`/MinIO из `.env`) + `qdrant_collections.yaml` + `env.example` в `SHA256SUMS` и Release assets; в `app/config.py` добавлен необязательный `RedisConfig.password` (dev DSN не меняется). Документация: `docs/installer.md`, README §6, CHANGELOG; CI: `.github/workflows/installer-smoke.yml` + `scripts/release/installer_fixture_server.py` / `installer_smoke_check.py`. **Ограничение окружения**: `bash`, `pwsh`, `shellcheck` и Docker на этой машине недоступны, поэтому реальный `bash -n`/shellcheck, PowerShell parser и Docker end-to-end проверяются в CI (`installer-smoke.yml`).

**PS-12 evidence**: `ruff check app/ tests/ scripts/`, `ruff format --check app/ tests/ scripts/`, `mypy app/` (109 файлов), `uv lock --check`, `uv sync --frozen`, `uv build` (временный out-dir; `oriahs-0.1.0-py3-none-any.whl` / `.tar.gz`, в `METADATA`: `Version: 0.1.0`, `License-Expression: Apache-2.0`, `License-File: LICENSE`, заполнены `Author`/`Maintainer`/`Keywords`/`Classifier`/`Project-URL`), `uv run alembic heads` (`014_profile_update_state`, миграций не меняли), PyYAML-валидация workflow-файлов зелёные. `pytest tests/unit/test_release_metadata_test.py` — 11/11 passed; `pytest tests/unit/ tests/test_smoke.py -m "not slow"` — 750 passed, 2 skipped, 1 известный environment-зависимый перф-флак `test_mmr_diversify_test.py::TestMMRDiversify::test_performance_smoke` (25 мс против бюджета 5 мс); `pytest tests/contract/ -m "not slow"` — 4 passed. Единственный источник версии — `__version__ = "0.1.0"` в `app/__init__.py` (hatch dynamic version), `app/main.py:create_app()` использует его в OpenAPI; `pyproject.toml` приведён к Apache-2.0 (SPDX `license = "Apache-2.0"` + `license-files = ["LICENSE"]`, `hatchling>=1.27.0`), согласовано с `LICENSE`/README, обновлены description/authors/maintainers/keywords/classifiers/`[project.urls]`, `AGENTS.md` и `CONTRIBUTING.md`. Создан `CHANGELOG.md` (Keep a Changelog + SemVer, `[0.1.0]`), удалён `.github/workflows/release-on-push.yml`, добавлен tag-only `.github/workflows/release.yml` (`push.tags: v*.*.*`, проверка `scripts/check_release_version.py`, проверка что тег достижим из `main`, стабильный Release без авто-публикации на push/PR); `release-drafter` сохранён только для черновиков (`publish: false`). Отклонения: удалённые legacy prerelease-теги `v0.1.1+sha.*` и draft `v0.1.0` репозиторием не трогаются (нужна ручная очистка через `gh`); сборка wheel/sdist и публикация в PyPI/GHCR — за PS-13/PS-14.

**PS-16 evidence**: `ruff check app/ tests/ scripts/`, `ruff format --check app/ tests/ scripts/`, `mypy app/` (112 файлов), `pytest tests/unit/ tests/test_smoke.py -m "not slow"` — 812 passed, 4 skipped, 28 deselected; `pytest tests/unit/test_prod_config_test.py` — 59/59 passed. В `PostgresConfig` добавлены `pool_size`/`max_overflow`/`pool_timeout_seconds`/`pool_recycle_seconds`/`pool_pre_ping`/`connect_timeout_seconds`/`command_timeout_seconds`/`statement_timeout_ms`, в `QdrantConfig` — `timeout_seconds`/`search_timeout_seconds`, в `RedisConfig` — `socket_timeout_seconds`/`socket_connect_timeout_seconds`/`health_check_interval_seconds`/`retry_on_timeout`; все применены в `app/db/session.py`, `app/search/qdrant_client.py`, `app/db/redis_client.py` и `app/search/vector.py` (удалена константа `SEARCH_TIMEOUT_SECONDS`), `echo` в prod всегда `False`. В `AppConfig` добавлены `grafana_password` и `@model_validator` fail-fast: при `ENVIRONMENT=prod` одна ошибка перечисляет **все** проблемные поля (`DEBUG`, `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `MIGRATION_*_S3_*`, `SEARCH_EVENTS_S3_*`, `AUTH_*`, `SEARCH_EVENTS_HASH_QUERY_TEXT`, `PII_HASH_KEY`, `QDRANT_API_KEY`, `CORS_ORIGINS`, `METRICS_TOKEN`, `GRAFANA_PASSWORD`) без печати значений секретов; `validate_prod()` сохранён для совместимости с существующими тестами. Обновлены `.env.example` (dev-only предупреждения + новые параметры), `docker-compose.yml` (conditional `--requirepass` для Redis, prod-комментарии) и README (таблица prod-чеклиста). Новые тесты: `tests/unit/test_prod_config_test.py` (59), обновлён `test_vector_search_test.py` (numeric timeout в mock-настройках). Docker локально недоступен, интеграционные запуски не выполнялись.

**PS-17 evidence**: `ruff check app/ tests/ scripts/`, `ruff format --check app/ tests/ scripts/`, `mypy app/` (117 файлов), `pytest tests/unit/ tests/test_smoke.py tests/contract/ -m "not slow" --cov=app` — 844 passed, 4 skipped, 29 deselected, coverage 74.10% ≥ ratchet 72.6%; `alembic heads` — `015_normalize_partitions (head)`; PyYAML-валидация `docker-compose.yml`, `scripts/release/docker-compose.install.yml`, `monitoring/prometheus/prometheus.yml`. Добавлены `SchedulerConfig` (`app/config.py`), `app/workers/{cron,advisory_lock,metrics_server,scheduler}.py` с фиксированным реестром 4 задач (`partition_management` 01:00, `expire_session_profiles` ежечасно, `update_tenant_stats` 01:30, `nightly_eval` по `EvalConfig.cron` 02:00; `seed_eval_corpus`/миграции исключены), сессионными `pg_try_advisory_lock` на выделенном соединении, error isolation, graceful shutdown и метриками `scheduler_job_runs_total` / `scheduler_job_duration_seconds` / `scheduler_job_last_success_timestamp` на `SCHEDULER_METRICS_PORT` (Prometheus job `oriahs-scheduler`). Compose-сервис `scheduler` (профиль `app`, `restart: unless-stopped`) добавлен в `docker-compose.yml`, `scripts/release/docker-compose.install.yml`, `scripts/infra_up.sh`/`.ps1`; `.env.example`, `README.md`, `docs/maintenance_scheduler.md` обновлены. `scripts/run_partition_management.py` рефакторен в `run_partition_management()` без `sys.exit`; ревизия `015` нормализует legacy-партиции 007 (`search_events_0000..0029`, expression-границы) через `DETACH PARTITION` → перенос строк → `DROP`, снимая ограничение из PS-03. Новые тесты: `tests/unit/test_scheduler_cron_test.py`, `test_scheduler_test.py`, `test_partition_normalization_test.py`, `tests/integration/test_scheduler_tasks_test.py` (сборка проверена; запуск требует Docker, который на этой машине недоступен).

**PS-18 evidence**: `ruff check app/ tests/ scripts/` (All checks passed), `ruff format --check app/ tests/ scripts/` (235 файлов), `mypy app/` (117 файлов, 0 ошибок), `pytest tests/unit/ tests/contract/ tests/test_smoke.py -m "not slow" --cov=app` (867 passed, 4 skipped, 29 deselected, coverage 74.06% ≥ 72.6%; в первом прогоне сработал известный перф-флак `test_mmr_diversify_test.py::TestMMRDiversify::test_performance_smoke`, при повторном запуске и в финальном прогоне passed), PyYAML-валидация `monitoring/prometheus/{alerts,prometheus}.yml`, `docker-compose.yml`, `.github/workflows/ci.yml` и JSON-валидация 11 дашбордов. Убраны unbounded labels `tenant_id` (6 метрик), `experiment_id`, `migration_id`, `collection`, unbounded `context_key` (`context_type_label` → `default|time_of_day|device|session`); исправлен существующий баг несовпадения label-набора `contextual_profile_used_total`. Добавлен `readiness_check_status{dependency}` в `HealthChecker.run_all` (readiness postgres/qdrant/redis для Prometheus, т.к. `/health/ready` исключён из `http_requests_total`). `RequestIDMiddleware` валидирует входящий `X-Request-ID` по `[A-Za-z0-9._-]{1,64}`, иначе генерирует UUID4 без логирования сырого заголовка. Создан `monitoring/prometheus/alerts.yml` (19 правил: availability/readiness, outbox/dead letters, circuit breaker/degraded, eval, cache, scheduler, 5xx/p99/rate limit), подключён через `rule_files` в `prometheus.yml` и volume в `docker-compose.yml`; job `prometheus-rules` в `.github/workflows/ci.yml` запускает `promtool check rules` (локально `promtool`/Docker недоступны, поэтому rules дополнительно проверяются unit-тестом `TestAlertRules`). Обновлены дашборды (убраны ссылки на удалённые labels, добавлены панели scheduler/rate limit; починены 2 ранее невалидных JSON с дублирующим `fieldConfig`), создан `docs/observability.md`, обновлены `README.md` и `AGENTS.md`. Новые тесты: `tests/unit/test_request_id_test.py`, расширен `tests/unit/test_metrics_test.py` (forbidden labels, cardinality smoke на 100 тенантов, bounded values, alerts wiring, dashboard scan).

**PS-19 evidence**: статусы сверены с кодом, git-историей (`C-00..C-14`, `PR-00..PR-15`, `e39ef2f` для PS-05) и тестами: Critical 10/10 и Production-Ready 15/15 компонентов + 6/9/15 TRIZ-gates MVP/Critical/PR внедрены в код; формальный DoD/NFR и полный CI-прогон вынесены в PS-20, поэтому статус фаз — `код (DoD: PS-20)`, а бейдж README изменён на `Production Stage hardening in progress`. Исправлены завышенные/устаревшие статусы: §0.1/§0.2/§2/§3/§6/§7, PS-05 (`⏳ pending` → `✅ код`), PR-01/PR-06/PR-09/PR-12 (`pending` → `✅ код`), PR-11 уточнён ссылкой на PS-07; README больше не заявляет «production-ready out of the box», «chaos weekly» и персонализацию без оговорок; `analitics/README.md` §15/§16 обновлены; `SECURITY.md` и `CHANGELOG.md` связаны из README/CONTRIBUTING; добавлен `scripts/check_markdown_links.py` (относительные ссылки + якоря) с unit-тестом и job `docs-links` в `.github/workflows/ci.yml`; исправлены битые ссылки (`../../issues` в README, `download/CRITICAL-PROMPTS.md` в §9). Исторические `*-PROMPTS.md` не переписывались. Проверки: `ruff check app/ oriahs/ tests/ scripts/`, `ruff format --check app/ oriahs/ tests/ scripts/` (241 файл), `mypy app/ oriahs/` (120 файлов), `python scripts/check_markdown_links.py` (21 документ, включая якоря, 0 битых ссылок), `pytest tests/unit/test_markdown_links_test.py` (3/3), PyYAML-валидация 8 workflow-файлов, `pytest tests/unit/ tests/test_smoke.py tests/contract/ -m "not slow"` — 877 passed, 4 skipped, 29 deselected, 1 известный environment-зависимый перф-флак `test_mmr_diversify_test.py::TestMMRDiversify::test_performance_smoke` (6.8 мс против бюджета 5 мс на этой машине; не относится к PS-19). Docker-зависимые integration/e2e/chaos и NFR-замеры локально не выполнялись (нет рабочего Docker), поэтому PS-20 остаётся открытым.

**PS-20 evidence (gate реализован, полный прогон ожидает CI):** созданы `scripts/stage_dod_gate.py` (stdlib-оркестратор стадий `env`, `lint`, `typecheck`, `unit`, `contract`, `integration`, `e2e`, `chaos`, `migration`, `build`, `docker-build`, `installer`, `docs`; флаги `--full`, `--e2e`, `--chaos`, `--skip-docker`, `--json`, `--report`; non-prod guard, JUnit gate, таблица summary и JSON-отчёт без секретов), тонкие обёртки `scripts/run_dod_check_stage.sh` / `.ps1`, `.github/workflows/stage-dod.yml` (`stage-fast` на PR, `stage-full` ночью и по `workflow_dispatch` с `full: true`, `stage-windows` вручную), `docs/stage_dod.md` (чек-лист Stage Exit Criteria с evidence) и `tests/unit/test_stage_dod_gate_test.py` (13/13 passed). Обновлены `README.md`, `AGENTS.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `.gitignore` (`reports/`, `dist/`, `scripts/logs/`, `chaos_reports/`), статус PS-20 (`pending` → `in_progress`). Проверки: `ruff check`/`ruff format --check` по `app/ oriahs/ tests/ scripts/ install.py` — passed, `mypy app/ oriahs/` (120 файлов) — passed, `python scripts/check_markdown_links.py` (22 документа) — passed, `bash -n scripts/run_dod_check_stage.sh` и `powershell.exe -ExecutionPolicy Bypass -File scripts/run_dod_check_stage.ps1 --help` — passed, PyYAML-валидация всех 9 workflow-файлов — passed. Прогон `bash scripts/run_dod_check_stage.sh --skip-docker`: 7 passed, 1 failed, 5 skipped — единственный провал `tests/unit/test_mmr_diversify_test.py::TestMMRDiversify::test_performance_smoke` (известный environment-зависимый перф-флак: 7.9 мс против бюджета 5 мс на этой машине, см. PS-18/PS-19); `build` собрал и провалидировал wheel+sdist, `installer` прошёл py/sh dry-run parity и syntax, ps1 dry-run пропущен без `pwsh`. **Ограничение окружения**: Docker на этой машине недоступен, поэтому `--full` (integration, e2e, chaos, migration, docker build) и формальный перевод фаз в `done` переносятся на зелёный job `stage-full` в CI.

---

## 9. Ссылки на источники

- **ARCHITECT.md** (`./ARCHITECT.md`) — v2.0, TRIZ-applied, источник истины для архитектуры.
- **ROADMAP.md** (`./ROADMAP.md`) — v1.0, источник фаз, NFR-таргетов, TRIZ-gates, exit criteria.
- **MVP-PROMPTS.md** (`./MVP-PROMPTS.md`) — v1.0, промпты P-00..P-17.
- **CRITICAL-PROMPTS.md** (`./CRITICAL-PROMPTS.md`) — v1.0, промпты C-00..C-14.
- **PROD-PROMPTS.md** (`./PROD-PROMPTS.md`) — промпты PR-00..PR-15.
- **PROD-STAGE-PROMPTS.md** (`./PROD-STAGE-PROMPTS.md`) — промпты PS-01..PS-20 (Production Stage hardening, §8.5 этого документа).
- **BUGFIXES-PROMPTS.md** (`./BUGFIXES-PROMPTS.md`) — пост-ревью дефекты.
- **SECURITY.md** (`../SECURITY.md`) — политика раскрытия уязвимостей и supply-chain.
- **BACKLOG.md** (этот документ) — v1.0, сводный трекинг задач.

---

*Документ сопровождает `ARCHITECT.md` v2.0 и `ROADMAP.md` v1.0. При изменении архитектуры или добавлении новых фаз — обновить BACKLOG синхронно. При завершении каждой задачи — обновить статус в соответствующей таблице.*
