# PROD-STAGE-PROMPTS — Промпты Production Stage: устранение блокеров production-готовности, упаковка и релиз

> **Источник**: аудит репозитория OriaHS от 2026-12-22 (`ARCHITECT.md` v2.0, `ROADMAP.md` v1.0, `BACKLOG.md` v1.0, `PROD-PROMPTS.md` v1.0, `CRITICAL-PROMPTS.md` v1.0, `MVP-PROMPTS.md` v1.0)
> **Назначение**: закрыть разрыв между заявленным статусом Production-Ready и фактическим состоянием кодовой базы, оформить проект как PyPI-пакет `oriahs` с публичным фасадом, контейнер в GitHub Packages (GHCR), однофайловые инсталляторы (`install.py`, `install.sh`, `install.ps1`) и полный CI-контур.
> **Предусловие**: базовые фазы реализованы. На 2026-12-22: `ruff check` и `mypy app/` (strict, 99 файлов) зелёные; `pytest tests/unit/ tests/test_smoke.py -m "not slow"` — `554 passed, 2 skipped`; `alembic heads` — `012_tenant_search_stats`.
> **Ключевые находки аудита**: нет аутентификации/авторизации и tenant isolation; персонализация использует `np.random.randn(1024)` вместо эмбеддингов документов; фоновое обновление профиля — `asyncio.create_task` с request-scoped сессией; GDPR-роуты `users` — заглушки; инкрементальные фасеты — `NotImplementedError` при включённом флаге; chaos-тесты и `scripts/run_chaos_weekly.py` падают на импорте; в PR CI только lint/mypy/unit/contract, integration — только в ночном workflow, e2e и chaos не запускаются нигде; ошибки с `{exc}` утекают клиенту; `debug=True` и `hash_query_text=False` по умолчанию; расхождение лицензии MIT/Apache и дублирование версии; `pytest-mock` в runtime-зависимостях; нет сборки/публикации на PyPI и GHCR, нет инсталляторов; метрики размечены неограниченным `tenant_id`.
> **Стек**: Python 3.11+ (FastAPI, SQLAlchemy 2.x async, asyncpg), PostgreSQL 16 (+ pgvector, pg_trgm), Qdrant 1.x, Redis 7, OpenTelemetry SDK, Docker Compose v2.
> **Целевой агент**: Claude Code / любой ИИ-агент, следующий spec-driven формату.
> **Стиль промптов**: Context / Goal / Constraints / References / Acceptance Criteria / Forbidden patterns / Suggested files.
> **Гранулярность**: 1 промпт = 1 задача (~30–120 минут работы агента).

---

## 0. Как пользоваться этим документом

### 0.1. Приоритеты и порядок выполнения

| Приоритет | Смысл |
|---|---|
| **P0** | Блокер: релиз и приём продового трафика запрещены до закрытия |
| **P1** | Обязателен для завершения Production Stage |
| **P2** | Усиление надёжности/observability; обязателен до stage exit, но не блокирует ранние волны |

Рекомендуемые волны:

1. **Волна 1 (P0, безопасность и корректность)**: **PS-01** → **PS-02** (после PS-01), **PS-03**, **PS-04** → **PS-05** → **PS-06** (после PS-01 и PS-04), **PS-09**, **PS-16**.
2. **Волна 2 (P1, качество и CI)**: **PS-07**, **PS-08** → **PS-10**, **PS-11**.
3. **Волна 3 (P1, релиз и дистрибуция)**: **PS-12** → **PS-13** → **PS-14** → **PS-15**.
4. **Волна 4 (P1/P2, эксплуатация и документация)**: **PS-17**, **PS-18**, **PS-19**, **PS-20** (последним, после всех остальных).

> Зависимости: PS-02 зависит от контекста аутентификации PS-01; PS-05 использует результат PS-04; PS-06 зависит от PS-01 и PS-04; PS-10 зависит от PS-08; PS-13 и PS-14 зависят от PS-12; PS-15 зависит от PS-13 и PS-14; PS-20 — финальный gate после PS-01..PS-19.

### 0.2. Глобальные правила для агента

1. **Перед стартом каждого промпта** открыть только релевантные §ref из `analitics/ARCHITECT.md` и `analitics/ROADMAP.md`, а также `analitics/BACKLOG.md` и этот документ.
2. **Не выходить за рамки этапа**: задачи Improvements (IM-01..IM-13: LambdaMART, каскадный fusion, tenant tiering, read replicas, Redis Cluster, CDC Debezium и т.д.) в этом этапе запрещены.
3. **Никаких заглушек вместо заявленной функциональности**: если функциональность не реализуется — она выключена по умолчанию, удалена из публичных заявлений/README и честно отражена в `BACKLOG.md`.
4. **Секреты**: никаких захардкоженных паролей/ключей; в prod запрещены дефолтные значения (`postgres`, `minioadmin`, пустой Qdrant API-ключ при публичном доступе и т.п.). Новые секреты — только через `pydantic-settings`/env/mounted secrets.
5. **Все env-dependent параметры** — через `app/config.py` (`pydantic-settings`), без хардкода порогов, URL и лимитов.
6. **Миграции — только Alembic**, идемпотентные, с `downgrade()`. Текущий head — `012_tenant_search_stats`; следующие свободные ревизии начинаются с `013_...`.
7. **Pydantic-схемы запросов/ответов** — `extra="forbid"`; существующие контракты `POST /index`, `DELETE /index/{doc_id}`, `POST /search` не ломать.
8. **Async-only SQLAlchemy** (asyncpg), без синхронного движка.
9. **Логи**: structlog JSON с `request_id`, `tenant_id`, `trace_id`; запрещено логировать сырые `query`, `content`, `title`, ключи, пароли, `profile_vector`.
10. **Тесты**: придерживаться текущего именования `test_<area>_test.py` в `tests/unit/`, `tests/integration/`, `tests/contract/`, `tests/e2e/`, `tests/chaos/`. Помнить про `addopts = "-m 'not slow'"` в `pyproject.toml`: маркированные сьюты запускать с `-o addopts=""`, иначе тесты silently деселектятся.
11. **Self-check перед завершением промпта**:

    ```bash
    uv run ruff check app/ tests/ scripts/
    uv run ruff format --check app/ tests/ scripts/
    uv run mypy app/
    uv run pytest tests/unit/ tests/test_smoke.py -m "not slow"
    ```

    Плюс тесты, относящиеся к задаче (contract/integration/e2e — по применимости).
12. **После завершения промпта** — краткий отчёт: что сделано, какие Acceptance Criteria выполнены, какие отклонения и почему; обновить `analitics/BACKLOG.md` (раздел «Production Stage (PS-01..PS-20)» и исправление неверных статусов PR-* только при фактическом доказательстве).
13. **Защита от регрессий**: после каждого промпта существующие unit/contract-тесты зелёные; после PS-09/PS-10 — зелёные CI-джобы.

### 0.3. Карта промптов

| ID | Тема | Приоритет | Зависимости | Ключевые артефакты |
|---|---|---|---|---|
| **PS-01** | AuthN/AuthZ и tenant isolation | P0 | — | `app/api/auth.py`, миграция `013_tenant_api_keys.py`, `scripts/manage_api_keys.py`, защита роутов |
| **PS-02** | API hardening | P0 | PS-01 | CORS/security headers/rate limit/request size middleware, глобальные exception handlers, `debug=False` |
| **PS-03** | Privacy/PII и retention | P0 | — | keyed-hash `query_hash`, redaction логов, retention-проверки |
| **PS-04** | Персонализация: реальные эмбеддинги документов | P0 | — | замена `np.random.randn` в `app/services/personalization.py` |
| **PS-05** | Надёжное фоновое обновление профиля | P0 | PS-04 | `app/services/profile_worker.py`, Redis Streams/очередь, graceful shutdown |
| **PS-06** | Реальные GDPR endpoints `users` | P0 | PS-01, PS-04 | `GET /users/{id}/profile`, `DELETE /users/{id}`, tenant boundary |
| **PS-07** | Инкрементальные фасеты: реализация или отключение | P1 | — | `app/search/facets_incremental.py`, интеграция в оркестратор |
| **PS-08** | Починка chaos-тестов и раннера | P1 | — | `tests/chaos/*`, `scripts/run_chaos_weekly.py`, `ChaosConfig` |
| **PS-09** | PR CI: integration + coverage + матрица Python | P0 | — | `.github/workflows/ci.yml`, `pytest-cov`, `fail_under` |
| **PS-10** | Scheduled/ночной CI: e2e, chaos, nightly eval, full integration | P1 | PS-08 | `.github/workflows/nightly.yml` (или расширение `critical-dod.yml`) |
| **PS-11** | Supply-chain security | P1 | — | pip-audit, trivy, SBOM, secret scan, Dependabot/Renovate |
| **PS-12** | Версионирование, лицензия, релиз-метаданные | P1 | — | единый `__version__`, `CHANGELOG.md`, tag-based release |
| **PS-13** | PyPI-пакет `oriahs` + публичный фасад | P1 | PS-12 | `oriahs/`, `py.typed`, extras, console scripts, publish workflow |
| **PS-14** | GitHub Packages: GHCR + GitHub Releases | P1 | PS-12 | `ghcr.io/<owner>/oriahs`, SBOM/provenance/cosign, release assets |
| **PS-15** | Инсталляторы одним файлом: `.py`, `.sh`, `.ps1` | P1 | PS-13, PS-14 | `install.py`, `install.sh`, `install.ps1` |
| **PS-16** | Production-конфиг и настройки БД | P0 | — | pool/timeouts в `config.py`, `session.py`, prod-валидация |
| **PS-17** | Плановые maintenance-задачи в deployment | P1 | PS-16 | scheduler-сервис, cron-задачи, advisory locks |
| **PS-18** | Observability: кардинальность метрик, алерты, PII | P2 | PS-03 | refactor метрик, `monitoring/prometheus/alerts.yml` |
| **PS-19** | Синхронизация документации и статусов | P1 | PS-01..PS-18 | README, BACKLOG, SECURITY.md, ссылки |
| **PS-20** | Stage DoD и регрессионный gate | P1 | PS-01..PS-19 | `scripts/run_dod_check_stage.sh` + `.ps1`, CI workflow |

### 0.4. Ожидаемые новые файлы (сводно)

```
├── install.py / install.sh / install.ps1        # PS-15
├── CHANGELOG.md                                  # PS-12
├── SECURITY.md                                   # PS-19
├── oriahs/                                       # PS-13 (публичный фасад)
│   ├── __init__.py
│   ├── __main__.py
│   ├── cli.py
│   └── py.typed
├── app/
│   ├── api/auth.py                               # PS-01
│   ├── api/errors.py                             # PS-02
│   ├── api/middleware/security.py                # PS-02
│   ├── services/profile_worker.py                # PS-05
│   ├── services/rate_limiter.py                  # PS-02
│   ├── utils/pii.py                              # PS-03
│   └── workers/scheduler.py                      # PS-17 (или deploy/crontab)
├── scripts/manage_api_keys.py                    # PS-01
├── scripts/run_dod_check_stage.sh / .ps1         # PS-20
├── monitoring/prometheus/alerts.yml              # PS-18
├── .github/workflows/publish-pypi.yml            # PS-13
├── .github/workflows/publish-ghcr.yml            # PS-14
├── .github/workflows/nightly.yml                 # PS-10
├── .github/dependabot.yml                        # PS-11
└── tests/...                                     # тесты к каждому PS-*
```

---

## 1. Промпты

---

## PS-01 — AuthN/AuthZ и tenant isolation

> **Приоритет**: P0 | **Зависимости**: нет | **Артефакт**: `app/api/auth.py`, миграция `013_tenant_api_keys.py`, `scripts/manage_api_keys.py`, защита всех роутов

### Context

Сейчас в API нет ни аутентификации, ни авторизации: `tenant_id` приходит в теле запроса (`app/api/schemas.py:39,99,265`), а `POST /index`, `DELETE /index/{doc_id}`, `GET /index/status/{token}`, `POST /search`, `POST /search/click` доступны анонимно. `DELETE /users/{user_id}` и `GET /users/{user_id}/profile` (`app/api/routes/users.py:25,48`) и админские `/experiments*` (`app/api/routes/experiments.py`) открыты любому клиенту. Любой может читать, индексировать и удалять документы любого тенанта, удалять чужие профили. Tenant isolation держится только на UUID в теле запроса.

### Goal

1. Добавить модель учётных данных API:
   - миграция `013_tenant_api_keys.py`: таблица `api_keys` (`id UUID PK`, `tenant_id UUID NULL` — NULL для admin, `name TEXT`, `key_prefix TEXT`, `key_hash TEXT UNIQUE`, `role TEXT CHECK IN ('tenant','admin')`, `is_active BOOLEAN`, `created_at`, `revoked_at`, `last_used_at`), индексы по `key_hash`, `tenant_id`;
   - хранить только хеш ключа (SHA-256/HMAC с серверным pepper); сам ключ показывается один раз при создании;
   - `app/db/models/api_key.py`, `app/db/queries/api_keys.py`.
2. Создать `app/api/auth.py`:
   - `AuthContext { tenant_id: UUID | None, role: Literal["tenant","admin"], key_id: UUID }`;
   - зависимость `get_auth_context(x_api_key: Header | None, authorization: HTTPBearer | None) -> AuthContext`, поддерживает `X-API-Key` и `Authorization: Bearer <key>`;
   - отсутствие/невалидный/отозванный ключ → `401` с `WWW-Authenticate: ApiKey`; недостаточно прав → `403`;
   - сравнение хеша константное время; ключ не логируется.
