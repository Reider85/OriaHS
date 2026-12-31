# Stage DoD и регрессионный gate (PS-20)

**Артефакт PS-20:** единый воспроизводимый gate приёмки Production Stage. Нормативная спецификация — [PROD-STAGE-PROMPTS.md §PS-20](../analitics/PROD-STAGE-PROMPTS.md), статусы — [BACKLOG.md §8.5](../analitics/BACKLOG.md).

## Запуск

```bash
# Быстрый gate (без Docker и поднятого стека: Docker-зависимые стадии -> явный SKIP)
bash scripts/run_dod_check_stage.sh
bash scripts/run_dod_check_stage.sh --skip-docker --json --report reports/stage-dod-fast.json

# Полный gate (требуется Docker и поднятый non-prod стек)
./scripts/infra_up.sh --seed-eval
bash scripts/run_dod_check_stage.sh --full --report reports/stage-dod-full.json

# Выборочное включение тяжёлых стадий
bash scripts/run_dod_check_stage.sh --e2e
bash scripts/run_dod_check_stage.sh --chaos
```

Windows-паритет:

```powershell
.\scripts\infra_up.ps1 --seed-eval
.\scripts\run_dod_check_stage.ps1 --full --report reports\stage-dod-full.json
```

Обе обёртки делегируют в `scripts/stage_dod_gate.py` (stdlib-only), поэтому стадии, флаги, таблица summary и JSON-формат идентичны на POSIX и Windows. Требуется `uv` в `PATH` (или `.venv` с установленными зависимостями).

| Флаг | Эффект |
|---|---|
| `--full` | Все стадии, включая slow integration, e2e, chaos, migration, Docker build; отсутствие Docker/стека — **провал**, а не skip |
| `--e2e`, `--chaos` | Включить соответствующую стадию в быстром режиме (всё равно требует готовый non-prod стек) |
| `--skip-docker` | Явно пропустить Docker-зависимые стадии (несовместимо с `--full`) |
| `--json` | Печать machine-readable сводки в stdout; ход выполнения пишется в stderr |
| `--report <path>` | Записать JSON-отчёт в файл |

Коды возврата: `0` — только `passed`/`skipped`, `1` — есть `failed`, `2` — ошибка аргументов/окружения.

### Защита от ложного зелёного
- Перед началом проверяется `ENVIRONMENT` / `CHAOS_ENVIRONMENT`: значение `prod`/`production` (env или `.env`) немедленно прерывает gate.
- В `--full` пропуск из-за отсутствия Docker, compose-стека или API readiness считается `FAILED`.
- Для `unit`, `contract`, `integration`, `e2e`, `chaos` дополнительно вызывается `scripts/ci_junit_gate.py`: пустой/деселектированный прогон не проходит.
- `--full --skip-docker` reject-ится на этапе разбора аргументов.

## Стадии

| Стадия | Что проверяет | Инфраструктура |
|---|---|---|
| `env` | non-prod guard (`ENVIRONMENT`, `CHAOS_ENVIRONMENT`) | — |
| `lint` | `ruff check` + `ruff format --check` (`app/ oriahs/ tests/ scripts/ install.py`) | — |
| `typecheck` | `mypy app/ oriahs/` (strict) | — |
| `unit` | `pytest tests/unit/ tests/test_smoke.py -m "not slow"` + JUnit gate | — |
| `contract` | `pytest tests/contract/` + JUnit gate | — |
| `integration` | fast (`-o addopts="" -m "not slow"`) по умолчанию; под `--full` — весь каталог | Docker (testcontainers) |
| `e2e` | `pytest tests/e2e/ -o addopts=""` + JUnit gate; только `--full`/`--e2e` | non-prod compose-стек + API `/health/ready` |
| `chaos` | `scripts/run_chaos_weekly.py` + JUnit gate; только `--full`/`--chaos` | non-prod compose-стек + API `/health/ready` |
| `migration` | эфемерный `pgvector/pgvector:pg16`: `alembic upgrade head` → `downgrade -1` → `upgrade head` | Docker |
| `build` | `uv build` + проверка wheel/sdist (версия, `app/`, `oriahs/`, package data PS-13) | — |
| `docker-build` | `docker build -q -t oriahs-stage-dod:local .` | Docker |
| `installer` | `installer_smoke_check.py --expect py`, `bash -n install.sh`, парсер `install.ps1` | доступные платформы |
| `docs` | обязательные файлы + `scripts/check_markdown_links.py` | — |