3. Защитить роуты:
   - tenant-ключ обязан иметь `tenant_id`; для `/index`, `/search`, `/search/click` `tenant_id` из тела (если передан) должен совпадать с `AuthContext.tenant_id`, иначе `403`; рекомендуется брать tenant из контекста, сохраняя поле в схеме для совместимости;
   - admin может управлять `/experiments*` и (опционально) работать с любым `tenant_id`;
   - `GET/DELETE /users/{user_id}` доступны только tenant-ключу своего тенанта (пользователь должен принадлежать этому `tenant_id`) или admin;
   - все запросы к БД/outbox/outbox-status ограничить `tenant_id` из `AuthContext` там, где данные tenant-scoped;
   - `/health/live`, `/health/ready` остаются доступны инфраструктуре без API-ключа.
4. Добавить `scripts/manage_api_keys.py`: `create --tenant-id ... --role tenant|admin --name ...`, `revoke --key-id ...`, `list`; ключ печатается один раз, в БД только хеш.
5. Ввести `AuthConfig` (`AUTH_ENABLED: bool = True`, `AUTH_ALLOW_ANONYMOUS_DEV: bool = False`, параметры pepper/формата). В `prod` при `AUTH_ENABLED=false` приложение падает на старте (см. PS-16).
6. Обновить существующие тесты: unit/contract FastAPI-тесты используют override зависимости `get_auth_context`; добавить отдельные тесты аутентификации и изоляции.

### Constraints

- Никаких plaintext-ключей в БД/логах/`repr`; ключи не попадают в `search_events`.
- Не доверять `tenant_id`/`user_id` из клиентского тела без проверки против контекста.
- Не требовать API-ключ от `/health/live` и `/health/ready`.
- Не вводить внешний IdP (OAuth/Keycloak) в этом промпте — только API-ключи.
- Миграция должна иметь рабочий downgrade; после неё `alembic heads` показывает `013_tenant_api_keys`.

### References

- `app/api/schemas.py` — `IndexRequest`, `SearchRequest`, `ClickRequest` (поля `tenant_id`).
- `app/api/routes/{index,search,users,experiments}.py` — все защищаемые роуты.
- `app/api/deps.py`, `app/db/session.py`, `app/db/queries/users.py`.
- `analitics/ARCHITECT.md` — tenant isolation, безопасность, API-контракты (§14); `analitics/ROADMAP.md` — NFR безопасности.

### Acceptance Criteria

- Запрос без ключа к `/search`, `/index`, `/search/click`, `/users/*`, `/experiments*` → `401`.
- Невалидный/отозванный ключ → `401`; tenant к чужому `tenant_id` → `403`; tenant к `/experiments` → `403`; admin к `/experiments` → `200/201`.
- Tenant A не может прочитать/изменить/удалить документы, профиль или статус индексации Tenant B (unit/integration тесты).
- `DELETE /users/{user_id}` и `GET /users/{user_id}/profile` для пользователя другого тенанта → `404` (не раскрывать существование).
- В логах и БД нет plaintext-ключей; `scripts/manage_api_keys.py list` не показывает ключ.
- `ruff`, `mypy`, unit + contract зелёные; добавлены `tests/unit/test_auth_test.py`, `tests/integration/test_auth_isolation_test.py`.

### Forbidden patterns

- Не принимать `tenant_id` из тела как единственный источник истины.
- Не хранить ключи в env как единственный механизм для множества тенантов (env-ключ допустим только как явно сконфигурированный bootstrap admin-ключ, если это вообще нужно).
- Не логировать `X-API-Key`/`Authorization`.
- Не отключать auth по умолчанию «пока тесты не починим».
- Не ломать `/health/live` и `/health/ready`.

### Suggested files

- `alembic/versions/013_tenant_api_keys.py`
- `app/db/models/api_key.py`, `app/db/queries/api_keys.py`
- `app/api/auth.py`
- `app/api/routes/index.py`, `app/api/routes/search.py`, `app/api/routes/users.py`, `app/api/routes/experiments.py`
- `app/config.py`
- `scripts/manage_api_keys.py`
- `tests/unit/test_auth_test.py`, `tests/integration/test_auth_isolation_test.py`
- `tests/conftest.py`

---

## PS-02 — API hardening: CORS, rate limiting, security headers, санитизация ошибок

> **Приоритет**: P0 | **Зависимости**: PS-01 | **Артефакт**: middleware безопасности, глобальные обработчики ошибок, безопасные дефолты `config.py`

### Context

API не имеет CORS-политики, rate limiting, ограничения размера запроса и security-заголовков. В `app/api/routes/search.py:110,199` текст исключения (`{exc}`) возвращается клиенту в `detail`, раскрывая внутренние детали; `debug=True` по умолчанию (`app/config.py:413`) включает SQL echo (`app/db/session.py:41`) и debug-режим FastAPI.

### Goal

1. Middleware `app/api/middleware/security.py`:
   - **CORS**: явный allowlist `CORS_ORIGINS: list[str] = []`; в prod `"*"` запрещён; `allow_credentials=True` только с явным списком; preflight обрабатывается корректно.
   - **Security headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, опциональный `Strict-Transport-Security` (только при `TLS_ENABLED=true`), `Cache-Control: no-store` для ответов с пользовательскими данными.
   - **Request size limit**: ограничение тела (`MAX_REQUEST_BODY_BYTES=1_048_576` по умолчанию) с проверкой `Content-Length` и потокового лимита → `413`.
   - **Rate limiting**: Redis token bucket (`app/services/rate_limiter.py`) per `tenant_id`/ключ/route для `/search`, `/index`, `/search/click`; параметры `RATE_LIMIT_RPS`, `RATE_LIMIT_BURST`, `RATE_LIMIT_FAIL_OPEN: bool = True`; ответ `429` + `Retry-After` + `X-RateLimit-*`; при недоступном Redis — конфигурируемое поведение (fail-open с метрикой или fail-closed).
2. Глобальные обработчики ошибок (`app/api/errors.py`, регистрация в `app.main.create_app`):
   - единый JSON `{"detail": "...", "request_id": "..."}`;
   - `HTTPException` сохраняет безопасный `detail`, добавляет `request_id`;
   - неожиданные исключения → `500` с общим `"Internal server error"`, без `exc` в теле; лог через `logger.exception` с `request_id`;
   - убрать `detail=f"Search failed: {exc}"` и `detail=f"Click logging failed: {exc}"` из `app/api/routes/search.py`; проверить остальные роуты;
   - `RequestValidationError` → `422` в едином формате без внутренних путей.
3. Конфиг:
   - `AppConfig.debug: bool = False`;
   - `AppConfig.environment: Literal["dev","staging","prod"] = "dev"`;
   - `API_DOCS_ENABLED: bool = True` (в prod можно выключить `/docs`, `/redoc`, `/openapi.json`).
4. `/metrics`: закрыть опциональной аутентификацией (`METRICS_TOKEN`/admin key) или ограничением на уровне сети; описать в README.
5. Не терять статусы `404`, `422`, `504` при переходе на общие обработчики.

### Constraints

- Security-заголовки не ломают health-check и стриминг.
- Rate limit не применяется к `/health/live` и `/health/ready`.
- Не логировать тело запроса и заголовки авторизации.
- Middleware async, не блокирует event loop.
- Все параметры — через `config.py`.

### References

- `app/main.py`, `app/api/routes/search.py`, `app/api/routes/index.py`, `app/api/routes/health.py`, `app/config.py`, `app/db/session.py`.
- `analitics/ARCHITECT.md` §14.1/§14.5 — API-контракты и health.

### Acceptance Criteria

- Неожиданное исключение даёт `500` с `request_id`, но без текста исключения/трейсбека; лог содержит исключение и `request_id`.
- Origin не из allowlist не получает `Access-Control-Allow-Origin`; разрешённый Origin получает.
- Превышение лимита на `/search` → `429` + `Retry-After`; при `rate_limit_fail_open=true` недоступность Redis не роняет запрос.
- Превышение `MAX_REQUEST_BODY_BYTES` → `413`.
- `AppConfig().debug is False`; в `prod` при `debug=true` приложение не стартует (см. PS-16).
- Security headers присутствуют в ответах API; health-эндпоинты доступны без rate limit.
- Тесты: `tests/unit/test_security_middleware_test.py`, `tests/unit/test_error_handling_test.py`, `tests/integration/test_rate_limit_test.py`.

### Forbidden patterns

- Не возвращать `exc`, traceback, SQL, DSN, имена хостов/пути клиенту.
- Не использовать `allow_origins=["*"]` в prod и `allow_credentials=True` с `"*"`.
- Не реализовывать rate limit in-memory на инстанс (нужен общий Redis для горизонтального масштабирования).
- Не глотать `HTTPException` в общем handler.

### Suggested files

- `app/api/middleware/security.py`, `app/api/errors.py`
- `app/services/rate_limiter.py`
- `app/main.py`, `app/config.py`
- `app/api/routes/search.py`, `app/api/routes/index.py`
- `tests/unit/test_security_middleware_test.py`, `tests/unit/test_error_handling_test.py`, `tests/integration/test_rate_limit_test.py`

---

## PS-03 — Privacy/PII и retention

> **Приоритет**: P0 | **Зависимости**: нет (координировать с PS-06, PS-19) | **Артефакт**: keyed-hash запросов, redaction логов, retention-проверки

### Context

`SearchEventsConfig.hash_query_text` по умолчанию `False` (`app/config.py:272`): сырые тексты поисковых запросов пишутся в `search_events` (PII). Также нужно убедиться, что логи/трейсы не содержат сырых запросов, контента документов и векторов профиля. Механика архивации `search_events` старше 90 дней (PR-02) должна гарантированно удалять данные и не логировать секреты S3.

### Goal

1. Включить хеширование запросов по умолчанию:
   - `SearchEventsConfig.hash_query_text: bool = True`;
   - при `hash_query_text=True` сохранять keyed-hash `HMAC-SHA256(key=PII_HASH_KEY, msg=normalized_query)` в формате `sha256:<hex>` вместо сырого текста (допустимо в существующем `query_text` без ломки схемы);
   - добавить `PII_HASH_KEY: SecretStr` в `SearchEventsConfig`; при `hash_query_text=False` в `prod` — запрет старта (PS-16); `False` допустим только в dev/staging с явным флагом.
2. Единый privacy-помощник `app/utils/pii.py`; все пути записи `search_events` (search, click, ночные задачи) используют его, а не пишут сырой `query`.
3. Structlog redaction-процессор (`app/observability/logging.py`): маскировать ключи `query`, `query_text`, `title`, `content`, `profile_vector`, `authorization`, `x-api-key`, `api_key`, `password`, `secret`, `token`; не логировать тело запроса.
4. OTel-спаны (`app/observability/tracing.py`): атрибуты не содержат сырые query/content; допустимы длина, язык, хеш.
5. Проверить retention: `search_events` старше `SEARCH_EVENTS_RETENTION_DAYS` (90) архивируются в Parquet/S3 и удаляются; креды S3 не логируются; архивация не падает и не оставляет партиции навсегда (связано с PS-17).
6. Тесты: unit на HMAC-стабильность (один запрос → один digest, разные — разные), отсутствие сырого query в логах/трейсах, prod-валидация `hash_query_text`.

### Constraints

- Хеш необратим; keyed-HMAC предпочтительнее простого SHA-256.
- Не ломать eval-датасеты: используются `eval/datasets/*.jsonl`, а не `search_events`.
- Схему без необходимости не менять; при добавлении колонки/индекса — только Alembic-миграция.
- Не логировать ключ HMAC.

### References

- `app/config.py` (`SearchEventsConfig`), `app/db/queries/search_events.py`, `app/observability/logging.py`, `app/observability/tracing.py`.
- `alembic/versions/007_search_events_partitions.py`, `scripts/run_partition_management.py`.
- `analitics/ARCHITECT.md` §10.4/§11.4 — privacy/retention; `analitics/BACKLOG.md` §5.8.

### Acceptance Criteria

- По умолчанию новые записи `search_events` не содержат сырой текст запроса (только `sha256:...`/HMAC digest).
- `hash_query_text=false` в `prod` приводит к ошибке валидации конфига/старта.
- Тест redaction: запись лога с `query="секретный запрос"` не содержит подстроку `секретный запрос`.
- Спаны не содержат сырых query/content; unit-тесты зелёные.
- Retention проверен тестом/скриптом: партиции старше `retention_days` архивируются и удаляются.

### Forbidden patterns

- Не хранить `PII_HASH_KEY` в репозитории/`.env.example` с реальным значением.
- Не хешировать нестабильно (случайная соль на каждый вызов).
- Не логировать сырой query/content даже в DEBUG.

### Suggested files

- `app/utils/pii.py`
- `app/config.py`, `app/observability/logging.py`, `app/observability/tracing.py`
- `app/db/queries/search_events.py`
- `tests/unit/test_pii_test.py`, `tests/unit/test_logging_redaction_test.py`

---

## PS-04 — Персонализация: реальные эмбеддинги документов

> **Приоритет**: P0 | **Зависимости**: нет | **Артефакт**: устранение placeholder-векторов в `app/services/personalization.py`

### Context

`PersonalizationService.update_on_click` и `update_on_click_contextual` используют `np.random.randn(1024)` (`app/services/personalization.py:134,147,402,413`) вместо эмбеддинга кликнутого документа. Профиль пользователя содержит случайный шум, персонализация не работает и не воспроизводима. `embedding_service` в методах присутствует, но не используется (TODO).

### Goal

1. Получать эмбеддинг документа по `clicked_doc_id`:
   - загрузить документ из `documents` по `doc_id` + `tenant_id` (tenant-scoped, не deleted);
   - подготовить текст так же, как при индексации (title + content; при асимметричном индексировании — та же функция подготовки/чанкинга; переиспользовать логику `app/services/indexing.py`/`app/embedding/chunking.py`);
   - вектор через `EmbeddingService.embed_texts([...])` с Redis-кэшем (content-hash), `float32`, L2-нормализация;
   - для длинных документов/чанков агрегировать так же, как при индексации, не изобретая новую формулу.
2. Заменить все `np.random.randn(...)`:
   - first click: `profile_vector = clicked_vector`;
   - EMA: `new_profile = α * clicked_vector + (1 - α) * old_profile`, затем renormalize; `α` адаптивный (`ema_alpha_new` при `click_count < new_user_click_threshold`, иначе `ema_alpha_established`); контекстные: `session_profile_alpha` для `session:*`, иначе `context_profile_alpha`.
3. Fallback при невозможности получить документ/эмбеддинг:
   - документ не найден/удалён/пустой текст → профиль не обновлять, `click_count`/`profile_version` не менять, warning-лог с `doc_id`/причиной, метрика ошибок;
   - ошибка `EmbeddingService` → обработать в соответствии с PS-05 (retry), не писать случайный вектор.
4. `tenant_id` использовать для tenant-scoped выборки документа; межтенантное обучение запрещено.
5. Проверить `SearchOrchestrator`: `personalize_scores` получает реальные `doc_vectors` и применяет `0.7 * fused_score + 0.3 * cosine`.
6. Тесты:
   - с моком `EmbeddingService` и БД: первый клик → профиль равен нормализованному вектору документа;
   - EMA-формула до/после порога; контекстные профили обновляются теми же векторами;
   - удалённый/несуществующий документ → профиль не меняется, ошибка зафиксирована;
   - в `app/services/personalization.py` нет `np.random`/`random`.

### Constraints

- Размерность 1024 (`EXPECTED_DIMENSION`), `float32`, L2-нормализация обязательна.
- Не блокировать search-запрос синхронным обновлением (PS-05).
- Не вызывать модель напрямую в обход `EmbeddingService`/кэша.
- Не хранить сырой текст документа в профиле/логах.

### References

- `app/services/personalization.py`, `app/embedding/service.py`, `app/embedding/chunking.py`, `app/services/indexing.py`
- `app/db/queries/documents.py`, `app/db/queries/users.py`, `app/db/queries/user_context_profiles.py`
- `analitics/ARCHITECT.md` §10.1–10.4, §10.6; `analitics/PROD-PROMPTS.md` PR-01/PR-05.

### Acceptance Criteria

- В `personalization.py` отсутствуют placeholder-векторы (`np.random`, `randn`, TODO).
- Unit-тест: профиль после клика по документу D равен нормализованному embedding D (при моке) и меняется по EMA при последующих кликах.
- При удалённом документе профиль и счётчики не меняются; ошибка наблюдаема (лог/метрика).
- Cold-start и disclosure (`debug.personalized`/`cold_start`) работают как раньше.
- Существующие тесты персонализации обновлены/зелёные; `ruff`, `mypy` без ошибок.

### Forbidden patterns

- Не использовать случайные/константные векторы, не делать `np.zeros(1024)`.
- Не создавать новый `EmbeddingService` на каждый клик — использовать переданный/DI.
- Не игнорировать `tenant_id` при загрузке документа.
- Не пересчитывать эмбеддинг в обход кэша, если кэш доступен.

### Suggested files

- `app/services/personalization.py`
- `app/db/queries/documents.py`
- `app/services/indexing.py`
- `tests/unit/test_personalization_test.py`, `tests/unit/test_context_personalization_test.py`, `tests/integration/test_personalized_search_test.py`

---

## PS-05 — Надёжное фоновое обновление профиля

> **Приоритет**: P0 | **Зависимости**: PS-04 | **Артефакт**: фоновый воркер обновления профиля без request-scoped сессии

### Context

В `app/api/routes/search.py:157-190` после ответа запускается `asyncio.create_task(update_profile())`, использующий `personalization_service` (request-scoped `AsyncSession` из `Depends(get_session)`). После возврата ответа FastAPI закрывает сессию — фоновая задача работает с закрытой сессией, может падать молча или теряться при shutdown. Ссылка на задачу не хранится, исключения не наблюдаемы, при рестарте события теряются.

### Goal

1. Убрать `asyncio.create_task` с request-scoped сессией из `POST /search/click`.
2. Реализовать надёжную обработку:
   - после коммита click-event в `search_events` поставить задачу в Redis Stream (`profile_updates`: `event_id`, `user_id`, `tenant_id`, `clicked_doc_id`, `context_key`/`context`) или в существующую очередь/outbox;
   - `app/services/profile_worker.py`: consumer group, чтение сообщений, открытие **собственной** сессии (`async_session_factory()`), вызов `PersonalizationService.update_on_click`/`update_on_click_contextual` с реальным `EmbeddingService`, `XACK`, retry с backoff, dead-letter/метрика после N неудач; идемпотентность по `event_id` (повторная доставка не применяет EMA дважды — dedupe через Redis/БД отметку);
   - запускать воркер в `lifespan` API или отдельным compose-сервисом `profile-worker` (предпочтительно отдельный процесс); при запуске в API — graceful shutdown в lifespan;
   - graceful shutdown: остановить consumer, дождаться обработки in-flight сообщений, закрыть ресурсы; `SIGTERM` не теряет клики.
3. Наблюдаемость: метрики `profile_updates_enqueued_total`, `profile_updates_processed_total`, `profile_updates_failed_total`, `profile_updates_queue_depth` (без unbounded-меток — см. PS-18), логи с `request_id`/`click_event_id`, без PII.
4. `POST /search/click` возвращает `{"logged": True}` после коммита события и успешной постановки в очередь; если очередь недоступна — не терять клик молча (503 или durable fallback через БД/outbox — выбрать и задокументировать).
5. Тесты:
   - unit: воркер обрабатывает сообщение, retry при ошибке, dedupe по `event_id`, graceful stop;
   - integration: клик через API обновляет профиль даже после закрытия request-scoped сессии;
   - тест, что при shutdown/ошибке задачи не возникает `Session is closed`/необработанных исключений; нет fire-and-forget задач без ссылки.

### Constraints

- Не использовать request-scoped `AsyncSession` в фоне.
- Не блокировать `POST /search/click` ожиданием embedding/EMA (кроме быстрой постановки в очередь).
- Не применять EMA дважды к одному `click_event_id`.
- Пороги/батчи/retry — через `config.py`.
- Использовать существующую инфраструктуру Redis 7/Streams, без новых внешних брокеров.

### References

- `app/api/routes/search.py` (`log_click`, строки 114–199)
- `app/services/personalization.py`, `app/embedding/service.py`
- `app/db/redis_client.py`, `app/db/session.py`, `app/reconciler/worker.py` (образец consumer/backoff)
- `analitics/ARCHITECT.md` §4.4/§10.1/§14.1

### Acceptance Criteria

- В `POST /search/click` отсутствует `asyncio.create_task` с request-scoped сервисом/сессией.
- Клик обновляет профиль через воркер; ошибка embedding ретраится; повторная доставка не обновляет профиль дважды.
- Graceful shutdown дожидается in-flight сообщений; тесты подтверждают отсутствие использования закрытой сессии.
- Метрики очереди/обработки в `/metrics`; логи без PII.
- Существующие тесты клика и новые unit/integration тесты зелёные.

### Forbidden patterns

- Не использовать `asyncio.create_task` без хранения ссылки и без собственной сессии.
- Не выполнять embedding/EMA синхронно в обработчике HTTP-запроса.
- Не терять клики при рестарте/недоступности Redis (минимум — durable fallback/повторная обработка).
- Не логировать сырой query/content.

### Suggested files

- `app/api/routes/search.py`
- `app/services/profile_worker.py`
- `app/db/redis_client.py`, `app/config.py`
- `app/main.py` (lifespan) и/или `docker-compose.yml` (`profile-worker`)
- `tests/unit/test_profile_worker_test.py`, `tests/integration/test_click_profile_update_test.py`

---

## PS-06 — Реальные GDPR endpoints `users`

> **Приоритет**: P0 | **Зависимости**: PS-01, PS-04 | **Артефакт**: рабочие `GET /users/{user_id}/profile` и `DELETE /users/{user_id}`

### Context

`app/api/routes/users.py:48-83`: `GET /users/{user_id}/profile` возвращает заглушку `click_count=0, profile_version=0, profile_vector=None` (TODO), не проверяя существование пользователя и не фильтруя по тенанту. `app/api/routes/users.py:44`: `gdpr_delete(user_id, user_id)` передаёт `user_id` в качестве `tenant_id` (TODO: tenant_id needed?). Нет удаления контекстных профилей и обработки 404.

### Goal

1. `GET /users/{user_id}/profile`:
   - `tenant_id` из `AuthContext` (PS-01);
   - загрузить `User` по `(user_id, tenant_id)`; если не найден → `404`;
   - вернуть `{"user_id", "tenant_id", "click_count", "profile_version", "profile_vector": list[float] | None}` (вектор из БД без искажений);
   - профиль другого тенанта → `404`.
2. `DELETE /users/{user_id}`:
   - `tenant_id` из `AuthContext`; `personalization_service.gdpr_delete(user_id, tenant_id)`;
   - обнулять/удалять `profile_vector` пользователя **и** все его контекстные профили (`user_context_profiles`, `delete_for_user`), `click_count=0`, `profile_version=0`; строку `users` сохранять для аудита (ARCHITECT §10.4);
   - идемпотентность: повторный вызов → `200 {"deleted": true}`; неизвестный пользователь → `200` (рекомендуется для GDPR-идемпотентности) или `404` — зафиксировать поведение и покрыть тестом;
   - аудит-лог без PII; метрика `gdpr_deletes_total`.
3. Убедиться, что GDPR-операции не оставляют векторов в Redis-кэшах/профилях (инвалидировать связанные кэши, если есть).
4. Тесты:
   - export возвращает реальные значения после кликов;
   - delete обнуляет default + contextual профили;
   - tenant isolation (A не может читать/удалять B);
   - GDPR-delete не удаляет строку пользователя; `profile_vector is None`.
5. Зафиксировать в README/docs, что GDPR-эндпоинты требуют аутентификации тенанта.

### Constraints

- Не использовать `user_id` как `tenant_id`.
- Не отдавать `profile_vector` пользователя другого тенанта.
- Не логировать вектор/историю кликов.
- Не ломать существующие тесты personalization; новые response-модели — `extra="forbid"`.
- Схема ответа `GET` стабильна и типизирована (pydantic-модель).

### References

- `app/api/routes/users.py`, `app/services/personalization.py`, `app/db/queries/users.py`, `app/db/queries/user_context_profiles.py`
- `app/api/auth.py` (PS-01)
- `analitics/ARCHITECT.md` §10.4; `analitics/PROD-PROMPTS.md` PR-01.

### Acceptance Criteria

- `GET /users/{id}/profile` возвращает актуальные `click_count`, `profile_version`, `profile_vector`, `404` для неизвестного/чужого пользователя.
- `DELETE /users/{id}` с tenant-ключом сбрасывает default и контекстные профили; повторный вызов идемпотентен; строка пользователя остаётся с `profile_vector IS NULL`.
- Тесты `tests/unit/test_users_gdpr_test.py`, `tests/integration/test_users_gdpr_test.py` зелёные.
- `ruff`, `mypy` зелёные.

### Forbidden patterns

- Не оставлять placeholder/TODO в обработчиках.
- Не принимать `tenant_id` из query/body без проверки против `AuthContext`.
- Не удалять строку `users` при GDPR-delete (нужен аудит).

### Suggested files

- `app/api/routes/users.py`
- `app/api/schemas.py` (response-модель профиля)
- `app/services/personalization.py`, `app/db/queries/user_context_profiles.py`
- `tests/unit/test_users_gdpr_test.py`, `tests/integration/test_users_gdpr_test.py`

---

## PS-07 — Инкрементальные фасеты: реализация или отключение

> **Приоритет**: P1 | **Зависимости**: нет (после PS-01 для tenant-scoped ключей) | **Артефакт**: `app/search/facets_incremental.py` и интеграция

### Context

`app/search/facets_incremental.py` — заглушка: `compute_incremental_facets` всегда бросает `NotImplementedError` (`:19`), при этом флаг `incremental_facets_enabled` включён по умолчанию (`app/config.py:396`), а `BACKLOG.md` помечает PR-11 как done.

### Goal

Выбрать один из двух путей и довести до production-качества (рекомендуется первый).

**Вариант A — реализовать по PR-11:**

1. Реализовать `compute_incremental_facets` (или переименовать по фактической архитектуре): Redis-кэш `facets:{tenant_id}:{query_hash}:{page}` (либо согласованный формат с обязательным `tenant_id`), TTL из `IncrementalFacetsConfig.cache_ttl_seconds` (600 с), сериализация buckets, инкрементальный merge при повторном запросе с той же базой/фильтрами.
2. Интегрировать в `SearchOrchestrator`/`app/search/facets.py`: при `incremental_facets_enabled=True` и `req.facets` использовать кэш/инкрементальный путь; при промахе — полный расчёт и запись в кэш; ошибка Redis не роняет поиск (fallback на полный расчёт + метрика).
3. Метрики cache hit/miss/error/evictions; логи без сырых query (хеш).
4. Тесты: hit/miss, TTL (fakeredis), merge, tenant isolation, пустой facets не кэшируется/не ломает, feature flag off → старое поведение.

**Вариант B — честно отключить:**

1. Удалить stub-функцию/модуль или заменить на явный guard, недостижимый по умолчанию; установить `incremental_facets_enabled=False` по умолчанию.
2. Обновить `BACKLOG.md`: PR-11 → `pending`/`in_progress` с пометкой «stub, отключено».