Адрес стека для `e2e`/`chaos` берётся из `STAGE_API_BASE_URL` / `CHAOS_API_BASE_URL` / `API_PORT` (при отсутствии — значение `ChaosConfig.api_base_url`), образ миграционной БД — из `STAGE_MIGRATION_IMAGE`. Порты и секреты не захардкожены; логи и отчёты пишутся в `reports/stage-dod/<timestamp>/` (каталог `reports/` добавлен в `.gitignore`).

## CI

[`.github/workflows/stage-dod.yml`](../.github/workflows/stage-dod.yml):
- `stage-fast`: обязательный быстрый gate на PR (`schedule`/`workflow_dispatch` тоже запускают его без `full`);
- `stage-full`: ночной (`0 3 * * *`) и ручной (`workflow_dispatch`, `full: true`) полный gate — поднимает одноразовый non-prod стек через `scripts/infra_up.sh --seed-eval`, вызывает `--full`, собирает docker-логи и всегда останавливает стек;
- `stage-windows`: ручной прогон `.\scripts\run_dod_check_stage.ps1 --skip-docker` для проверки Windows-паритета.

Отчёты (`reports/stage-dod-fast.json`, `reports/stage-dod-full.json`, JUnit, логи стадий) загружаются артефактами. Полный gate дополняет [nightly.yml](../.github/workflows/nightly.yml) (PS-10), а не заменяет его.

### Совместимость с легаси-скриптами
`scripts/run_dod_check.sh` (P-17), `run_dod_check_critical.sh` (C-14), `run_dod_check_prod.sh`, `run_dod_check.ps1` сохраняются без удаления, но не вызываются из stage-gate: они проверяют исторические DoD/NFR-сценарии с устаревшими контрактами запросов. Авторитетный gate этапа — `run_dod_check_stage.sh/.ps1`.

## Stage Exit Criteria (чек-лист PS-20)

Дублирует [PROD-STAGE-PROMPTS.md §PS-20](../analitics/PROD-STAGE-PROMPTS.md). Статус `✅` означает наличие кода и подтверждающих юнит/CI-проверок; финальная формальная приёмка — зелёный `--full` в CI.

- [x] **PS-01**: auth/authz и tenant isolation (`app/api/auth.py`, миграция `013_tenant_api_keys.py`, `scripts/manage_api_keys.py`); тесты 401/403/404/изоляции.
- [x] **PS-02**: CORS/rate limit/security headers/request size/error handlers, `debug=False` по умолчанию (`app/api/middleware/security.py`, `app/api/errors.py`).
- [x] **PS-03**: keyed-hash запросов по умолчанию, redaction логов/трейсов, retention (`app/utils/pii.py`, `tests/unit/test_pii_test.py`).
- [x] **PS-04/PS-05**: персонализация на реальных эмбеддингах, `app/services/profile_worker.py` (Redis Streams) вместо random/fire-and-forget.
- [x] **PS-06**: реальные GDPR export/delete в `users` с tenant boundary.
- [x] **PS-07**: фасеты/behaviour честно отражены в коде и [`BACKLOG.md`](../analitics/BACKLOG.md).
- [x] **PS-08/PS-10**: chaos/e2e собираются и выполняются в [nightly.yml](../.github/workflows/nightly.yml).
- [x] **PS-09/PS-11**: PR CI (`ci.yml`) с integration + coverage gate + матрицей Python; supply-chain (`security.yml`).
- [x] **PS-12**: единый `__version__`, `LICENSE`/`CHANGELOG.md`, tag-based release.
- [x] **PS-13/PS-14**: wheel/sdist + clean-venv smoke (`publish-pypi.yml`), GHCR + SBOM/provenance (`publish-ghcr.yml`), release assets.
- [x] **PS-15**: три однофайловых инсталлятора, dry-run в [`installer-smoke.yml`](../.github/workflows/installer-smoke.yml).
- [x] **PS-16/PS-17**: prod-валидация конфига и пулы/таймауты, `app/workers/scheduler.py` в деплое.
- [x] **PS-18/PS-19**: bounded metric labels, [alerts.yml](../monitoring/prometheus/alerts.yml), [observability.md](./observability.md), [`SECURITY.md`](../SECURITY.md), синхронизация статусов и ссылок.
- [ ] **PS-20**: `run_dod_check_stage.sh --full` зелёный на поднятом стеке в CI; все unit/contract/integration без регрессий; после зелёного прогона перевести бейдж README и статусы фаз в `done`.