### Constraints

- Ключи Redis обязаны включать `tenant_id` (иначе cross-tenant утечка фасетов).
- `query` не попадает в ключ в открытом виде (стабильный хеш).
- Не менять API-контракт `facets` в `SearchResponse`.
- Не оставлять флаг `enabled=True` при заглушке.

### References

- `app/search/facets_incremental.py`, `app/search/facets.py`, `app/search/orchestrator.py`, `app/config.py` (`IncrementalFacetsConfig`, `FeatureFlags.incremental_facets_enabled`)
- `app/db/redis_client.py`, `analitics/PROD-PROMPTS.md` PR-11, `analitics/BACKLOG.md` §3.1/§3.2.

### Acceptance Criteria

- В коде нет достижимого `NotImplementedError` для включённой функциональности; дефолт флага соответствует реальному состоянию.
- При варианте A: unit/integration тесты подтверждают hit/miss/TTL/tenant isolation и fallback при недоступном Redis; метрики видны в `/metrics`.
- При варианте B: `incremental_facets_enabled=False` по умолчанию, stub удалён/недостижим, `BACKLOG.md` обновлён.
- `ruff`, `mypy`, `pytest tests/unit/` зелёные.

### Forbidden patterns

- Не оставлять «TODO: реализовать» при включённом флаге.
- Не кэшировать фасеты между тенантами.
- Не класть сырой query в Redis-ключ.

### Suggested files

- `app/search/facets_incremental.py`, `app/search/facets.py`, `app/search/orchestrator.py`
- `app/config.py`
- `tests/unit/test_facets_test.py`, `tests/integration/test_search_with_facets_test.py`
- `analitics/BACKLOG.md`

---

## PS-08 — Починка chaos-тестов и раннера

> **Приоритет**: P1 | **Зависимости**: нет | **Артефакт**: собираемые `tests/chaos/*`, рабочий `scripts/run_chaos_weekly.py`

### Context

`tests/chaos/conftest.py:20` импортирует несуществующий `app.search.service.SearchService`, использует несуществующие поля/методы `ChaosConfig` (`ensure_non_production`, `redis_host`, `qdrant_container_name`, `search_slo_ms`, `api_base_url`, `redis_maxmemory_mb`, `report_s3_bucket`, `metrics_port`). `scripts/run_chaos_weekly.py:23` импортирует несуществующий `setup_metrics` из `app.observability.metrics`. `pytest tests/chaos` падает на сборе; «chaos engineering weekly» не работает и не запускается в CI.

### Goal

1. Привести `tests/chaos/conftest.py` и тесты к актуальному API:
   - заменить импорт `SearchService` на реальные компоненты (`SearchOrchestrator`, `create_app`, HTTP-клиент);
   - либо добавить в `ChaosConfig` (`app/config.py`) недостающие поля из env (`CHAOS_*`) и метод `ensure_non_production()` (`environment != "prod"`), либо переписать тесты под существующую конфигурацию — выбрать и не оставлять расхождений;
   - использовать `httpx.AsyncClient` с `ASGITransport` (учесть устаревание `AsyncClient(app=...)`) и корректный lifecycle приложения.
2. Починить `scripts/run_chaos_weekly.py`:
   - убрать несуществующий `setup_metrics`; использовать существующие `app.observability.metrics`/instrumentator или удалить дублирующую телеметрию;
   - обеспечить запуск сценариев (kill Qdrant, delay reranker, fill Redis cache) против поднятого стека, корректное восстановление и postcondition-проверки;
   - JSON-отчёт и ненулевой exit code при провале.
3. Разметить chaos-тесты маркером `chaos`, e2e — маркером `e2e` (добавить в `pyproject.toml` markers), чтобы запускать с `-o addopts=""`.
4. `uv run pytest tests/chaos --collect-only -q -o addopts=""` проходит без ошибок; тесты корректно skip/падают с понятным сообщением при недоступной инфраструктуре (не падать на импорте).
5. `scripts/run_chaos_weekly.py` импортируется и проходит `--help`/dry-run.

### Constraints

- Chaos-тесты безопасны: только non-prod окружение (`environment != "prod"`), обязательное восстановление контейнеров после сценария.
- Не удалять chaos-сценарии ради «зелёного сбора»: починить; временный skip допустим только с причиной и записью в BACKLOG.
- Не использовать устаревшие/удалённые модули.

### References

- `tests/chaos/conftest.py`, `tests/chaos/test_kill_qdrant.py`, `tests/chaos/test_delay_reranker.py`, `tests/chaos/test_fill_redis_cache.py`
- `scripts/run_chaos_weekly.py`, `app/config.py` (`ChaosConfig`), `app/main.py`
- `analitics/PROD-PROMPTS.md` PR-09; `pyproject.toml` (markers/addopts).

### Acceptance Criteria

- `uv run pytest tests/chaos --collect-only -q -o addopts=""` без ошибок сбора; при наличии Docker-стека сценарии выполняются и восстанавливают состояние.
- `uv run python scripts/run_chaos_weekly.py --help` (и dry-run, если предусмотрен) работает; импорт без ошибок.
- `ChaosConfig` и тесты согласованы; несуществующих полей/методов нет.
- `ruff`, `mypy` зелёные; исправления отражены в отчёте.

### Forbidden patterns

- Не оставлять импорты несуществующих модулей/классов.
- Не запускать chaos в prod по умолчанию.
- Не удалять postcondition-проверки восстановления.

### Suggested files

- `tests/chaos/conftest.py`, `tests/chaos/test_*.py`
- `scripts/run_chaos_weekly.py`
- `app/config.py` (`ChaosConfig`)
- `pyproject.toml` (markers)

---

## PS-09 — PR CI: integration, coverage gate, матрица Python

> **Приоритет**: P0 | **Зависимости**: нет | **Артефакт**: расширенный `.github/workflows/ci.yml`, `pytest-cov`, покрытие

### Context

`.github/workflows/ci.yml` на PR запускает только `lint`, `typecheck`, `unit`, `contract`. Integration-тесты (PostgreSQL + Qdrant + Redis через testcontainers) запускаются только в ночном `critical-dod.yml`; e2e и chaos не запускаются нигде. Нет `pytest-cov` и порога покрытия (`[tool.coverage.run]` есть, `fail_under` отсутствует). CI проверяет только Python 3.12 при `requires-python >= 3.11`.

### Goal

1. Добавить в `.github/workflows/ci.yml` job `integration`:
   - запускается на `pull_request` и `push`;
   - `uv sync --frozen`, `RERANKER_MOCK_MODE=true`;
   - `uv run pytest tests/integration/ -o addopts="" -m "not slow" -v --junitxml=reports/integration.xml` (быстрый набор; полный — в nightly PS-10);
   - использовать testcontainers (Docker доступен на `ubuntu-latest`) или service containers Postgres/Qdrant/Redis; тесты не требуют GPU.
2. Покрытие:
   - добавить `pytest-cov` в dependency-group `dev`;
   - измерять покрытие на PR (unit + contract + integration fast), публиковать отчёт (artifact/терминал);
   - установить `[tool.coverage.report] fail_under = <baseline>`: измерить фактический базовый процент на зелёном дереве и зафиксировать его как ratchet (не занижать и не выдумывать; повышать можно с обоснованием в PR).
3. Матрица Python: `unit` (и при необходимости `lint`) на 3.11 и 3.12; `mypy` оставить на 3.12, если `python_version` настроен на 3.12. Убедиться, что зависимости доступны для 3.11.
4. Артефакты: junit/coverage xml с `if: always()`, разумный `retention-days`; concurrency не отменяет ночные workflow.
5. Не отключать и не ослаблять существующие проверки.

### Constraints

- Никаких `continue-on-error: true`, `|| true`, исключения integration-тестов из-за флаков без issue.
- Не деселектить тесты молча: явно `-o addopts=""` там, где нужно, и осознанные маркеры (`-m "not slow"` на PR).
- Не требовать GPU на PR-раннерах.
- Время PR-джоб разумное (timeout ≤ 40 минут).

### References

- `.github/workflows/ci.yml`, `.github/workflows/critical-dod.yml`
- `pyproject.toml` (`[tool.pytest.ini_options]`, `[tool.coverage.run]`, dependency-groups)
- `tests/integration/*`, `tests/conftest.py`

### Acceptance Criteria

- На PR выполняются `lint`, `typecheck`, `unit`, `contract`, `integration` (fast) и coverage job; все зелёные.
- Coverage XML и junit-артефакты загружаются; при падении порога CI падает.
- Unit-тесты проходят на Python 3.11 и 3.12.
- В `pyproject.toml` есть `fail_under` и `pytest-cov` в dev-зависимостях; `uv.lock` обновлён.
- Workflow не содержит `continue-on-error`/`|| true` для обязательных проверок.

### Forbidden patterns

- Не выключать integration на PR ради скорости — для этого есть fast subset.
- Не задавать искусственный высокий процент без измерения.
- Не добавлять `pytest-cov` в runtime dependencies.

### Suggested files

- `.github/workflows/ci.yml`
- `pyproject.toml`, `uv.lock`
- `tests/integration/conftest.py` (если нужна адаптация под CI)

---

## PS-10 — Scheduled/ночной CI: e2e, chaos, nightly eval, full integration

> **Приоритет**: P1 | **Зависимости**: PS-08 | **Артефакт**: nightly/weekly workflow с реальным запуском e2e, chaos, nightly eval

### Context

`critical-dod.yml` по расписанию запускает unit, integration (полный) и compose-smoke, но **не запускает** `tests/e2e/`, `tests/chaos/` и nightly eval. E2E-тесты не входят ни в один workflow; chaos-тесты сломаны (PS-08). `tests/e2e` собирает 22 теста, но при дефолтном `addopts = "-m 'not slow'"` большинство деселектится; в `critical-dod` интеграционные тесты запускаются через `-o addopts=""`, но nightly eval в CI отсутствует.

### Goal

1. Создать `.github/workflows/nightly.yml` (или переработать `critical-dod.yml`, сохранив/упростив существующее) со следующими jobs:
   - **full integration** (daily): `pytest tests/integration/ -o addopts="" -v --junitxml=...` (включая slow), `RERANKER_MOCK_MODE=true`;
   - **e2e** (daily): поднять стек через `docker compose --profile app up -d --build` (или `./scripts/infra_up.sh`/`infra_up.ps1`), дождаться `/health/ready`, запустить `pytest tests/e2e/ -o addopts="" -v`, собрать артефакты, обязательно `docker compose down -v` в `if: always()`;
   - **nightly eval** (daily): запустить `scripts/run_nightly_eval.sh` / `python -m app.eval` против seed-корпуса (`scripts/seed_eval_corpus.py`), проверить regression threshold, загрузить отчёт;
   - **chaos** (weekly, schedule `0 6 * * 0`): после PS-08 запустить `scripts/run_chaos_weekly.py` или `pytest tests/chaos/ -o addopts="" -m chaos` в non-prod compose-окружении, с postcondition-проверками.
2. Убедиться, что e2e/chaos тесты действительно выполняются (не skip/desync из-за дефолтного `addopts`); выставить корректные маркеры и `environment` (chaos — только non-prod).
3. Все jobs — `workflow_dispatch` для ручного запуска; отчёты/junit/логи — артефактами; понятный failure-summary.
4. Убрать/заменить дублирующие части в `critical-dod.yml`, чтобы не было двух конкурирующих nightly-конвейеров (один источник правды).
5. При недоступности Docker/сети job падает с понятной ошибкой (не пропускает e2e/chaos молча).

### Constraints

- Никаких запусков chaos против prod; в workflow явно `ENVIRONMENT=staging`/`test` (см. PS-16).
- GPU не требуется: для детерминизма — `RERANKER_MOCK_MODE=true`; embedding-модели можно мокать или использовать CPU-режим в пределах таймаута (если загрузка bge-m3 слишком тяжёлая — зафиксировать и использовать mock/кэш; не отключать e2e молча).
- Секреты — через GitHub Secrets; не печатать `.env`.
- Обязательный cleanup (`down -v`) при любом исходе.

### References

- `.github/workflows/critical-dod.yml`, `scripts/run_chaos_weekly.py`, `scripts/run_nightly_eval.sh`, `scripts/seed_eval_corpus.py`, `scripts/infra_up.sh`
- `tests/e2e/*`, `tests/chaos/*`, `pyproject.toml` (markers)

### Acceptance Criteria

- Ночной workflow содержит jobs для full integration, e2e, nightly eval; weekly — chaos; все запускаются по расписанию и вручную.
- В логах CI видно фактическое выполнение e2e/chaos (ненулевое количество passed, не всё skipped).
- При падении e2e/eval/chaos workflow красный, артефакты сохранены, стек остановлен.
- Нет дублирующегося/конкурирующего nightly-конвейера.

### Forbidden patterns

- Не оставлять `pytest tests/e2e` без `-o addopts=""`/маркеров, приводящий к пустому прогону.
- Не запускать chaos в prod.
- Не глотать ошибки запуска docker compose.

### Suggested files

- `.github/workflows/nightly.yml` (или обновлённый `critical-dod.yml`)
- `tests/e2e/conftest.py`, `tests/chaos/conftest.py`
- `scripts/run_nightly_eval.sh`, `scripts/run_chaos_weekly.py`
- `pyproject.toml`

---

## PS-11 — Supply-chain security

> **Приоритет**: P1 | **Зависимости**: нет (после PS-13/PS-14 — расширить на публикацию) | **Артефакт**: security-джобы CI, Dependabot/Renovate, SBOM

### Context

CI не проверяет уязвимости зависимостей, не сканирует Docker-образ, не генерирует SBOM и не проверяет секреты. Нет Dependabot/Renovate. `uv.lock` есть, но его обновление не автоматизировано. Для production-уровня и публикации пакетов нужен supply-chain контроль.

### Goal

1. Добавить в CI:
   - `pip-audit` (через `uv run pip-audit` или `uvx pip-audit`) по окружению/`uv.lock`; падать на HIGH/CRITICAL уязвимостях (порог настраиваемый); артефакт отчёта;
   - secret scanning (gitleaks или встроенный GitHub secret scanning + job) на PR/push;
   - сборку Docker-образа и сканирование `trivy` (image: OS+library, severity HIGH/CRITICAL → fail; SARIF/artifact);
   - генерацию SBOM (CycloneDX/SPDX через `syft`/`anchore/sbom-action`) и загрузку артефакта;
   - при публикации — см. PS-13/PS-14.
2. Добавить `.github/dependabot.yml` (uv/pip, github-actions, docker) **или** Renovate config; сгруппировать обновления, лимит PR, авто-merge только patch для dev-зависимостей — если политика позволяет.
3. Убедиться, что workflow-экшены запинены на мажорные версии/коммиты согласно принятой политике, permissions минимальные (`contents: read`, для публикации — точечно).
4. Документировать процесс реакции на уязвимости (ссылка на `SECURITY.md` из PS-19), SLA по critical.

### Constraints

- Не добавлять секреты в workflow/логи; `GITHUB_TOKEN` с минимальными permissions.
- Не игнорировать уязвимости без указания причины и срока в конфиге/PR.
- Сканирование не должно требовать платных сервисов; использовать open-source actions/CLI.
- `trivy`/`syft` можно запускать в контейнерах, без установки в проект.

### References

- `.github/workflows/*.yml`, `Dockerfile`, `pyproject.toml`, `uv.lock`
- `CONTRIBUTING.md` (процесс PR)

### Acceptance Criteria

- На PR/push работают `pip-audit` и secret scan; на push/tag — сборка образа + `trivy` + SBOM artifact.
- При наличии уязвимости HIGH/CRITICAL job падает (или явно задокументирован allowlist с причиной).
- Dependabot/Renovate создаёт PR для обновлений.
- В отчётах нет секретов; permissions workflow минимальны.

### Forbidden patterns

- Не логировать токены/переменные окружения.
- Не добавлять `continue-on-error: true` на security-джобы.
- Не использовать неподдерживаемые/архивные actions.

### Suggested files

- `.github/workflows/security.yml` (или расширение `ci.yml`)
- `.github/dependabot.yml` / `renovate.json`
- `.gitleaks.toml` (если нужно)
- `SECURITY.md` (совместно с PS-19)

---

## PS-12 — Версионирование, лицензия, релиз-метаданные

> **Приоритет**: P1 | **Зависимости**: нет | **Артефакт**: единый источник версии, `CHANGELOG.md`, tag-based release

### Context

Версия продублирована: `pyproject.toml:3` (`version = "0.1.0"`) и `app/main.py:49` (`version="0.1.0"`). Лицензия противоречит: `LICENSE` — Apache License 2.0, README — Apache 2.0, а `pyproject.toml:7` — `license = { text = "MIT" }`. `release-on-push.yml` создаёт prerelease на каждый push в `main`, что не является нормальным semver-релизом. Нет CHANGELOG, метаданные пакета (authors/classifiers/urls) минимальны, `description` всё ещё «Hybrid search ... MVP backend».

### Goal

1. Единый источник версии:
   - хранить `__version__` в `app/__init__.py` (или `oriahs/_version.py` при PS-13) и использовать `hatch` dynamic version в `pyproject.toml` (`[tool.hatch.version] path = ...`);
   - заменить хардкод `version="0.1.0"` в `app/main.py` на `__version__`;
   - синхронизировать версию в тегах/CHANGELOG при релизе.
2. Исправить лицензию: привести `pyproject.toml` к фактической Apache-2.0 (SPDX `Apache-2.0`/совместимый с hatchling формат); `LICENSE`, README и `pyproject.toml` согласованы.
3. Метаданные: обновить `description` (убрать «MVP backend»), добавить `authors`/`maintainers`, `keywords`, `classifiers` (Python 3.11/3.12, License, Topic), `[project.urls]` (Homepage/Repository/Issues/Changelog).
4. Упорядочить релизы:
   - удалить/переписать `.github/workflows/release-on-push.yml`, создающий prerelease на каждый push; релиз создаётся по тегу `vX.Y.Z` (или через release-drafter + ручной тег);
   - сохранить/настроить `release-drafter` для черновиков, но не публиковать автоматически на каждый push;
   - tag-based workflow запускает сборку (PS-13), образ (PS-14) и публикацию только на тег `v*.*.*`;
   - добавить проверку, что тег совпадает с `project.version` (скрипт/шаг CI).
5. Создать `CHANGELOG.md` (Keep a Changelog) с текущей версией и шаблоном; зафиксировать правила semver.

### Constraints

- Не менять лицензионные заголовки исходников без юридической необходимости; главное — согласовать `LICENSE` + `pyproject` + README.
- Не публиковать пакеты/образы из PR; только из тегов доверенных веток/релизов.
- Не ломать `uv.lock`/сборку.
- `uv run alembic heads` и существующие миграции не трогать.

### References

- `pyproject.toml`, `app/main.py`, `LICENSE`, `README.md`, `CONTRIBUTING.md`
- `.github/workflows/release-on-push.yml`, `.github/workflows/release-drafter.yml`, `.github/release-drafter.yml`

### Acceptance Criteria

- Версия в `app/main.py`/`__version__`/собранном пакете/теге едина; тест проверяет равенство.
- `LICENSE`, README и `pyproject.toml` указывают одну лицензию (Apache-2.0).
- `CHANGELOG.md` создан; релиз не создаётся автоматически на каждый push.
- Метаданные пакета заполнены; `uv build` (после PS-13) проходит, версия артефакта соответствует тегу.
- Workflow публикации не запускается на PR/обычный push.

### Forbidden patterns

- Не оставлять два источника версии.
- Не публиковать prerelease на каждый push в `main`.
- Не менять лицензию на MIT только из-за `pyproject.toml` без согласования с `LICENSE`.

### Suggested files

- `pyproject.toml`, `app/__init__.py`
- `app/main.py`
- `CHANGELOG.md`
- `.github/workflows/release-on-push.yml` (удалить/переписать)
- `.github/workflows/release-drafter.yml`, `.github/release-drafter.yml`

---

## PS-13 — PyPI-пакет `oriahs` + публичный фасад

> **Приоритет**: P1 | **Зависимости**: PS-12 | **Артефакт**: wheel/sdist на PyPI, пакеты `app` и `oriahs`, extras, entry points

### Context

Проект — FastAPI-сервис, но его хотят поставлять как пакет PyPI. Сейчас `pyproject.toml` собирает только `app` (`[tool.hatch.build.targets.wheel] packages = ["app"]`), нет `py.typed`, публичного фасада, консольных entry points и CHANGELOG/метаданных. Тяжёлые зависимости (`torch`/`sentence-transformers`/`FlagEmbedding`, `scikit-learn`, `pyarrow`, `boto3`, `fasttext-wheel`) находятся в базовых зависимостях. `pytest-mock` ошибочно указан в runtime-зависимостях (`pyproject.toml:39`). Нет сборки/публикации на PyPI. Существующий пакет `app` и его импорты используются в коде и должны сохраниться.

### Goal

1. **Публичный фасад `oriahs`** (сохраняя `app` как внутренний/совместимый пакет):
   - пакет `oriahs/` с `__init__.py`: реэкспорт стабильного публичного API — `__version__`, `create_app`, `get_settings`, `AppConfig`, `SearchRequest`, `SearchResponse`, `IndexRequest`, `IndexResponse` (и при необходимости `AuthContext` после PS-01); `py.typed`;
   - `oriahs/__main__.py`/`oriahs/cli.py`: минимальные команды (`version`, `serve`), делегирующие в `app`/uvicorn; не ломать существующие `python -m app.eval`, `python -m app.migration`;
   - задокументировать публичный API (`docs/public_api.md`) и политику: `app.*` — внутренний API, может меняться; `oriahs.*` — публичный контракт.
2. **Сборка**:
   - `[tool.hatch.build.targets.wheel] packages = ["app", "oriahs"]`; включить package data (`py.typed`, необходимые файлы — `qdrant_collections.yaml`, eval-конфиги/миграции Alembic, если они нужны для работы `oriahs-api` из wheel); исключить тесты/`__pycache__`;
   - `py.typed` в `oriahs` и `app` (PEP 561), т.к. проект проходит strict mypy;
   - `console_scripts`: `oriahs-api` (запуск API), `oriahs-eval` (ночной eval), `oriahs-migrate` (CLI миграций), `oriahs-init-qdrant`, `oriahs-manage-api-keys`; точки входа через `oriahs.cli:main`/существующие модули.
3. **Зависимости/extras**:
   - перенести `pytest-mock` из runtime в `dependency-groups.dev` (`pyproject.toml:39`), обновить `uv.lock`;
   - организовать `optional-dependencies`: базовое ядро (fastapi, uvicorn, sqlalchemy, asyncpg, qdrant-client, redis, pydantic, structlog, ...) и extras: `embedding`/`rerank` (sentence-transformers, FlagEmbedding и нужные им torch-зависимости), `eval` (scikit-learn, pyarrow, boto3), `langid` (fasttext-wheel, cyrtranslit), `all` (объединение); `boto3`/`pyarrow` не обязательны для базового API; Dockerfile/`uv sync` должны явно ставить нужные extras (`--extra all` или конкретные) — проверить, что образ не потерял зависимости;
   - таблица extras в README.
4. **Публикация на PyPI**:
   - `.github/workflows/publish-pypi.yml` на тег `v*.*.*` (и `workflow_dispatch`): job build → `uv build`, `twine check`/`uv publish --check` (валидация метаданных), smoke-install wheel в чистом venv на 3.11/3.12 (импорт `oriahs`, `oriahs-api --help`, `oriahs-eval --help`), затем publish через PyPI Trusted Publishing (`id-token: write`, `pypa/gh-action-pypi-publish`, environment `pypi`), без долгоживущих токенов;
   - проверить доступность имени `oriahs` на PyPI; если занято — согласовать fallback-имя и обновить все ссылки (зафиксировать в отчёте).
5. Тесты:
   - `tests/unit/test_public_facade_test.py`: импорт публичных имён, `__version__` совпадает с package metadata (`importlib.metadata.version("oriahs")` в установленном wheel);
   - smoke: `uv build` + установка wheel в чистый venv + запуск entry point help;
   - CI job проверки сборки wheel на PR (без публикации).

### Constraints

- Не удалять/не ломать импорт `app.*`; `uv run uvicorn app.main:app` и текущие скрипты/документация продолжают работать.
- Тяжёлые ML-зависимости не обязательны для базовой установки, но Docker-образ остаётся полностью функциональным (проверить `uv sync --extra all --frozen` или эквивалент).
- `pytest-mock` и тестовые пакеты не попадают в runtime-зависимости.
- Не публиковать из PR; только по тегу/ручному доверенному workflow.
- Секреты публикации — OIDC Trusted Publishing, не в репозитории.

### References

- `pyproject.toml` (dependencies, dependency-groups, hatch build), `Dockerfile`
- `app/main.py`, `app/eval/__main__.py`, `app/migration/__main__.py`, `scripts/init_qdrant.py`, `scripts/manage_api_keys.py` (PS-01)
- `README.md` (Quick Start/stack), `CHANGELOG.md` (PS-12)

### Acceptance Criteria

- `uv build` создаёт sdist и wheel; в wheel присутствуют `app/`, `oriahs/`, `py.typed`; `twine check`/валидация метаданных зелёные.
- Установка wheel в чистый venv (без исходников) позволяет: `import oriahs`, получить `__version__`, вызвать `oriahs-api --help`, `oriahs-eval --help`; базовые импорты не тянут `torch`, если не выбран extra `embedding`/`all`.
- Docker-образ собирается и проходит smoke с выбранными extras.
- Workflow публикации на тег публикует пакет через Trusted Publishing и предварительно прогоняет wheel-smoke.
- `ruff`, `mypy`, unit/contract зелёные; добавлены тесты фасада.
- `pytest-mock` отсутствует в runtime-зависимостях (`uv.lock` обновлён).

### Forbidden patterns

- Не делать `packages = ["oriahs"]` без сохранения `app`, если на него завязаны импорты/CLI/тесты.
- Не публиковать пакет с неопределённой лицензией или версией, отличной от тега.
- Не тянуть ML-стек в базовую установку `pip install oriahs` без явного extra.
- Не коммитить PyPI-токены.

### Suggested files

- `oriahs/__init__.py`, `oriahs/__main__.py`, `oriahs/cli.py`, `oriahs/py.typed`
- `app/py.typed`
- `pyproject.toml`, `uv.lock`
- `.github/workflows/publish-pypi.yml`
- `docs/public_api.md`
- `tests/unit/test_public_facade_test.py`
- CI-шаг smoke установки wheel

---

## PS-14 — GitHub Packages: GHCR + GitHub Releases

> **Приоритет**: P1 | **Зависимости**: PS-12 | **Артефакт**: контейнер в `ghcr.io/<owner>/oriahs`, release assets, SBOM/provenance

### Context

Сейчас образ собирается только локально (`Dockerfile`, compose `APP_IMAGE=oriahs:dev`); нет публикации в GitHub Container Registry (GitHub Packages для контейнеров — GHCR), нет multi-arch, SBOM/provenance/подписи, нет wheel/sdist в GitHub Releases. Важно: GitHub Packages не предоставляет PyPI-совместимый реестр для Python — Python-пакет публикуется в PyPI (PS-13), а в GitHub Releases прикрепляются артефакты; «GitHub package» в данной архитектуре = GHCR-образ + Release assets.

### Goal

1. Создать `.github/workflows/publish-ghcr.yml`:
   - триггеры: тег `v*.*.*` (release), push в `main` (edge-тег), `workflow_dispatch`;
   - permissions: `contents: read`, `packages: write`, `attestations: write`, `id-token: write`;
   - login в `ghcr.io` через `GITHUB_TOKEN`; metadata через `docker/metadata-action` (semver, sha, latest только на релизном теге);
   - сборка/пуш `ghcr.io/<owner>/oriahs` (`docker/build-push-action`): linux/amd64 (обязательно), linux/arm64 — если сборка укладывается в таймаут (иначе задокументировать только amd64);
   - OCI labels (`org.opencontainers.image.source`, `revision`, `version`, `licenses=Apache-2.0`), build cache (`type=gha`), provenance (`mode=max`), SBOM attestation (`sbom: true`);
   - подпись cosign keyless (`cosign sign --yes`) — если политика репозитория допускает; иначе зафиксировать отказ в отчёте.
2. На теге опубликовать GitHub Release (или дополнить PS-12 release workflow) и прикрепить wheel, sdist, SHA256SUMS, SBOM; release notes из CHANGELOG. PyPI-публикация — PS-13, отдельно.
3. Обновить `docker-compose.yml`/`.env.example`/README: тег образа `ghcr.io/<owner>/oriahs:<version>` (не ломая дефолт `oriahs:dev` для локальной сборки; дать override); инструкции по видимости GHCR и `docker login ghcr.io`; пример проверки подписи/attestation (`gh attestation verify`).
4. CI проверка: на PR — сборка образа без пуша (или в рамках PS-11); публикация только на тег/ручной workflow.

### Constraints

- Не публиковать образы из PR и недоверенных веток.
- Не использовать personal access tokens, если достаточно `GITHUB_TOKEN`/OIDC; не печатать токены.
- Не ломать локальную сборку `docker compose` без GHCR-логина.
- Имя владельца/репозитория брать из `github.repository_owner`/`github.repository`.

### References

- `Dockerfile`, `docker-compose.yml`, `.env.example`, `README.md`
- `.github/workflows/release-drafter.yml` (интеграция с релизом)
- PS-11 (trivy/SBOM), PS-13 (wheel/sdist для release assets)

### Acceptance Criteria

- Workflow собирает и пушит образ в `ghcr.io/<owner>/oriahs` на тег; теги semver и `sha-...` присутствуют, `latest` — только на релизном теге.
- Образ содержит OCI labels, SBOM/provenance attestations; подпись cosign (или документированный отказ).
- На GitHub Release прикреплены wheel/sdist/SHA256SUMS/SBOM.
- `docker pull ghcr.io/<owner>/oriahs:<tag>` работает после публикации; локальный compose по умолчанию не требует GHCR.
- README содержит инструкции запуска из GHCR.

### Forbidden patterns

- Не публиковать `latest` с каждого push в main.
- Не хранить PAT/логин в открытом виде.
- Не смешивать PyPI-публикацию и GHCR в один workflow без независимых job'ов/прав.

### Suggested files

- `.github/workflows/publish-ghcr.yml`
- `.github/workflows/release-*.yml`
- `docker-compose.yml`, `.env.example`, `README.md`
- `Dockerfile` (labels/arg version при необходимости)

---

## PS-15 — Инсталляторы одним файлом: `install.py`, `install.sh`, `install.ps1`

> **Приоритет**: P1 | **Зависимости**: PS-13, PS-14 | **Артефакт**: три самодостаточных однофайловых инсталлятора с одинаковым поведением

### Context

Развёртывание требует клонирования репозитория, ручного `cp .env.example .env` и `./scripts/infra_up.sh`/`.ps1`. Нужен однофайловый инсталлятор, который скачивают и запускают без клонирования. Требуются три варианта с паритетным поведением: кросс-платформенный `install.py` (Python 3.11+, только stdlib), POSIX `install.sh` (bash/sh, `curl`, Docker Compose v2), Windows `install.ps1` (PowerShell 5.1+ / 7).

### Goal

1. Создать в корне репозитория `install.py`, `install.sh`, `install.ps1`. Каждый файл самодостаточен, скачивает release-артефакты выбранной версии с GitHub (compose-файл, `qdrant_collections.yaml`, checksums/SHA256SUMS), проверяет контрольные суммы, затем:
   - проверяет Docker + Docker Compose v2 и даёт понятную ошибку с инструкцией;
   - поддерживает флаги (единые имена/семантика с учётом конвенций платформ): `--version/-Version` (по умолчанию последний стабильный релиз), `--dir/-Dir` (по умолчанию `~/.oriahs`), `--api-port/-ApiPort` (по умолчанию 8000), `--non-interactive`, `--dry-run`/`-DryRun`, `--no-start`, `--image`, `--upgrade`;
   - генерирует `.env` со случайными секретами (Postgres/Redis/Qdrant/S3/MinIO, `PII_HASH_KEY`, admin/tenant API-ключ после PS-01) криптостойким генератором, ограничивает права доступа (`chmod 600`/ACL где возможно); повторный запуск не перезаписывает секреты существующего `.env` без явного флага;
   - скачивает/поднимает `ghcr.io/<owner>/oriahs:<version>` (или `--image`), запускает стек (`docker compose --profile app up -d`), ждёт `GET /health/ready` с таймаутом, выполняет миграции/инициализацию Qdrant, печатает URL, версию и сгенерированный admin-ключ **один раз** (без записи в логи);
   - при ошибке — ненулевой exit code и понятное сообщение; при `--dry-run` — только план действий без изменений на диске/сети (кроме чтения метаданных релиза).
2. Паритет `.py`/`.sh`/`.ps1`: одинаковые флаги, коды возврата, шаги; поведение описать в `docs/installer.md`.
3. Безопасность:
   - скачивание только по HTTPS с проверкой SHA-256 артефактов (checksums из GitHub Release; при версии `latest` — resolve через GitHub API с проверкой ожидаемого репозитория/тега);
   - не передавать секреты в командную строку/логи; не печатать `.env`;
   - не исполнять непроверенные remote-скрипты.
4. Тесты/CI:
   - синтаксис: `python -m py_compile install.py`/`ruff` (если применимо), `bash -n install.sh` + shellcheck, `pwsh -NoProfile -File install.ps1 -DryRun`;
   - CI job `installer-smoke`: `--dry-run` на ubuntu/windows/macos (python), `install.sh --dry-run` на ubuntu, `install.ps1 -DryRun` на windows; проверить одинаковый набор флагов/вывод;
   - при наличии docker в CI — опциональный end-to-end smoke на фиксированной версии с последующим `down -v`.

### Constraints

- `install.py` — только стандартная библиотека Python ≥3.11 (без pip-зависимостей; допустим вызов `docker` через subprocess); не требовать `uv`.
- `install.sh` — без jq/внешних утилит кроме стандартных (curl/wget, sha256sum/shasum, docker); учитывать Linux/macOS.
- `install.ps1` — совместимость с Windows PowerShell 5.1 и PowerShell 7; без внешних модулей.
- Не хардкодить `<owner>`/репозиторий — единая константа/флаг `--repo`/env, синхронизированная с релизом.
- Инсталлятор не запускает chaos/prod-режимы и не требует GPU для базового запуска (модели скачиваются при необходимости; том кэша HF).
- Не ломать существующие `scripts/infra_up.*`.

### References

- `scripts/infra_up.sh`, `scripts/infra_up.ps1`, `scripts/infra_down.*`, `scripts/init_qdrant.py`, `docker-compose.yml`, `.env.example`
- PS-01 (`scripts/manage_api_keys.py`/bootstrap admin key), PS-13 (release artifacts), PS-14 (GHCR tags/checksums)
- `AGENTS.md` (Windows/PowerShell notes), `README.md`

### Acceptance Criteria

- Все три файла в корне, самодостаточны, проходят синтаксические проверки/линтеры.
- Флаги и поведение синхронизированы; `--dry-run`/`-DryRun` на всех платформах работает без изменений системы и печатает план.
- Установка фиксированной версии на чистой машине (с Docker) поднимает стек, ждёт `/health/ready`, печатает URL и ключ один раз; повторный запуск идемпотентен (секреты не ротируются без `--upgrade`/флага).
- Проверка SHA-256 работает: подменённый артефакт отклоняется.
- CI smoke инсталляторов зелёный (dry-run Linux/Windows/macOS).
- `docs/installer.md` описывает установку, флаги, обновление и удаление.

### Forbidden patterns

- Не хардкодить секреты/пароли по умолчанию в генерируемом `.env`.
- Не скачивать и не исполнять артефакты без проверки контрольной суммы/источника.
- Не использовать сторонние Python-пакеты в `install.py` или `jq` в `install.sh`.
- Не оставлять пароль/ключ в истории shell или логах вывода.

### Suggested files

- `install.py`, `install.sh`, `install.ps1`
- `docs/installer.md`
- `.github/workflows/installer-smoke.yml` (или job в CI)
- `scripts/verify_release_checksums.sh` (опционально)

---

## PS-16 — Production-конфиг и настройки БД

> **Приоритет**: P0 | **Зависимости**: нет | **Артефакт**: pool/timeouts, запрет небезопасных дефолтов в prod

### Context

`app/db/session.py:41`: `create_async_engine(settings.postgres.dsn, echo=settings.debug)` — без настроек пула, таймаутов, `pool_pre_ping`, `pool_recycle`; `debug=True` по умолчанию (`app/config.py:413`) включает SQL echo. В `config.py` дефолтные креды (`postgres/postgres`, `minioadmin/minioadmin`), нет валидации окружения; `AppConfig.environment` — свободная строка. Клиенты Qdrant/Redis не имеют явных лимитов/таймаутов из конфига.

### Goal

1. Расширить `PostgresConfig`:
   - `pool_size` (10), `max_overflow` (20), `pool_timeout_seconds` (30), `pool_recycle_seconds` (1800), `pool_pre_ping` (True), `connect_timeout_seconds` (5), `command_timeout_seconds` (30), `statement_timeout_ms` (30000);
   - применять их в `app/db/session.py::create_engine()`: `create_async_engine(..., pool_size=..., max_overflow=..., pool_timeout=..., pool_recycle=..., pool_pre_ping=..., connect_args={"timeout": ..., "server_settings": {"statement_timeout": str(ms), "application_name": "oriahs"}})` (проверить совместимость asyncpg со всеми аргументами);
   - `echo=settings.debug and settings.environment != "prod"` (при `debug=True` в prod приложение не должно стартовать — см. ниже).
2. Qdrant/Redis: проверить `app/search/qdrant_client.py` и `app/db/redis_client.py`; вынести hardcoded timeouts/limits в `QdrantConfig` (`timeout_seconds`) и `RedisConfig` (`socket_timeout_seconds`, `socket_connect_timeout_seconds`, `health_check_interval_seconds`, `retry_on_timeout`), применить при создании клиентов.
3. Валидация production-конфига (`AppConfig` model_validator или startup-проверка):
   - `environment: Literal["dev","staging","prod"]` (по умолчанию `dev`);
   - при `environment == "prod"` запретить/отклонить: `debug=True`; дефолтные/пустые пароли Postgres/Redis; `minioadmin` в S3-кредах/`MIGRATION_*`/`SEARCH_EVENTS_*`; `auth_enabled=False` (PS-01); `hash_query_text=False` (PS-03); пустой `PII_HASH_KEY` при хешировании; пустой `QDRANT_API_KEY` при не-loopback `QDRANT_URL`; `cors_origins=["*"]`; опубликованные дефолтные Grafana/Prometheus пароли (в compose — см. `.env.example`);
   - сообщение об ошибке должно перечислять все проблемные поля (без печати самих секретов), приложение не стартует.
4. `.env.example`: пометить dev-only значения и предупреждения; добавить новые параметры (`*_POOL_SIZE`, `*_TIMEOUT`, `PII_HASH_KEY`, `CORS_ORIGINS`, `MAX_REQUEST_BODY_BYTES` и т.д.); `ENVIRONMENT=dev`, `DEBUG=false` в примере.
5. Тесты: `tests/unit/test_prod_config_test.py` — валидные dev/prod-конфиги; каждый запрещённый prod-кейс даёт `ValidationError` с именем поля; `create_engine` получает настроенные параметры пула/таймаутов (инспекция `engine.pool`/параметров).
6. Обновить `docker-compose.yml`/README: для prod-профиля явные секреты через env/секреты, не дефолтные.

### Constraints

- Никаких секретов в логах/сообщениях валидации.
- Не ломать dev `.env` и существующие тесты: dev-дефолты допустимы, prod — нет.
- Не хардкодить таймауты/размеры пула в коде вне `config.py`.
- Валидация должна срабатывать до открытия соединений/загрузки моделей (fail-fast).

### References

- `app/config.py`, `app/db/session.py`, `app/db/redis_client.py`, `app/search/qdrant_client.py`, `.env.example`, `docker-compose.yml`
- `tests/unit/test_critical_config_test.py`, `tests/unit/test_prod_config_test.py`
- `analitics/ARCHITECT.md` §17.2, §12.1

### Acceptance Criteria

- `PostgresConfig`/`QdrantConfig`/`RedisConfig` содержат параметры пула/таймаутов; `create_engine` применяет их; `echo=False` при `debug=False` и в prod всегда.
- В `prod` приложение не стартует при `debug=True`, дефолтных паролях, `auth_enabled=False`, `hash_query_text=False`, `minioadmin`, `cors_origins=["*"]`; ошибка перечисляет поля без значений секретов.
- В dev всё работает как раньше; существующие тесты зелёные.
- `.env.example` обновлён; README содержит prod-чеклист.
- Новые unit-тесты валидации зелёные; `ruff`, `mypy` чистые.

### Forbidden patterns

- Не логировать `dsn`/пароли при ошибках валидации.
- Не использовать `debug=True` по умолчанию.
- Не применять prod-валидацию к unit-тестам без явного `environment=dev`/monkeypatch.
- Не оставлять `postgres/postgres`/`minioadmin` как prod-дефолты.

### Suggested files

- `app/config.py`, `app/db/session.py`, `app/db/redis_client.py`, `app/search/qdrant_client.py`
- `.env.example`, `docker-compose.yml`, `README.md`
- `tests/unit/test_prod_config_test.py`

---

## PS-17 — Плановые maintenance-задачи в deployment

> **Приоритет**: P1 | **Зависимости**: PS-16 | **Артефакт**: scheduler-сервис, cron-задачи, advisory locks

### Context

Скрипты обслуживания существуют, но не запланированы в deployment: `scripts/run_partition_management.py` (создание daily-партиций, архивация старых в S3/Parquet, `DROP`), `scripts/expire_session_profiles.py`, `scripts/update_tenant_stats.py`, `scripts/seed_eval_corpus.py`, `scripts/run_nightly_eval.sh` / `python -m app.eval`. `docker-compose.yml` содержит one-shot сервисы (`migrate`, `init-qdrant`, `seed-eval`, `nightly-eval` под профилем `nightly`), но нет постоянного планировщика: всё запускается вручную. Без регулярных задач растут партиции `search_events`, истекают session-профили, не обновляется `tenant_search_stats` (Adaptive K), не выполняется nightly eval.

### Goal

1. Добавить планировщик в deployment:
   - `app/workers/scheduler.py` (или лёгкий контейнер cron/supercronic) и compose-сервис `scheduler` (профиль `app`/`ops` — выбрать и задокументировать), перезапуск `unless-stopped`;
   - расписания через `SchedulerConfig` (`app/config.py`): partition management daily (01:00 UTC), `expire_session_profiles` hourly/daily, `update_tenant_stats` daily, nightly eval daily (02:00 UTC, `EvalConfig.cron`), при необходимости очистка истёкших API-ключей/outbox;
   - каждая задача идемпотентна, перед выполнением берёт PostgreSQL advisory lock (`pg_try_advisory_lock`), чтобы исключить параллельный запуск при репликах/рестарте;
   - ошибки логируются/метрикуются, не убивают процесс планировщика; следующий запуск продолжает работать; graceful shutdown дожидается активной задачи.
2. Убедиться, что задачи не требуют ручного клонирования репозитория в контейнере: код доступен внутри образа (как у `reconciler`/`digest`), environment наследуется.
3. Интеграция с observability: метрики успехов/длительности/последнего успешного запуска (`scheduler_job_last_success_timestamp`, `scheduler_job_duration_seconds`, `scheduler_job_runs_total{job,status}` — без unbounded-меток); алерты на устаревший успех (PS-18).
4. Тесты:
   - unit: выбор due-задач по cron, advisory lock предотвращает дубль, ошибка одной задачи не роняет планировщик, graceful stop;
   - integration (по возможности): scheduler выполняет `create_daily_partition`/`update_tenant_stats` в тестовой БД, повторный запуск идемпотентен.
5. Документация: README/deploy-секция с расписаниями и ручным запуском; примеры для k8s CronJob (если позже) — в `docs`.

### Constraints

- Не использовать host cron/systemd как единственный способ; планировщик работает в контейнере/деплое.
- Не запускать тяжёлые maintenance-задачи на каждом запросе/в request path.
- Задачи должны быть безопасны при рестарте: advisory locks + идемпотентность.
- `run_partition_management.py` не удаляет партиции без успешной архивации (проверить порядок).
- Не включать `seed_eval_corpus` в prod-расписание.

### References

- `scripts/run_partition_management.py`, `scripts/expire_session_profiles.py`, `scripts/update_tenant_stats.py`, `scripts/run_nightly_eval.sh`, `scripts/seed_eval_corpus.py`
- `docker-compose.yml`, `app/config.py`, `app/observability/metrics.py`
- `alembic/versions/007_search_events_partitions.py`, `alembic/versions/012_tenant_search_stats.py`

### Acceptance Criteria

- В compose/деплое есть постоянный scheduler-сервис с заданными расписаниями; при старте стека задачи выполняются без ручного вмешательства.
- Advisory lock и идемпотентность подтверждены тестами; ошибка задачи не роняет процесс; логи/метрики отражают успех/провал.
- Partition management создаёт будущие партиции и архивирует/удаляет старые по retention; session-профили и tenant stats обновляются; nightly eval запускается по `EvalConfig.cron`.
- Unit/integration-тесты зелёные; `ruff`/`mypy` чистые; README обновлён.

### Forbidden patterns

- Не запускать миграции или seed-корпус как часть постоянного scheduler в prod.
- Не удалять партиции при ошибке архивации.
- Не полагаться на единственный инстанс без распределённой блокировки.
- Не добавлять сторонние тяжёлые scheduler-фреймворки без необходимости (достаточно asyncio/лёгкого cron-контейнера).

### Suggested files

- `app/workers/scheduler.py` (или `app/scheduler/`)
- `app/config.py` (`SchedulerConfig`)
- `docker-compose.yml`, `.env.example`, `README.md`
- `app/observability/metrics.py`
- `tests/unit/test_scheduler_test.py`, `tests/integration/test_scheduler_tasks_test.py`

---

## PS-18 — Observability: кардинальность метрик, алерты, PII

> **Приоритет**: P2 | **Зависимости**: PS-03 | **Артефакт**: refactor метрик, `monitoring/prometheus/alerts.yml`

### Context

Метрики в `app/observability/metrics.py` используют `tenant_id` как label (например, `profile_vector_updates_total.labels(tenant_id=...)`, `personalized_searches_total.labels(tenant_id=..., cold_start=...)`, `profile_vector_dimension.labels(tenant_id=...)`), что создаёт неограниченную кардинальность в Prometheus при росте числа тенантов. Нет alert rules (Prometheus/Grafana) на ключевые SLO/инциденты. Логи/трейсы могут содержать чувствительные поля (PS-03). `RequestIDMiddleware` принимает входящий request id без валидации длины/символов (проверить).

### Goal

1. Убрать unbounded-кардинальность:
   - удалить `tenant_id` из Prometheus labels в метриках персонализации/поиска; оставить агрегированные метрики с ограниченными labels (`cold_start`, `strategy`, `status`, `endpoint`, `model_name` при контролируемом наборе);
   - для пер-тенантной аналитики использовать `tenant_search_stats`/БД/логи с `tenant_id` (не метки Prometheus);
   - проверить остальные метрики на `request_id`, `user_id`, `query`, `doc_id`, `path` с параметрами — заменить на шаблонные route-метки.
   - если какой-то label нужен для отладки — allowlist/агрегация, задокументировать.
2. Валидация request id в `app/api/middleware/request_id.py`: принимать только безопасный charset/длину (например `[A-Za-z0-9._-]{1,64}`), иначе генерировать новый; не логировать сырой входящий заголовок без проверки (защита от log injection).
3. Alert rules (`monitoring/prometheus/alerts.yml`) + подключение в `docker-compose.yml`/`prometheus.yml`:
   - readiness failures/сервис недоступен (`up == 0` для api/postgres/qdrant/redis);
   - outbox pending/dead-letter рост, lag;
   - circuit breaker open / reranker degraded rate;
   - eval regression/падение nightly eval;
   - низкий cache hit rate (если целевой);
   - устаревшие scheduler jobs (PS-17);
   - 5xx rate/latency SLO p99.
   Прогнать `promtool check rules` (в CI — PS-11 или PS-20).
4. Проверить Grafana dashboards (`grafana/provisioning/`): запросы не фильтруют по удалённым `tenant_id`-меткам; при необходимости обновить 8 дашбордов и добавить панели новых метрик (scheduler, rate limit, chart).
5. Тесты: `tests/unit/test_metrics_test.py` — отсутствие `tenant_id` среди labels у публичных метрик; cardinality smoke (набор серий не растёт с числом tenant); тест `RequestIDMiddleware` на невалидный/слишком длинный id.
6. Документация: список метрик и label-политика в `docs/observability.md` (или существующем разделе README).

### Constraints

- Не удалять полезные бизнес-метрики — переводить на агрегированные/ограниченные labels.
- Не ломать существующие дашборды/скрейп Prometheus без обновления запросов.
- Алерты не должны быть шумными (for duration/threshold осмысленные, config через env/файл).
- Не добавлять secrets/PII в labels/логи.

### References

- `app/observability/metrics.py`, `app/api/middleware/request_id.py`, `app/services/personalization.py`, `app/search/orchestrator.py`
- `monitoring/prometheus/prometheus.yml`, `grafana/provisioning/`, `docker-compose.yml`
- `docs/schema_drift.md` (пример документации), README observability section

### Acceptance Criteria

- Ни одна публичная Prometheus-метрика не содержит unbounded `tenant_id`/`user_id`/`request_id`/`query` label; число серий не растёт при увеличении числа тенантов (тест).
- Невалидный/длинный входящий `X-Request-ID` игнорируется/заменяется; log injection невозможен (тест).
- `monitoring/prometheus/alerts.yml` существует, проходит `promtool check rules`, подключён к Prometheus; алерты покрывают readiness/outbox/circuit breaker/eval/scheduler/5xx.
- Дашборды не ссылаются на удалённые labels; README/obs docs обновлены.
- `ruff`/`mypy`/unit зелёные.

### Forbidden patterns

- Не использовать `tenant_id`/`user_id`/`request_id` в Prometheus labels.
- Не логировать сырой входящий заголовок request id без валидации.
- Не добавлять алерты без владельца/порога/описания.
- Не ломать `/metrics` контракт имен метрик без обновления документации/дашбордов (либо сохранить имена, убрав label).

### Suggested files

- `app/observability/metrics.py`, `app/api/middleware/request_id.py`
- `monitoring/prometheus/alerts.yml`, `monitoring/prometheus/prometheus.yml`
- `grafana/provisioning/dashboards/*.json`
- `tests/unit/test_metrics_test.py`, `tests/unit/test_request_id_test.py`
- `docs/observability.md` (или раздел README)

---

## PS-19 — Синхронизация документации и статусов

> **Приоритет**: P1 | **Зависимости**: PS-01..PS-18 | **Артефакт**: README, BACKLOG, SECURITY.md, честные статусы

### Context

Документация расходится с кодом и завышает статус:
- `README.md` заявляет «production-ready out of the box», бейдж `Status: Production-Ready`, перечисляет «chaos engineering weekly», «incremental facets», «cross-encoder rerank», «personalization» как готовые, при том что chaos-тесты сломаны, фасеты — заглушка, персонализация использовала random-векторы, PR CI не гоняет integration/e2e/chaos;
- `analitics/BACKLOG.md`: раздел Critical помечен `⏳ pending`, хотя многие C-компоненты реализованы (reranker, circuit breaker, pushdown, nightly eval и т.д.); PR-11 помечен `✅ done` при заглушке; матрица прогресса (§7) содержит нули;
- ссылки на новый документ должны быть в `AGENTS.md`, `README.md`, `CONTRIBUTING.md`.
- Нет `SECURITY.md` (политика раскрытия уязвимостей) и согласованного `CHANGELOG.md`.

### Goal

1. **README.md**:
   - ссылка на `analitics/PROD-STAGE-PROMPTS.md` и его статус в таблице документации;
   - статус-бейдж и формулировки привести к реальности: до закрытия PS-01..PS-20 — «Production Stage hardening in progress» (или аналогичный честный), фичи с оговорками (персонализация/фасеты/chaos) описать по факту; после закрытия этапа — «Production-Ready» только с подтверждением DoD PS-20;
   - обновить Quick Start ссылками на однофайловые инсталляторы (PS-15), GHCR (PS-14), PyPI (PS-13), extras (PS-13), требования безопасности/API-ключей (PS-01), retention/PII (PS-03), rate limit (PS-02).
2. **analitics/BACKLOG.md**:
   - добавить раздел «Production Stage (PS-01..PS-20)» с таблицей статусов, зависимостей и ссылками на этот документ;
   - привести статусы существующих задач в соответствие с фактами (после проверки кода/тестов): исправить некорректные `pending`/`done` (минимум Critical-раздел, PR-11/PR-13 и др. — только по фактическому evidence), обновить метрики §7;
   - не заявлять `done` без зелёных тестов/соответствующего CI.
3. **Новый документ `SECURITY.md`:** поддерживаемые версии, как сообщить об уязвимости (без публичного issue), SLA ответа, область действия (API, контейнер, пакет PyPI), ссылки на supply-chain (PS-11) и инсталляторы (PS-15).
4. **Другие документы:**
   - обновить `CONTRIBUTING.md` (новые проверки CI, ссылка на PROD-STAGE-PROMPTS, требования к security/тестам/релизу);
   - убедиться, что `AGENTS.md` docs map содержит `analitics/PROD-STAGE-PROMPTS.md`; обновить `analitics/README.md`/`docs/*` при наличии неактуальных описаний/ссылок;
   - `analitics/PROD-PROMPTS.md` и исторические промпты не переписывать (только при необходимости пометка о наличии Stage-документа).
5. Валидация ссылок: markdown-link check (или скрипт/CI-проверка) на отсутствие битых относительных ссылок в README/AGENTS/CONTRIBUTING/PROD-STAGE-PROMPTS.

### Constraints

- Не подгонять статусы «под зелёное»: evidence = тест/CI/код.
- Не удалять историческую информацию; исправлять явные несоответствия и помечать.
- Документы на русском/английском сохраняют сложившийся язык разделов.
- Не обещать функциональность, не покрытую тестами.

### References

- `README.md`, `AGENTS.md`, `CONTRIBUTING.md`, `analitics/BACKLOG.md`, `analitics/README.md`
- `LICENSE` (Apache 2.0), `docs/*`

### Acceptance Criteria

- README не содержит ложных заявлений о production-ready/chaos/facets/personalization; все ссылки ведут на существующие файлы; добавлены ссылки на PROD-STAGE-PROMPTS.
- `PROD-STAGE-PROMPTS.md` присутствует в docs map `AGENTS.md`, таблице `README.md` и `CONTRIBUTING.md`.
- `BACKLOG.md` имеет раздел PS-01..PS-20 со статусами; исправлены противоречивые статусы (Critical, PR-11 и т.п.) с обоснованием в отчёте.
- `SECURITY.md` и `CHANGELOG.md` созданы и связаны из README/CONTRIBUTING.
- Проверка ссылок зелёная.

### Forbidden patterns

- Не отмечать `done` без прогона тестов/CI.
- Не оставлять бейдж/фразу «production-ready» при открытых P0.
- Не переписывать исторические промпты без причины.
- Не удалять упоминания будущих/выключенных функций, а помечать статус.

### Suggested files

- `README.md`, `AGENTS.md`, `CONTRIBUTING.md`
- `analitics/BACKLOG.md`, `analitics/README.md`
- `SECURITY.md`, `CHANGELOG.md`
- `scripts/check_markdown_links.py` (опционально)

---

## PS-20 — Stage DoD и регрессионный gate

> **Приоритет**: P1 | **Зависимости**: PS-01..PS-19 | **Артефакт**: `scripts/run_dod_check_stage.sh` + `.ps1`, CI workflow

### Context

Существуют `scripts/run_dod_check.sh`, `scripts/run_dod_check_critical.sh`, `scripts/run_dod_check_prod.sh`, но нет единого stage-gate, который покрывает все новые требования: безопасность/tenant isolation, реальные персонализацию/GDPR, работающие chaos/e2e, интеграцию в CI, сборку пакета/образа, инсталляторы. Нужен воспроизводимый скрипт приёмки этапа и CI-джоба для него.

### Goal

1. Создать `scripts/run_dod_check_stage.sh` (bash) и `scripts/run_dod_check_stage.ps1` (Windows parity) со стадиями и понятным summary:
   - `lint`: `uv run ruff check app/ tests/ scripts/`, `uv run ruff format --check app/ tests/ scripts/`;
   - `typecheck`: `uv run mypy app/`;
   - `unit`: `uv run pytest tests/unit/ tests/test_smoke.py -m "not slow"`;
   - `contract`: `uv run pytest tests/contract/`;
   - `integration`: быстрый (`-o addopts="" -m "not slow"`) по умолчанию; `--full` — все integration-тесты (включая slow);
   - `e2e`/`chaos`: только при `--full`/`--e2e`/`--chaos` и наличии поднятого/разрешённого non-prod стека; при отсутствии — явный skip с предупреждением (не тихий успех) и ненулевой код в `--full`;
   - `migration`: `uv run alembic upgrade head`, `downgrade -1`, `upgrade head` (на тестовой БД; идемпотентность);
   - `build`: `uv build` + проверка wheel/sdist (PS-13), `docker build` smoke (если docker доступен; иначе warning/skip по флагу);
   - `installer`: `python install.py --dry-run`, `bash -n install.sh`, `pwsh -File install.ps1 -DryRun` (если соответствующая платформа доступна);
   - `docs`: проверка ссылок/наличия обязательных файлов (PS-19);
   - флаги `--full`, `--skip-docker`, `--json`/`--report <path>`; ненулевой exit code при любом провале; итоговая таблица passed/failed/skipped.
2. CI: `.github/workflows/stage-dod.yml` (schedule + `workflow_dispatch`, при желании обязательный check на PR с быстрыми стадиями) запускает быстрый stage-gate; ночной — `--full` (совместно с PS-10). Загрузить отчёты.
3. Проверить, что существующие `run_dod_check*.sh` не конфликтуют; при необходимости вызвать их из stage-скрипта/указать в README.
4. **Stage Exit Criteria чек-лист** (продублировать в этом документе и в отчёте PS-20):
   - [ ] PS-01: auth/authz и tenant isolation внедрены, тесты 401/403/404/изоляции зелёные.
   - [ ] PS-02: CORS/rate limit/security headers/request size/error handler работают; `debug=False` по умолчанию.
   - [ ] PS-03: PII-хеширование включено по умолчанию, redaction логов/трейсов, retention подтверждён.
   - [ ] PS-04/PS-05: персонализация на реальных эмбеддингах, фоновый воркер надёжен, нет random/fire-and-forget.
   - [ ] PS-06: GDPR export/delete реальные, tenant boundary, тесты.
   - [ ] PS-07: фасеты реализованы или флаг выключен/stub удалён; BACKLOG честный.
   - [ ] PS-08/PS-10: chaos/e2e собираются и реально выполняются в nightly/weekly CI.
   - [ ] PS-09/PS-11: PR CI включает integration + coverage gate + матрицу Python; supply-chain проверки зелёные.
   - [ ] PS-12: единая версия/лицензия/CHANGELOG, tag-based релиз; нет авто-пререлиза на каждый push.
   - [ ] PS-13/PS-14: wheel/sdist собираются и проходят clean-venv smoke; пакет опубликован/готов к PyPI; образ в GHCR с SBOM/provenance (подпись или зафиксированный отказ); release assets на месте.
   - [ ] PS-15: три однофайловых инсталлятора с паритетом, dry-run в CI, реальная установка проверена.
   - [ ] PS-16/PS-17: prod-валидация конфига, пул/таймауты БД, scheduler-задачи работают в деплое.
   - [ ] PS-18/PS-19: метрики без unbounded-кардинальности, алерты, документация/статусы синхронизированы, SECURITY.md есть.
   - [ ] PS-20: скрипт/gate зелёный на `--full`; существующие тесты (unit/contract/integration) не регрессировали.

### Constraints

- Скрипт не должен «зеленить» при отсутствии Docker/стека в `--full`; простое пропускание тестов в полном режиме — ошибка.
- Не хранить секреты/отчёты в репозитории; временные файлы — в temp/`reports/` (в `.gitignore`).
- Windows-паритет обеспечивается `.ps1`; следовать `AGENTS.md` Windows-заметкам.
- Не дублировать логику существующих DoD-скриптов без причины — переиспользовать/делегировать.

### References

- `scripts/run_dod_check*.sh`, `scripts/run_dod_check.ps1`, `.github/workflows/ci.yml`, `.github/workflows/nightly.yml`
- `pyproject.toml`, `AGENTS.md` (команды проверок), все предыдущие PS-*

### Acceptance Criteria

- `bash scripts/run_dod_check_stage.sh` и `.\scripts\run_dod_check_stage.ps1` выполняются, печатают summary и возвращают корректный код.
- В CI есть workflow stage-gate (schedule + dispatch; быстрые стадии на PR — если включено), артефакты отчётов загружаются.
- `--full` на поднятом стеке проходит все стадии, включая integration/e2e/chaos/migration/build/installer-dry-run; отсутствие инфраструктуры в `--full` даёт провал.
- Все чекбоксы Stage Exit Criteria закрыты с evidence (тесты/CI/ссылки) в отчёте PS-20.
- Документация обновлена (PS-19), ссылки на gate добавлены в README/AGENTS/CONTRIBUTING.

### Forbidden patterns

- Не маскировать пропуск тестов зелёным статусом в полном режиме.
- Не хардкодить пути/порты вне `config.py`/переменных окружения.
- Не запускать stage-gate против prod/боевых секретов.
- Не удалять существующие DoD-скрипты.

### Suggested files

- `scripts/run_dod_check_stage.sh`
- `scripts/run_dod_check_stage.ps1`
- `.github/workflows/stage-dod.yml`
- `reports/` (gitignored)
- `README.md`, `AGENTS.md`

---

## 2. Матрица трассировки аудита → промпты

| Находка аудита | Где в коде/конфиге | Промпт |
|---|---|---|
| Нет аутентификации/авторизации, `tenant_id` из тела запроса, открытые `/users` и `/experiments` | `app/api/schemas.py:39,99,265`, `app/api/routes/*` | PS-01 |
| Нет CORS, rate limiting, security headers, request size limit | `app/main.py`, `app/config.py` | PS-02 |
| Утечка `exc` клиенту в ответах | `app/api/routes/search.py:110,199` | PS-02 |
| `debug=True` по умолчанию, SQL echo | `app/config.py:413`, `app/db/session.py:41` | PS-02, PS-16 |
| Сырые поисковые запросы в `search_events` (PII) | `app/config.py:272` (`hash_query_text=False`) | PS-03 |
| Случайные векторы профиля | `app/services/personalization.py:134,147,402,413` | PS-04 |
| Fire-and-forget `asyncio.create_task` с request-scoped сессией | `app/api/routes/search.py:157-190` | PS-05 |
| GDPR-роуты — заглушки, `user_id` как `tenant_id` | `app/api/routes/users.py:44,74-82` | PS-06 |
| Инкрементальные фасеты — `NotImplementedError` при включённом флаге; PR-11 `done` в BACKLOG | `app/search/facets_incremental.py:19`, `app/config.py:396`, `analitics/BACKLOG.md` | PS-07 |
| Chaos-тесты и раннер падают на импорте | `tests/chaos/conftest.py:20`, `scripts/run_chaos_weekly.py:23` | PS-08 |
| PR CI: только lint/mypy/unit/contract; нет coverage gate/матрицы Python | `.github/workflows/ci.yml`, `pyproject.toml` | PS-09 |
| Integration только в nightly; e2e и chaos не запускаются нигде | `.github/workflows/critical-dod.yml`, `tests/e2e/*`, `tests/chaos/*` | PS-10 |
| Нет pip-audit/trivy/SBOM/secret scan/Dependabot | `.github/` | PS-11 |
| Дубль версии, лицензия MIT vs Apache, авто-пререлиз на каждый push, нет CHANGELOG | `pyproject.toml:3,7`, `app/main.py:49`, `LICENSE`, `.github/workflows/release-on-push.yml` | PS-12 |
| Нет сборки/публикации PyPI, фасада, `py.typed`, extras; `pytest-mock` в runtime | `pyproject.toml:8-40` | PS-13 |
| Нет публикации в GitHub Packages/GHCR, release assets, SBOM/provenance | `Dockerfile`, `docker-compose.yml`, `.github/workflows/` | PS-14 |
| Нет однофайловых инсталляторов | `scripts/infra_up.*` | PS-15 |
| БД без настроек пула/таймаутов; дефолтные секреты; нет prod-валидации | `app/db/session.py:41`, `app/config.py`, `.env.example` | PS-16 |
| Maintenance-скрипты не запланированы в deployment | `scripts/run_partition_management.py`, `expire_session_profiles.py`, `update_tenant_stats.py`, `run_nightly_eval.sh` | PS-17 |
| Unbounded `tenant_id`-labels в Prometheus, нет алертов, request id не валидируется | `app/observability/metrics.py`, `app/api/middleware/request_id.py`, `monitoring/` | PS-18 |
| README/BACKLOG/BACKLOG-статусы расходятся с кодом, нет SECURITY.md | `README.md`, `analitics/BACKLOG.md`, `AGENTS.md` | PS-19 |
| Нет единого stage-gate | `scripts/run_dod_check*.sh` | PS-20 |

---

## 3. Stage Exit Criteria (сводно)

Production Stage считается закрытым, когда одновременно выполнено:

- [ ] все **P0** промпты закрыты: PS-01, PS-02, PS-03, PS-04, PS-05, PS-06, PS-09, PS-16;
- [ ] все **P1** промпты закрыты: PS-07, PS-08, PS-10, PS-11, PS-12, PS-13, PS-14, PS-15, PS-17, PS-19, PS-20;
- [ ] **P2** PS-18 закрыт (или явно вынесен в отдельную утверждённую задачу с алертами-заглушками, без блокировки релиза — но для «production» рекомендуется закрыть);
- [ ] `scripts/run_dod_check_stage.sh --full` и `.ps1` зелёные на поднятом стеке;
- [ ] PR CI: lint, mypy, unit (3.11+3.12), contract, integration fast, coverage gate — зелёные;
- [ ] nightly CI: full integration, e2e, nightly eval — зелёные; weekly chaos — зелёный;
- [ ] supply-chain: pip-audit, secret scan, trivy, SBOM — зелёные;
- [ ] PyPI-пакет собирается/проходит clean-venv smoke; GHCR-образ публикуется с тегами/semver; GitHub Release содержит wheel/sdist/checksums/SBOM;
- [ ] три инсталлятора (`install.py`, `install.sh`, `install.ps1`) прошли dry-run CI и минимум один реальный smoke-запуск на чистой машине;
- [ ] в `app/` и включённых путях нет заглушек/placeholder (`random`-векторы, `NotImplementedError`, TODO в рабочих роутах);
- [ ] README/BACKLOG/AGENTS/CONTRIBUTING/docs отражают фактическое состояние; `SECURITY.md` и `CHANGELOG.md` добавлены;
- [ ] существующие unit/contract тесты не регрессировали; миграции применяются/откатываются идемпотентно.

> После выполнения всех пунктов можно снимать оговорку «hardening in progress» в README и присваивать статус Production-Ready, ссылаясь на отчёт PS-20.

