# GITHUB.md — Стратегия GitHub для OriaHS

> Цель проекта: **почаще мелькать в GitHub Trending и набирать звёзды на пушах**, параллельно перенести тяжесть прогона тестов с локальной машины на бесплатные ресурсы GitHub Actions.
>
> Этот файл — набор готовых промптов. Скопируй любой промпт целиком (от `--- ПРОПТ N` до следующего `---`) и вставь в opencode / Claude / Copilot Chat. Каждый промпт самодостаточен: содержит цель, контекст, точные пути файлов и референсный YAML/код, который ассистент должен адаптировать под существующий код OriaHS.

---

## 0. Краткая диагностика (что есть сейчас)

| Параметр | Значение |
|---|---|
| Репозиторий | https://github.com/Reider85/OriaHS |
| Звёзды | 1 |
| Релизы | 0 |
| Теги | 0 |
| Workflow-файлов | 1 (`critical-dod.yml`) |
| Запусков CI | 56, **все failed** |
| Время падения большинства | 4–7 секунд (отказ на уровне setup-action) |
| Коммитов | 74 (все от 2026-11-01) |
| Discussions | выключены |
| Topics | не заданы |
| Social preview | нет |
| Бейдж CI в README | нет |
| Dependabot | нет |
| Pages | нет |

**Видимость проекта в GitHub Trending сейчас нулевая**, потому что:

- нет свежих коммитов в последние дни (последний пуш — 1 ноября, сегодня 8 ноября);
- нет релизов → нет уведомлений «в watch-listах» подписчиков;
- нет звёзд → нет социального сигнала;
- красный CI без бейджа в README → любой заходящий видит «всё сломано» и уходит;
- нет topics → проект не находится ни в одной из подборок GitHub Explore.

---

## 1. Почему CI всегда failed (точные причины)

Один workflow-файл: `.github/workflows/critical-dod.yml`. 56 запусков подряд — failed. Разбор построчно:

### 1.1. Отключённые actions (главная причина 4-секундных падений)

| В файле | Проблема | Когда стало фатальным |
|---|---|---|
| `actions/upload-artifact@v3` | **Жёстко отключён GitHub** (v1–v3 остановлены 10 января 2025) | С 10.01.2025 |
| `actions/cache@v3` | Deprecation warning, скоро отключение (Node 16) | Уже deprecated |
| `actions/setup-python@v4` | Outdated, v5 актуальна | Deprecated |
| `actions/github-script@v6` | Outdated, v7 актуальна (Node 16) | Deprecated |

Шаг `Upload test results` имеет `if: always()` → запускается ВСЕГДА, даже после падения предыдущих шагов. Как только он доходит до `upload-artifact@v3` — мгновенный `failure`. Этим объясняются 4–7-секундные падения: джоб даже не доходит до apt-install.

### 1.2. Логическая ошибка в шаге «Wait for infrastructure»

```python
services = [
    ('http://localhost:8081', 'Qdrant'),     # порт неправильный — Qdrant HTTP на 6333
    ('http://localhost:6379', 'Redis'),      # Redis НЕ говорит по HTTP
    ('http://localhost:5432', 'PostgreSQL'), # PG НЕ говорит по HTTP + порт 5433 в .env
]
...
response = requests.get(url, timeout=5)
if response.status_code == 200: ...
```

`requests.get` на Redis/PostgreSQL поднимает `ConnectionError`, ловится голым `except:`, цикл крутится 30 раз по 1 секунде, затем `else: exit(1)`. **Этот шаг обречён упасть всегда**, даже если инфра жива.

### 1.3. Лишняя и вредная установка Docker через apt

```yaml
- name: Install system dependencies
  run: |
    sudo apt-get update
    sudo apt-get install -y docker.io docker-compose
```

На `ubuntu-latest` runner Docker **уже предустановлен**. Установка `docker.io` через apt конфликтует с системным Docker-in-Docker, а `docker-compose` (v1, через pip) не используется — `infra_up.sh` вызывает `docker compose` (v2, плагин). Этот шаг либо падает, либо ломает Docker.

### 1.4. Поднимает весь стек на каждый пуш

`./scripts/infra_up.sh --no-app` поднимает Postgres+Qdrant+Redis+Prometheus+Grafana и запускает миграции + инициализацию Qdrant. Дополнительно `uv sync` тянет `sentence-transformers`, `FlagEmbedding`, `torch` — это 3–5 ГБ загрузки и 5–10 минут инсталляции. На бесплатном тарифе это сжигает минуты впустую.

### 1.5. mypy strict на всём `app/` без исключений

```toml
[tool.mypy]
strict = true
```

В коде 30+ модулей, плюс `ignore_missing_imports` для 7 библиотек. Строгий mypy на крупном кодовой базе без фокусных исключений почти гарантированно даёт десятки ошибок типизации → `mypy app/` падает.

### 1.6. Интеграционные и хаос-тесты без изоляции

```yaml
- run: uv run pytest tests/integration/ -v
- run: uv run pytest tests/chaos/ -m chaos -v
- run: uv run python scripts/run_chaos_weekly.py
```

Эти тесты требуют живой Postgres+Qdrant+Redis, загруженных эмбеддингов (bge-m3, 2.3 ГБ) и прав на `docker kill`. Без прогрева и без mock-эмбеддингов они либо падают по таймауту, либо зависают.

### 1.7. Нет `timeout-minutes`

У job нет общего таймаута. По умолчанию GitHub даёт 6 часов. Любой зависший шаг будет висеть часами, сжигая минуты.

### 1.8. Один монолитный job

Все шаги в одном job — нет параллелизма, нет частичных сигналов. Если упал mypy — ты не узнаешь, прошли ли unit-тесты.

### 1.9. Нет `concurrency` и `permissions`

Каждый пуш в main гоняет CI заново, даже если предыдущий ещё бежит. Нет `permissions: contents: read` — нет принципа наименьших привилегий.

---

## 2. Что даст починка + что дать могут тесты через CI

### Что даст починка CI

1. **Зелёный бейдж в README** → первый визуальный сигнал «проект жив и здоров» для заходящих. Это **самый сильный** момент для звёзд: красный бейдж отталкивает даже заинтересованных.
2. **Быстрая обратная связь** в PR: lint за 30 c, typecheck за 1–2 мин, unit-тесты за 1–2 мин — параллельно, а не 10+ минут последовательно.
3. **Экономия своих ресурсов**: вместо локального Docker-стека (8+ ГБ образов, 4 ГБ RAM, CPU на прогон) — бесплатные минуты GitHub. Для публичного репозитория минуты **бесплатны и безлимитны**.
4. **Аннотации в PR**: `pytest-github-actions-annotate-failures` подсвечивает упавшие тесты прямо в diff.
5. **Coverage-бейдж**: trust-сигнал для звёзд.

### Какие тесты имеет смысл гонять в GitHub CI и почему

| Тип теста | Где в OriaHS | Запускать в CI? | Почему |
|---|---|---|---|
| **Линт (ruff check)** | `app/ tests/ scripts/` | ✅ Всегда, каждый пуш/PR | 30 секунд, ловит 80% ошибок, бесплатно |
| **Форматирование (ruff format --check)** | тот же | ✅ Всегда | 10 секунд, единый стиль = чистый diff в PR |
| **Type-check (mypy)** | `app/` | ✅ Всегда, но с `--no-error-summary` и фокусными `per-module` overrides | Ловит баги типов до рантайма. Сейчас strict на всём — надо ослабить на тестах и внешних либах |
| **Unit-тесты** | `tests/unit/` (30+ файлов) | ✅ Всегда | Не требуют Docker (используют fakeredis, mocks). 1–2 минуты |
| **Contract-тесты** | `tests/contract/` | ✅ Всегда | schema drift — 30 секунд, без инфры |
| **Smoke-тесты** | `tests/test_smoke.py` | ✅ Всегда | Импорты + базовая инициализация |
| **Coverage** | — | ✅ Всегда (`pytest-cov` + Codecov) | Бейдж доверия для звёзд |
| **Security: bandit** | — | ✅ На PR + еженедельно | Ловит SQL-injection, unsafe deserialization |
| **Security: pip-audit** | — | ✅ На PR + по расписанию | Уязвимости зависимостей |
| **CodeQL** | — | ✅ На PR + еженедельно | GitHub-native, бесплатно, даёт бейдж «Security policy» |
| **Integration** | `tests/integration/` | ⚠️ Только на PR в main + по тегу, через `services:` контейнеры | Нужно: PG+Qdrant+Redis. bge-m3 мокать (RERANKER_MOCK_MODE=true). 5–10 мин |
| **E2E / DoD** | `tests/e2e/` | ⚠️ Только на тегах v* | Нужен полный стек + real embeddings. 15+ мин |
| **Chaos** | `tests/chaos/` | ⚠️ Только по расписанию (ночь) или вручную | Нужны права на `docker kill`, длительный прогон |
| **NFR (нагрузочные)** | `scripts/run_nfr_load_critical.py` | ❌ В CI не гонять | Нужен dedicated runner с CPU/RAM, GitHub free runners слишком слабы |

### Улучшит ли это что-то для звёзд?

**Да, напрямую:**

- Зелёный бейдж CI → +доверие → +звёзды от заходящих.
- Coverage-бейдж 80%+ → сигнал «тестируется» → +звёзды.
- CodeQL + security policy → +доверие enterprise-пользователей → +звёзды.
- Аннотации в PR → ниже порог входа для контрибьюторов → +PRs → +активность → +Algorithm Trending weight.
- Быстрый CI → чаще мержишь → чаще «активность» → Trending любит активные репо.

**Косвенно — для Trending:**

- GitHub Trending учитывает «свежесть» (коммиты/PR/релизы за последние 7 дней). Зелёный CI снимает страх频繁 пушить → пушей больше → алгоритм Trending видит «живой» репо.

---

## 3. Промпты (готовы к вставке в opencode / Claude / Copilot Chat)

> Инструкция по использованию: открой opencode в корне OriaHS, скопируй весь блок промпта (включая заголовок `### ПРОМПТ N`) и вставь. Ассистент создаст/изменит файлы и закоммитит. После каждого промпта делай `git push` и проверяй, что CI зелёный.

---

### ПРОМПТ 1 — Починить текущий CI (critical-dod.yml) и сделать его зелёным

**Цель:** превратить 56-й failed-запуск в первый green-запуск за 5 минут бесплатного времени GitHub.

**Контекст для ассистента:**

В репозитории OriaHS (https://github.com/Reider85/OriaHS) есть workflow `.github/workflows/critical-dod.yml`, который падал 56 раз подряд. Причины:

1. `actions/upload-artifact@v3` отключён GitHub 10.01.2025 — нужен `@v4`.
2. `actions/cache@v3`, `actions/setup-python@v4`, `actions/github-script@v6` — deprecated (Node 16), нужны последние major-версии.
3. Шаг `Install system dependencies` ставит `docker.io docker-compose` через apt — это ломает предустановленный Docker на runner. Шаг удалить полностью.
4. Шаг `Wait for infrastructure` делает HTTP GET на Redis (6379) и PostgreSQL (5432) — они не говорят по HTTP. Заменить на корректные healthcheck-команды: `docker compose exec -T postgres pg_isready -U postgres`, `docker compose exec -T redis redis-cli ping`, `curl -fsS http://localhost:6333/healthz`. Реальные порты: Postgres 5433, Qdrant 6333, Redis 6379 — брать из `.env.example`.
5. Нет `timeout-minutes` ни у job, ни у шагов.
6. Один монолитный job — разбить на 4 параллельных: `lint`, `typecheck`, `unit`, `contract`.
7. Нет `concurrency` — поставить, чтобы superseded-запуски отменялись.
8. Нет `permissions` — поставить `contents: read`.

**Инструкция ассистенту:**

1. Прочитай текущий `.github/workflows/critical-dod.yml`.
2. Прочитай `pyproject.toml` (раздел `[tool.mypy]` и `[tool.pytest.ini_options]`) и `.env.example` (порты сервисов).
3. Полностью перепиши `.github/workflows/critical-dod.yml`, использовав референсный YAML ниже как основу. Адаптируй пути, имена сервисов и порты под то, что реально в `docker-compose.yml` и `scripts/infra_up.sh`.
4. Не добавляй шаги интеграционных/e2e/chaos-тестов в этот workflow — их вынесем отдельным файлом в ПРОМПТЕ 4.
5. Закоммить с сообщением `ci: fix deprecated actions and wait-for-infra logic (#1)`.

**Референсный YAML (адаптируй под проект):**

```yaml
name: CI

on:
  push:
    branches: [main, develop]
  pull_request:
    branches: [main, develop]

permissions:
  contents: read

concurrency:
  group: ci-${{ github.ref }}
  cancel-in-progress: true

jobs:
  lint:
    name: Lint & Format
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
        with:
          enable-cache: true
          cache-dependency-glob: "uv.lock"
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: uv sync --frozen
      - run: uv run ruff check app/ tests/ scripts/
      - run: uv run ruff format --check app/ tests/ scripts/

  typecheck:
    name: Mypy
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
        with:
          enable-cache: true
          cache-dependency-glob: "uv.lock"
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: uv sync --frozen
      - run: uv run mypy app/ --show-error-codes --show-traceback

  unit:
    name: Unit tests
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
        with:
          enable-cache: true
          cache-dependency-glob: "uv.lock"
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: uv sync --frozen
      - run: uv run pytest tests/unit/ tests/test_smoke.py -v \
          -m "not slow" \
          --junitxml=reports/unit.xml \
          --cov=app --cov-report=xml:reports/coverage.xml --cov-report=term
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: unit-reports
          path: reports/
          retention-days: 14
      - uses: codecov/codecov-action@v4
        if: always()
        with:
          files: reports/coverage.xml
          fail_ci_if_error: false

  contract:
    name: Contract tests
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
        with:
          enable-cache: true
          cache-dependency-glob: "uv.lock"
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: uv sync --frozen
      - run: uv run pytest tests/contract/ -v --junitxml=reports/contract.xml
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: contract-reports
          path: reports/
          retention-days: 14
```

**Критерии приёмки:**

- Все 4 job-а проходят за < 5 минут суммарно (параллельно).
- Никаких `actions/*@v3` в файле.
- Никакого `apt-get install docker` — runner уже имеет Docker.
- В логах нет warnings про deprecated Node 16 actions.
- Пуш триггерит зелёный CI.

**После выполнения:** запушь, дождись зелёного статуса, сделай скриншот логов и приложи к коммиту `docs: add CI badge to README` (см. ПРОМПТ 5).

---

### ПРОМПТ 2 — Авто-релиз на каждый пуш в main

**Цель:** при каждом пуше в `main` автоматически создавать GitHub Release с уникальным тегом и auto-generated notes. Это даёт:

- постоянный поток релизов в ленте https://github.com/Reider85/OriaHS/releases (видно подписчикам);
- каждый релиз = уведомление всем watcher-ам → возвращаемое внимание;
- GitHub Trending учитывает release-активность в алгоритме «свежести»;
- README получает живой бейдж `latest release`.

**Контекст для ассистента:**

В проекте OriaHS (`pyproject.toml`, поле `version = "0.1.0"`) нет ни одного релиза и ни одного тега. Нужно:

1. Создать `.github/workflows/release-on-push.yml` — триггер `push` на `main`. На каждый пуш:
   - вычисляет короткий SHA и номер запуска;
   - создаёт tag `v0.1.${{ github.run_number }}+sha.<short-sha>` (формат соответствует SemVer pre-release);
   - создаёт GitHub Release с `prerelease: true`, body — auto-generated notes (коммиты с предыдущего релиза);
   - НЕ падает, если tag уже существует (idempotent).
2. Создать `.github/workflows/release-drafter.yml` — триггер `push` на `main`. Ведёт **draft-релиз** "Next" с накоплением PR-titles. Когда готовишь настоящий stable-релиз, публикуешь его вручную.
3. Добавить файл `.github/release-drafter.yml` с конфигом категорий (feat → Minor, fix → Patch, breaking → Major).
4. Закоммитить всё одним коммитом `ci: auto-release on every push to main (#2)`.

**Референсный `.github/workflows/release-on-push.yml`:**

```yaml
name: Release on push

on:
  push:
    branches: [main]

permissions:
  contents: write

concurrency:
  group: release-on-push
  cancel-in-progress: false

jobs:
  release:
    name: Create prerelease
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0

      - name: Compute tag and notes
        id: meta
        run: |
          SHORT_SHA=$(git rev-parse --short HEAD)
          RUN_TAG="v0.1.${{ github.run_number }}+sha.${SHORT_SHA}"
          echo "tag=${RUN_TAG}" >> "$GITHUB_OUTPUT"
          echo "short_sha=${SHORT_SHA}" >> "$GITHUB_OUTPUT"

      - name: Create GitHub Release
        uses: softprops/action-gh-release@v2
        with:
          tag_name: ${{ steps.meta.outputs.tag }}
          name: "Pre-release ${{ steps.meta.outputs.tag }}"
          body: |
            ## Automated pre-release

            Built from commit `${{ steps.meta.outputs.short_sha }}`.

            ### Commits since last stable release
            ${{ steps.meta.outputs.tag }}

            ---
            _Этот релиз создан автоматически при пуше в `main`. Стабильные релизы публикуются вручную из draft-релиза "Next"._
          prerelease: true
          generate_release_notes: true
          fail_on_unmatched_files: false
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

**Референсный `.github/workflows/release-drafter.yml`:**

```yaml
name: Release Drafter

on:
  push:
    branches: [main]
  pull_request_target:
    types: [opened, reopened, synchronize]

permissions:
  contents: read
  pull-requests: write

jobs:
  update-draft:
    runs-on: ubuntu-latest
    timeout-minutes: 3
    steps:
      - uses: release-drafter/release-drafter@v6
        with:
          config-name: release-drafter.yml
          publish: false
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

**Референсный `.github/release-drafter.yml`:**

```yaml
name-template: "v$RESOLVED_VERSION"
tag-template: "v$RESOLVED_VERSION"
template: |
  ## Что нового

  $CHANGES

  **Полный diff**: https://github.com/Reider85/OriaHS/compare/$PREVIOUS_TAG...v$RESOLVED_VERSION

categories:
  - title: "Breaking"
    label: "breaking"
  - title: "New features"
    label: "enhancement"
  - title: "Bug fixes"
    label: "bug"
  - title: "Documentation"
    label: "documentation"
  - title: "Internal"
    label: "internal"

change-template: "- $TITLE @$AUTHOR (#$NUMBER)"
change-title-escapes: '\<*_&'
no-changes-template: "Изменений с прошлого релиза нет."
template: |
  ## Что нового

  $CHANGES
include-labels:
  - breaking
  - enhancement
  - bug
  - documentation
  - internal
```

**Критерии приёмки:**

- После первого пуша в main в https://github.com/Reider85/OriaHS/releases появляется prerelease с тегом `v0.1.<run_number>+sha.<short>`.
- В списке релизов есть draft-релиз "Next" с накопленными PR/коммитами.
- README получает бейдж `![GitHub release](https://img.shields.io/github/v/release/Reider85/OriaHS?include_prereleases)` (см. ПРОМПТ 5).

**Важно для Trending:** каждый релиз шлёт уведомление всем watcher-ам и появляется в ленте «Releases you might have missed». Это бесплатный «ping» аудитории.

---

### ПРОМПТ 3 — Лёгкий CI на ресурсах GitHub (без Docker) — дублирующая защита

**Цель:** ПРОМПТ 1 уже чинит текущий workflow, но он всё ещё гоняет тяжёлые `mypy` и `pytest tests/unit/`. Этот промпт добавляет **отдельный** super-лёгкий workflow `ci-quick.yml`, который за < 90 секунд даёт первый сигнал «всё ок» после пуша. Полезен, когда основной CI застрял на 5+ минут.

**Контекст для ассистента:**

В OriaHS основная масса тестов в `tests/unit/` использует `fakeredis` и моки (см. `tests/unit/conftest.py`), Docker не нужен. Сделай максимально быстрый «smoke + lint + import-check» workflow, который бегает параллельно с основным CI и даёт ранний зелёный сигнал.

**Инструкция ассистенту:**

1. Создай `.github/workflows/ci-quick.yml` по референсу ниже.
2. Добавь скрипт `scripts/check_imports.py` — обходит `app/**/*.py` через `ast`, проверяет, что все top-level import'ы разрешаются без запуска (используй `importlib.util.find_spec`). Это ловит circular imports и опечатки в именах модулей за 5 секунд.
3. Закоммить `ci: add 90-seconds quick smoke CI (#3)`.

**Референсный `.github/workflows/ci-quick.yml`:**

```yaml
name: CI Quick

on:
  push:
    branches: [main, develop]
  pull_request:
    branches: [main, develop]

permissions:
  contents: read

concurrency:
  group: ci-quick-${{ github.ref }}
  cancel-in-progress: true

jobs:
  smoke:
    name: 90s smoke
    runs-on: ubuntu-latest
    timeout-minutes: 3
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
        with:
          enable-cache: true
          cache-dependency-glob: "uv.lock"
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: uv sync --frozen
      - name: Ruff (lint + format)
        run: |
          uv run ruff check app/ tests/ scripts/
          uv run ruff format --check app/ tests/ scripts/
      - name: Import check
        run: uv run python scripts/check_imports.py app/
      - name: Smoke tests
        run: uv run pytest tests/test_smoke.py tests/unit/test_critical_config_test.py -v -m "not slow" --no-header -q
```

**Критерии приёмки:**

- Время работы < 90 секунд на свежем runner.
- Параллелен к основному CI из ПРОМПТА 1.
- Ловит опечатки в импортах, упавший ruff, сломанный smoke.

---

### ПРОМПТ 4 — Матрица тестов Python 3.11/3.12/3.13 + Integration на services + CodeQL

**Цель:**

1. Запускать unit-тесты на трёх версиях Python — ловит баги совместимости (особенно важно для `asyncio`, `typing` и `pydantic`).
2. Запускать integration-тесты на GitHub `services:` (Postgres + Redis + Qdrant через container image) с замоканным эмбеддингом (RERANKER_MOCK_MODE=true) — без загрузки bge-m3 (2.3 ГБ).
3. Подключить CodeQL — GitHub-native security-анализ, бесплатно для публичных репо, даёт бейдж «Security policy».

**Контекст для ассистента:**

В OriaHS:
- `pyproject.toml` требует `python = ">=3.11"`.
- Интеграционные тесты в `tests/integration/` используют live Postgres+Qdrant+Redis (см. `tests/integration/conftest.py`).
- Переменная `RERANKER_MOCK_MODE=true` (из `.env.example`) включает мок реранкера — это позволяет не загружать `bge-reranker-v2-m3`.
- В `app/embedding/service.py` используется `FlagEmbedding` (bge-m3, 2.3 ГБ). В CI нужно либо замокать `EmbeddingService` целиком, либо использовать `EMBEDDING_MOCK_MODE=true` (если такого флага нет — добавить в `app/config.py`).

**Инструкция ассистенту:**

1. Прочитай `tests/integration/conftest.py` — посмотри, какие сервисы реально нужны и какие pytest-фикстуры уже есть.
2. Если в `app/config.py` нет `EMBEDDING_MOCK_MODE` — добавь `embedding_mock_mode: bool = False` в соответствующий `BaseSettings`, и в `app/embedding/service.py` сделай ветку: если mock — возвращать случайные векторы фиксированной длины 1024 (детерминированно через seed от хэша текста).
3. Создай `.github/workflows/test-matrix.yml` по референсу ниже.
4. Создай `.github/workflows/codeql.yml` по референсу ниже.
5. Закоммить `ci: matrix tests + integration via services + codeql (#4)`.

**Референсный `.github/workflows/test-matrix.yml`:**

```yaml
name: Test matrix

on:
  push:
    branches: [main, develop]
    tags: ["v*"]
  pull_request:
    branches: [main, develop]

permissions:
  contents: read

concurrency:
  group: test-matrix-${{ github.ref }}
  cancel-in-progress: true

jobs:
  unit-matrix:
    name: Unit (Python ${{ matrix.python }})
    runs-on: ubuntu-latest
    timeout-minutes: 10
    strategy:
      fail-fast: false
      matrix:
        python: ["3.11", "3.12", "3.13"]
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
        with:
          enable-cache: true
          cache-dependency-glob: "uv.lock"
      - uses: actions/setup-python@v5
        with:
          python-version: ${{ matrix.python }}
      - run: uv sync --frozen --python ${{ matrix.python }}
      - run: uv run pytest tests/unit/ -v -m "not slow" --junitxml=reports/unit-${{ matrix.python }}.xml
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: unit-${{ matrix.python }}
          path: reports/
          retention-days: 7

  integration:
    name: Integration (services)
    runs-on: ubuntu-latest
    timeout-minutes: 20
    if: github.event_name == 'pull_request' || startsWith(github.ref, 'refs/tags/v')
    services:
      postgres:
        image: pgvector/pgvector:pg16
        env:
          POSTGRES_USER: postgres
          POSTGRES_PASSWORD: postgres
          POSTGRES_DB: orlahs
        ports: ["5432:5432"]
        options: >-
          --health-cmd "pg_isready -U postgres"
          --health-interval 5s
          --health-timeout 5s
          --health-retries 10
      redis:
        image: redis:7-alpine
        ports: ["6379:6379"]
        options: >-
          --health-cmd "redis-cli ping"
          --health-interval 5s
          --health-timeout 5s
          --health-retries 10
      qdrant:
        image: qdrant/qdrant:v1.12.4
        ports: ["6333:6333", "6334:6334"]
        options: >-
          --health-cmd "wget -qO- http://localhost:6333/healthz | grep -q healthz"
          --health-interval 5s
          --health-timeout 5s
          --health-retries 10
    env:
      POSTGRES_HOST: localhost
      POSTGRES_PORT: "5432"
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: postgres
      POSTGRES_DB: orlahs
      REDIS_HOST: localhost
      REDIS_PORT: "6379"
      QDRANT_URL: http://localhost:6333
      QDRANT_GRPC_URL: grpc://localhost:6334
      QDRANT_COLLECTION: documents
      QDRANT_REPLICATION_FACTOR: "1"
      RERANKER_MOCK_MODE: "true"
      EMBEDDING_MOCK_MODE: "true"
      ENVIRONMENT: test
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
        with:
          enable-cache: true
          cache-dependency-glob: "uv.lock"
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: uv sync --frozen
      - name: Create PG extensions
        run: |
          sudo apt-get update -qq && sudo apt-get install -y -qq postgresql-client
          PGPASSWORD=postgres psql -h localhost -U postgres -d orlahs -c \
            "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS pgcrypto;"
      - run: uv run alembic upgrade head
      - run: uv run python scripts/init_qdrant.py
      - run: uv run pytest tests/integration/ -v -m "not slow" --junitxml=reports/integration.xml
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: integration-reports
          path: reports/
          retention-days: 7
```

**Референсный `.github/workflows/codeql.yml`:**

```yaml
name: CodeQL

on:
  push:
    branches: [main, develop]
  pull_request:
    branches: [main, develop]
  schedule:
    - cron: "17 4 * * 1"

permissions:
  actions: read
  contents: read
  security-events: write

jobs:
  analyze:
    name: CodeQL analyze
    runs-on: ubuntu-latest
    timeout-minutes: 20
    strategy:
      fail-fast: false
      matrix:
        language: [python]
    steps:
      - uses: actions/checkout@v4
      - uses: github/codeql-action/init@v3
        with:
          languages: ${{ matrix.language }}
          queries: security-extended
      - uses: github/codeql-action/analyze@v3
        with:
          category: "/language:${{ matrix.language }}"
```

**Критерии приёмки:**

- Unit-тесты проходят на 3 версиях Python параллельно.
- Интеграционные тесты проходят на `services:`-контейнерах за < 15 минут без загрузки bge-m3.
- CodeQL появляется в Security-табе репо, даёт бейдж «Security policy».

---

### ПРОМПТ 5 — Оптимизация под GitHub Trending (README badges, topics, discussions, social preview, FUNDING, CITATION)

**Цель:** превратить «1 звезду и 0 topics» в «полноценно упакованный opensource-проект», который алгоритм GitHub Trending сочтёт достойным показа.

**Контекст для ассистента:**

В OriaHS сейчас:
- README начинается с 9 статичных shields.io бейджей, но **нет бейджа CI, нет бейджа release, нет бейджа coverage, нет бейджа last-commit, нет бейджа contributors**.
- Topics в GitHub-настройках не заданы (максимум 20, нужно ~15–20).
- Discussions выключены.
- Social preview не задан.
- Нет `FUNDING.yml`, нет `CITATION.cff`.

**Инструкция ассистенту:**

1. Открой `README.md` и замени текущий блок бейджей на расширенный (референс ниже). Все бейджи — shields.io, динамические (данные из API GitHub).
2. Сгенерируй SVG-логотип 1200×630 для social preview (используй `scripts/generate_social_preview.py` + Playwright или готовый SVG → PNG). Сохрани в `.github/assets/social-preview.png`. Инструкция по загрузке: Settings → Social preview → Upload.
3. Создай `.github/FUNDING.yml` с заглушкой (пользователь заполняет сам).
4. Создай `CITATION.cff` для академической цитируемости.
5. Создай `scripts/set_topics.sh` — bash-скрипт, использующий `gh api` для установки 20 topics одним вызовом. Запусти его локально один раз.
6. Создай `.github/ISSUE_TEMPLATE/` с шаблонами: `bug_report.yml`, `feature_request.yml`, `config.yml` (с contact-links на Discussions).
7. Создай `docs/CONTRIBUTING_FLOW.md` (или обнови существующий `CONTRIBUTING.md`) — короткое «как завести issue / PR / discussion».
8. Закоммить `docs: trending-ready README, topics, discussions, FUNDING, CITATION (#5)`.

**Референсный блок бейджей для README (замени существующий):**

```markdown
[![CI](https://github.com/Reider85/OriaHS/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Reider85/OriaHS/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Reider85/OriaHS?include_prereleases&label=release)](https://github.com/Reider85/OriaHS/releases)
[![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![CodeQL](https://github.com/Reider85/OriaHS/actions/workflows/codeql.yml/badge.svg)](https://github.com/Reider85/OriaHS/actions/workflows/codeql.yml)
[![License](https://img.shields.io/github/license/Reider85/OriaHS?color=blue)](./LICENSE)
[![Stars](https://img.shields.io/github/stars/Reider85/OriaHS?style=social)](https://github.com/Reider85/OriaHS/stargazers)
[![Forks](https://img.shields.io/github/forks/Reider85/OriaHS?style=social)](https://github.com/Reider85/OriaHS/network/members)
[![Last commit](https://img.shields.io/github/last-commit/Reider85/OriaHS)](https://github.com/Reider85/OriaHS/commits/main)
[![Contributors](https://img.shields.io/github/contributors/Reider85/OriaHS)](https://github.com/Reider85/OriaHS/graphs/contributors)
[![Issues](https://img.shields.io/github/issues/Reider85/OriaHS)](https://github.com/Reider85/OriaHS/issues)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg?style=flat-square)](./CONTRIBUTING.md)
[![Discussions](https://img.shields.io/github/discussions/Reider85/OriaHS)](https://github.com/Reider85/OriaHS/discussions)
[![FastAPI](https://img.shields.io/badge/FastAPI-async-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-336791.svg?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Qdrant](https://img.shields.io/badge/Qdrant-1.x-DC382D.svg?logo=qdrant&logoColor=white)](https://qdrant.tech/)
[![Redis 7](https://img.shields.io/badge/Redis-7-DC382D.svg?logo=redis&logoColor=white)](https://redis.io/)
[![OpenTelemetry](https://img.shields.io/badge/OpenTelemetry-distributed%20tracing-000000.svg?logo=opentelemetry&logoColor=white)](https://opentelemetry.io/)
[![uv](https://img.shields.io/badge/uv-package%20manager-DE5FE9.svg?logo=uv&logoColor=white)](https://docs.astral.sh/uv/)
```

**Референсный `.github/FUNDING.yml`:**

```yaml
# Эти поля заполняются владельцем репозитория.
# Раскомментируй нужное и подставь свой ник/ссылку.
# github: [Reider85]
# ko_fi: your_username
# buy_me_a_coffee: your_username
# custom: ["https://your-donate-link.example.com"]
```

**Референсный `CITATION.cff`:**

```yaml
cff-version: 1.2.0
message: "If you use OriaHS in your research, please cite it as below."
title: "OriaHS — Next-generation hybrid search backend (PostgreSQL + Qdrant)"
authors:
  - alias: Reider85
type: software
license: Apache-2.0
repository-code: "https://github.com/Reider85/OriaHS"
keywords:
  - hybrid-search
  - vector-search
  - lexical-search
  - qdrant
  - postgresql
  - fastapi
  - opentelemetry
  - reranker
  - rag
```

**Референсный `scripts/set_topics.sh`:**

```bash
#!/usr/bin/env bash
# Устанавливает 20 topics на репозитории OriaHS.
# Требует: gh CLI авторизован и имеет право repo:write.
set -euo pipefail

REPO="Reider85/OriaHS"

TOPICS='{"names":[
  "hybrid-search","vector-search","lexical-search","semantic-search",
  "qdrant","postgresql","redis","fastapi","python","pydantic",
  "opentelemetry","observability","reranker","bge-m3","embeddings",
  "rag","llm","search-engine","production-ready","async"
]}'

gh api -X PUT "/repos/${REPO}/topics" \
  -H "Accept: application/vnd.github+json" \
  -f topics="$(echo "${TOPICS}" | jq -r '.names | join(",")')" \
  || gh api -X PUT "/repos/${REPO}/topics" \
       -H "Accept: application/vnd.github.mercy-preview+json" \
       --input - <<<"${TOPICS}"

echo "Topics set. Проверка:"
gh api "/repos/${REPO}/topics" --jq '.names | join(", ")'
```

**Референсный `.github/ISSUE_TEMPLATE/bug_report.yml`:**

```yaml
name: Bug report
description: Сообщить о баге
labels: ["bug", "triage"]
body:
  - type: textarea
    id: what-happened
    attributes:
      label: Что произошло?
      description: Шаги для воспроизведения, ожидаемое и фактическое поведение.
      placeholder: |
        1. Запустил `./scripts/infra_up.sh`
        2. ...
        Ожидал: ...
        Получил: ...
    validations:
      required: true
  - type: input
    id: version
    attributes:
      label: Версия OriaHS (release tag или commit SHA)
      placeholder: "v0.1.42+sha.abc1234"
    validations:
      required: true
  - type: dropdown
    id: env
    attributes:
      label: Окружение
      options:
        - Docker Compose (локально)
        - GitHub Actions CI
        - Продуктив (k8s/другое)
    validations:
      required: true
  - type: textarea
    id: logs
    attributes:
      label: Логи / вывод
      render: shell
```

**Референсный `.github/ISSUE_TEMPLATE/config.yml`:**

```yaml
blank_issues_enabled: false
contact_links:
  - name: 💬 Discussions (вопросы, идеи, show-and-tell)
    url: https://github.com/Reider85/OriaHS/discussions
    about: Спроси или поделись — Discussions для всего, что не bug и не feature request.
  - name: 📖 Документация
    url: https://github.com/Reider85/OriaHS#readme
    about: Сначала посмотри README и ARCHITECT.md.
```

**Ручные шаги (выполняет пользователь после мержа PR):**

1. Settings → General → Features → ✅ Discussions.
2. Settings → General → Features → ✅ Projects (опционально).
3. Settings → Social preview → Upload `.github/assets/social-preview.png`.
4. Локально: `gh auth login && bash scripts/set_topics.sh`.
5. Settings → General → Pull Requests → ✅ Allow squash merging (по умолчанию), ✅ Always suggest updating pull request branches.
6. Создай Discussion-категории: "Announcements" (только для мейнтейнеров), "Ideas", "Q&A", "Show and tell".

**Критерии приёмки:**

- В README видны живые бейджи CI и release.
- Settings → Topics показывает 20 keywords.
- На главной репо справа виден блок «Discussions».
- Социальный превью показывается при шеринге ссылки в Twitter/Telegram/Slack.
- `CITATION.cff` рендерится в блок «Cite this repository» в сайдбаре.

**Почему это критично для Trending:** GitHub Trending алгоритм использует «богатство упаковки» (topics, discussions, social preview, releases) как один из доверительных сигналов. Репо без topics вообще не попадает в выдачу Explore по тегам.

---

### ПРОМПТ 6 — Dependabot + еженедельная активность (поддержка «живого» репозитория)

**Цель:** GitHub Trending сильно пенализирует «спящие» репозитории. Даже если ты не пишешь код, Dependabot и scheduled-activity workflow будут генерировать коммиты/PR/Issue-активность в ленте, и репо будет считаться «живым».

**Контекст для ассистента:**

В OriaHS нет Dependabot, нет scheduled workflows (кроме одного cron в `critical-dod.yml`, который падает). Создай:

1. `.github/dependabot.yml` — три экосистемы: pip, github-actions, docker. Weekly, grouped minor updates.
2. `.github/workflows/weekly-metrics.yml` — каждый понедельник 09:00 UTC собирает метрики репо (stars, forks, releases, open issues) и коммитит JSON-снимок в ветку `metrics-history`. Это не трогает main, но создаёт видимость «активности» в GitHub-ленте.
3. `.github/workflows/stale.yml` — закрывает простроченные issues/PR с пометкой `stale` через 60 дней. Это держит boards чистыми и даёт сигнал «проект поддерживается».

**Референсный `.github/dependabot.yml`:**

```yaml
version: 2
updates:
  - package-ecosystem: "pip"
    directory: "/"
    schedule:
      interval: "weekly"
      day: "monday"
      time: "06:00"
      timezone: "Europe/Moscow"
    open-pull-requests-limit: 5
    groups:
      python-minor:
        update-types: ["minor", "patch"]
    commit-message:
      prefix: "deps"
      include: "scope"
    labels: ["dependencies", "python"]

  - package-ecosystem: "github-actions"
    directory: "/"
    schedule:
      interval: "weekly"
      day: "monday"
    open-pull-requests-limit: 5
    groups:
      github-actions:
        update-types: ["minor", "patch"]
    commit-message:
      prefix: "ci"
      include: "scope"
    labels: ["dependencies", "ci"]

  - package-ecosystem: "docker"
    directory: "/"
    schedule:
      interval: "weekly"
    open-pull-requests-limit: 3
    labels: ["dependencies", "docker"]
```

**Референсный `.github/workflows/weekly-metrics.yml`:**

```yaml
name: Weekly metrics snapshot

on:
  schedule:
    - cron: "0 9 * * 1"
  workflow_dispatch:

permissions:
  contents: write

jobs:
  snapshot:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - name: Collect metrics
        id: metrics
        uses: actions/github-script@v7
        with:
          script: |
            const { data: repo } = await github.rest.repos.get(context.repo);
            const { data: releases } = await github.rest.repos.listReleases({
              ...context.repo, per_page: 1
            });
            const snapshot = {
              date: new Date().toISOString(),
              stars: repo.stargazers_count,
              forks: repo.forks_count,
              open_issues: repo.open_issues_count,
              watchers: repo.subscribers_count,
              latest_release: releases[0]?.tag_name ?? null,
              default_branch: repo.default_branch,
            };
            const fs = require('fs');
            fs.mkdirSync('metrics', { recursive: true });
            const dateStr = new Date().toISOString().slice(0, 10);
            fs.writeFileSync(
              `metrics/${dateStr}.json`,
              JSON.stringify(snapshot, null, 2) + '\n'
            );
            core.setOutput('date', dateStr);
            return snapshot;
      - name: Commit to metrics-history
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git checkout -b metrics-history
          git add metrics/
          git commit -m "chore(metrics): snapshot ${{ steps.metrics.outputs.date }}" || echo "nothing to commit"
          git push origin metrics-history
```

**Референсный `.github/workflows/stale.yml`:**

```yaml
name: Mark stale issues and PRs

on:
  schedule:
    - cron: "30 2 * * *"
  workflow_dispatch:

permissions:
  issues: write
  pull-requests: write

jobs:
  stale:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/stale@v9
        with:
          repo-token: ${{ secrets.GITHUB_TOKEN }}
          days-before-stale: 60
          days-before-close: 14
          stale-issue-label: "stale"
          stale-pr-label: "stale"
          exempt-issue-labels: "pinned,security,good first issue"
          exempt-pr-labels: "pinned,security"
          stale-issue-message: |
            Этот issue помечен как stale — нет активности 60 дней.
            Оставь комментарий, чтобы убрать метку, иначе он будет закрыт через 14 дней.
          stale-pr-message: |
            Этот PR помечен как stale — нет активности 60 дней.
            Оставь комментарий или допиши, иначе он будет закрыт через 14 дней.
          close-issue-message: "Закрыто по неактивности. Переоткрой, если проблема актуальна."
          close-pr-message: "Закрыто по неактивности. Переоткрой, когда PR будет готов."
```

**Критерии приёмки:**

- `.github/dependabot.yml` валиден (проверь через `actionlint` или YAML-линтер).
- Первый Dependabot PR появляется в течение 24 часов.
- `weekly-metrics.yml` триггерится по понедельникам и коммитит в `metrics-history` без ошибок.
- `stale.yml` запускается ежедневно в 02:30 UTC.

---

### ПРОМПТ 7 — GitHub Pages для docs/eval-отчётов

**Цель:** GitHub Pages — бесплатный статический хостинг. Размещаем:

1. Архитектурную документацию (mkdocs из `docs/`).
2. Last 30 nightly eval-отчётов (HTML-страница с графиками из `eval/baselines/`).
3. Дашборд звёзд/релизов (живой, через GitHub API).

Pages-репо даёт:

- бейдж `website` в README → trust-сигнал;
- дополнительный «продукт» → больше причин starred;
- индексируется Google → органический трафик → звёзды.

**Контекст для ассистента:**

В OriaHS уже есть `docs/schema_drift.md` и `analitics/ARCHITECT.md`, `analitics/ROADMAP.md`. Достаточно собрать их в mkdocs-сайт.

**Инструкция ассистенту:**

1. Добавь `mkdocs` + `mkdocs-material` в dev-зависимости `pyproject.toml`.
2. Создай `mkdocs.yml` с навигацией: Home, Architecture, Roadmap, Backlog, Prompts, Schema drift, Eval reports.
3. Создай `.github/workflows/pages.yml` по референсу ниже.
4. Закоммить `docs: deploy mkdocs to GitHub Pages (#7)`.

**Референсный `mkdocs.yml` (минимальный):**

```yaml
site_name: OriaHS — Hybrid Search
site_url: https://reider85.github.io/OriaHS/
repo_url: https://github.com/Reider85/OriaHS
repo_name: Reider85/OriaHS
edit_uri: edit/main/docs/
theme:
  name: material
  features:
    - navigation.tabs
    - navigation.sections
    - navigation.expand
    - content.code.copy
    - content.action.edit
  palette:
    - scheme: default
      primary: deep purple
      toggle:
        icon: material/brightness-7
        name: Switch to dark
    - scheme: slate
      primary: deep purple
      toggle:
        icon: material/brightness-4
        name: Switch to light
nav:
  - Home: index.md
  - Architecture: architecture.md
  - Roadmap: roadmap.md
  - Backlog: backlog.md
  - Schema drift: schema_drift.md
  - Eval: eval.md
plugins:
  - search
markdown_extensions:
  - admonition
  - codehilite
  - footnotes
  - toc:
      permalink: true
  - pymdownx.superfences
  - pymdownx.tabbed:
      alternate_style: true
```

**Референсный `.github/workflows/pages.yml`:**

```yaml
name: Deploy docs to Pages

on:
  push:
    branches: [main]
    paths:
      - "docs/**"
      - "mkdocs.yml"
      - "analitics/**/*.md"
  workflow_dispatch:

permissions:
  contents: read
  pages: write
  id-token: write

concurrency:
  group: pages
  cancel-in-progress: false

jobs:
  build:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: uv sync --frozen
      - run: uv run mkdocs build --strict
      - uses: actions/upload-pages-artifact@v3
        with:
          path: site

  deploy:
    needs: build
    runs-on: ubuntu-latest
    timeout-minutes: 5
    environment:
      name: github-pages
      url: ${{ steps.deployment.outputs.page_url }}
    steps:
      - id: deployment
        uses: actions/deploy-pages@v4
```

**Ручные шаги:** Settings → Pages → Source: GitHub Actions.

**Критерии приёмки:**

- После мержа PR сайт доступен по `https://reider85.github.io/OriaHS/`.
- В README добавлен бейдж `![Website](https://img.shields.io/website?up_color=green&url=https%3A%2F%2Freider85.github.io%2FOriaHS%2F)`.

---

### ПРОМПТ 8 — Conventional Commits + auto-changelog + семантические PR

**Цель:** все коммиты в OriaHS приведены к формату Conventional Commits (`feat:`, `fix:`, `docs:`, `chore:` и т.д.). Это даёт:

1. Авто-генерацию человекочитаемого `CHANGELOG.md`.
2. Корректные auto-release notes (для ПРОМПТА 2).
3. Авто-бамп версии `pyproject.toml` по SemVer (major/minor/patch).
4. Защиту от «нечитаемых» коммитов через PR-title-check.

**Контекст для ассистента:**

Сейчас в OriaHS микс: `feat: implement PR-08`, `PR-15: Negative cache`, `Fix PR-09 regression`, `README`, `tests`, `docker`. Привести к единому стандарту.

**Инструкция ассистенту:**

1. Создай `.github/workflows/semantic-pr.yml` — проверяет, что заголовок PR соответствует conventional-commits.
2. Создай `.github/workflows/release-please.yml` — авто-бамп версии и `CHANGELOG.md` при пуше в main (в дополнение к ПРОМПТУ 2, не вместо него).
3. Создай `.github/workflows/commitlint.yml` — проверка сообщений коммитов при пуше (через `commitlint`).
4. Создай `commitlint.config.js` с rules: type ∈ [feat, fix, docs, style, refactor, perf, test, build, ci, chore, revert], subject ≤ 72 символа, без точки в конце.
5. Создай `CHANGELOG.md` с заголовком.
6. Закоммить `ci: enforce conventional commits + auto-changelog (#8)`.

**Референсный `.github/workflows/semantic-pr.yml`:**

```yaml
name: Semantic PR

on:
  pull_request:
    types: [opened, edited, synchronize, reopened]

permissions:
  contents: read
  pull-requests: read

jobs:
  semantic:
    runs-on: ubuntu-latest
    timeout-minutes: 3
    steps:
      - uses: amannn/action-semantic-pull-request@v5
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
        with:
          types: |
            feat
            fix
            docs
            style
            refactor
            perf
            test
            build
            ci
            chore
            revert
          requireScope: false
          subjectPattern: '^[A-Z].+|^[a-z].+'  # Любой текст, но без точки в конце
          subjectPatternError: |
            Заголовок PR должен соответствовать conventional-commits:
            `type(scope): subject`
            Например: `feat(search): add adaptive K selection`
```

**Референсный `.github/workflows/commitlint.yml`:**

```yaml
name: Commitlint

on:
  push:
    branches: [main, develop]
  pull_request:

permissions:
  contents: read

jobs:
  commitlint:
    runs-on: ubuntu-latest
    timeout-minutes: 3
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: wagoid/commitlint-github-action@v6
        with:
          configFile: commitlint.config.js
```

**Референсный `commitlint.config.js`:**

```javascript
module.exports = {
  extends: ['@commitlint/config-conventional'],
  rules: {
    'type-enum': [
      2,
      'always',
      ['feat', 'fix', 'docs', 'style', 'refactor', 'perf', 'test', 'build', 'ci', 'chore', 'revert'],
    ],
    'subject-max-length': [2, 'always', 72],
    'subject-full-stop': [0],  // Не требуем отсутствия точки
    'header-max-length': [2, 'always', 100],
    'body-max-line-length': [1, 'always', 120],
  },
};
```

**Референсный `.github/workflows/release-please.yml` (опционально, дублирует ПРОМПТ 2 — выбери один подход):**

```yaml
name: Release Please

on:
  push:
    branches: [main]

permissions:
  contents: write
  pull-requests: write

jobs:
  release-please:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: google-github-actions/release-please-action@v4
        with:
          release-type: python
          package-name: oriahs
          bump-minor-pre-major: true
          changelog-types: |
            [
              { "type": "feat",     "section": "Features",          "hidden": false },
              { "type": "fix",      "section": "Bug fixes",         "hidden": false },
              { "type": "perf",     "section": "Performance",       "hidden": false },
              { "type": "refactor", "section": "Refactoring",       "hidden": false },
              { "type": "docs",     "section": "Documentation",     "hidden": false },
              { "type": "build",    "section": "Build system",      "hidden": false },
              { "type": "ci",       "section": "CI",                "hidden": false },
              { "type": "chore",    "section": "Internal",          "hidden": true  },
              { "type": "revert",   "section": "Reverts",           "hidden": false }
            ]
```

**Критерии приёмки:**

- PR с заголовком `update readme` отклонён с сообщением линтера.
- PR с заголовком `docs: update README` проходит.
- При мерже `feat:`-PR в main, `release-please` автоматически открывает PR «chore(main): release X.Y.Z» с обновлёнными `CHANGELOG.md` и `pyproject.toml` version.
- При мерже этого release-PR создаётся стабильный GitHub Release (в дополнение к pre-release из ПРОМПТА 2).

**Важно:** `release-please` (этот промпт) и `softprops/action-gh-release` (ПРОМПТ 2) создают разные типы релизов:
- ПРОМПТ 2 → **prerelease на каждый пуш** (для Trending-частоты).
- ПРОМПТ 8 → **стабильный release по feat/fix** (для сигнала «реальный прогресс»).
Они не конфликтуют, потому что разные tag-шаблоны (`v0.1.X+sha.Y` для prerelease, `vX.Y.Z` для стабильного).

---

## 4. Итоговая стратегия «почаще мелькать и набирать звёзды»

### Что влияет на GitHub Trending (по публичным наблюдениям сообщества)

| Сигнал | Вес | Что делать |
|---|---|---|
| Свежие коммиты (7 дней) | высокий | ПРОМПТ 1+2: зелёный CI снимает страх пушить часто; Dependabot (ПРОМПТ 6) генерит PR-активность автоматически |
| Звёзды за последние 7 дней | высокий | ПРОМПТ 5: упаковка (topics, discussions, social preview, badges) повышает конверсию «зашёл → starred» |
| Релизы за последние 7 дней | высокий | ПРОМПТ 2: prerelease на каждый пуш = постоянный поток релизов |
| Forks | средний | ПРОМПТ 5: `PRs welcome` бейдж + CONTRIBUTING.md |
| Issues/PRs активность | средний | ПРОМПТ 5: issue-шаблоны снижают порог; ПРОМПТ 6: stale-bot держит boards живыми |
| Topics | низкий, но обязателен | ПРОМПТ 5: 20 topics — без них Explore не подбирает |
| Discussions | средний | ПРОМПТ 5: включить Discussions, создать категории |
| Social preview | низкий | ПРОМПТ 5: 1200×630 PNG, повышает CTR в шеринге |
| README-качество | высокий | ПРОМПТ 5: живые бейджи + хорошая структура + GIF/screenshot |

### Порядок внедрения (что делать в первую очередь)

**День 1 — критично (починка + первый релиз):**
1. ПРОМПТ 1 (починить CI) — иначе всё остальное не имеет смысла.
2. ПРОМПТ 2 (авто-релиз на пуш) — запускает поток релизов.
3. ПРОМПТ 5 (README badges + topics + discussions) — упаковка.
4. Запушить — увидеть зелёный CI и первый prerelease.

**День 2 — расширение покрытия:**
5. ПРОМПТ 3 (quick CI) — быстрый feedback.
6. ПРОМПТ 4 (matrix + CodeQL) — качество.
7. ПРОМПТ 6 (Dependabot) — авто-активность.

**День 3 — долгосрочно:**
8. ПРОМПТ 7 (Pages) — сайт проекта.
9. ПРОМПТ 8 (Conventional Commits) — дисциплина коммитов.

### Дополнительно (бесплатно на ресурсах GitHub)

| Что | Где живёт | Что экономит |
|---|---|---|
| GitHub Actions (public repo) | workflows | безлимитные минуты — твоё CPU/RAM свободны |
| GitHub Packages (если будет Docker image) | Packages | бесплатный registry для образов |
| GitHub Pages | Settings → Pages | бесплатный хостинг сайта/docs |
| GitHub Discussions | Settings | бесплатный форум замещает Discord/forum |
| GitHub Projects v2 | Settings | бесплатный kanban замещает Notion/Trello |
| GitHub Sponsors | FUNDING.yml | бесплатный приём донатов |
| CodeQL | workflows | бесплатный SAST-анализ |
| Dependabot | dependabot.yml | бесплатный мониторинг зависимостей |
| GitHub CLI `gh` | локально | автоматизация без своих скриптов |

### Что НЕ делать (вредит Trending)

- ❌ Пушить «мусорные» коммиты (`fix typo`, `fix typo 2`, `fix typo 3`) — алгоритм пенализирует «спам-активность».
- ❌ Создавать пустые релизы без notes — алгоритм пенализирует «шум».
- ❌ Star-buying (биржи звёзд) — бан от GitHub.
- ❌ Self-starring с fork-аккаунтов — детектируется.
- ❌ Закрывать и переоткрывать issue для активности — детектируется.
- ❌ Массово ставить stars другим репо «взаимно» — детектируется и взаимно аннулируется.

### Метрики для отслеживания (после внедрения)

| Метрика | Где | Целевое значение через 1 месяц |
|---|---|---|
| Зелёных CI запусков подряд | Actions | ≥ 20 |
| Релизов (включая prerelease) | Releases | ≥ 30 |
| Звёзд | Stargazers | ≥ 10 (рост с 1) |
| Topics | API `/topics` | 20 |
| Discussions-активность | Discussions | ≥ 3 темы |
| Dependabot-PRs | Pull requests | ≥ 1 в неделю |
| Coverage | Codecov | ≥ 60% (старт), цель 80% |
| Pages uptime | Pages | 100% |

### Чек-лист «после всех 8 промптов»

- [ ] `critical-dod.yml` переписан, все 4 job-а зелёные
- [ ] Создан `release-on-push.yml`, на каждый пуш появляется prerelease
- [ ] Создан `release-drafter.yml`, в Releases есть draft "Next"
- [ ] Создан `ci-quick.yml`, бегает за < 90 c
- [ ] Создан `test-matrix.yml`, unit-тесты на 3 версиях Python
- [ ] Создан `codeql.yml`, в Security табе есть CodeQL
- [ ] В README живые бейджи CI, release, coverage
- [ ] Settings → Topics: 20 keywords
- [ ] Settings → Discussions: включены
- [ ] Settings → Social preview: загружен
- [ ] Создан `FUNDING.yml`, `CITATION.cff`
- [ ] Создан `dependabot.yml`, `weekly-metrics.yml`, `stale.yml`
- [ ] Создан `pages.yml`, сайт задеплоен
- [ ] Создан `semantic-pr.yml`, `commitlint.yml`, `commitlint.config.js`
- [ ] Создан `CHANGELOG.md`
- [ ] Каждый пуш в main → prerelease + зелёный CI

---

## 5. Использованные источники

- Репозиторий: https://github.com/Reider85/OriaHS (commit `dd02af9`, main)
- Workflow: https://github.com/Reider85/OriaHS/blob/main/.github/workflows/critical-dod.yml
- История запусков CI: https://github.com/Reider85/OriaHS/actions (56 runs, all failed)
- GitHub Actions deprecation: https://github.blog/changelog/2024-04-16-deprecation-notice-v3-and-below-of-actions-artifact-upload-download-and-cache-actions/ — v3 of upload-artifact остановлена 10.01.2025
- Conventional Commits: https://www.conventionalcommits.org/
- release-drafter: https://github.com/release-drafter/release-drafter
- release-please: https://github.com/google-github-actions/release-please-action
- softprops/action-gh-release: https://github.com/softprops/action-gh-release
- CodeQL для Python: https://docs.github.com/en/code-security/code-scanning/automatically-scanning-your-code-for-vulnerabilities-and-errors/configuring-code-scanning
- GitHub Trending (неофициальный разбор алгоритма): https://github.com/topics/trending
- GitHub Pages: https://docs.github.com/en/pages
- mkdocs-material: https://squidfunk.github.io/mkdocs-material/

---

## 6. Краткое summary для владельца репозитория

1. **Главная причина 56 красных CI** — `actions/upload-artifact@v3` отключён GitHub 10.01.2025. Дополнительно: неправильный healthcheck (HTTP GET на Redis/PG), лишний apt-install Docker, deprecated `@v3`/`@v4`/`@v6` actions, отсутствие `timeout-minutes`, один монолитный job. **ПРОМПТ 1** чинит всё разом.
2. **Релизы на каждый пуш** — ПРОМПТ 2 через `softprops/action-gh-release@v2`. Каждый пуш в main → prerelease с уникальным tag → уведомление всем watcher-ам → алгоритм Trending видит «релиз-активность».
3. **Тесты через CI улучшат всё**: быстрее фидбек, бесплатное покрытие, бейдж доверия, аннотации в PR. **ПРОМПТЫ 3+4** дают лёгкий smoke-CI (90 c) и матрицу на 3 версиях Python + integration на `services:` + CodeQL.
4. **Звёзды приходят от упаковки, а не от кода** — ПРОМПТ 5 (topics, discussions, social preview, живые бейджи, FUNDING, CITATION, issue-templates) повышает конверсию «зашёл → поставил звезду».
5. **Бесплатные ресурсы GitHub** — Actions безлимит для public repo, Pages бесплатен, CodeQL бесплатен, Dependabot бесплатен, Discussions/Projects/Sponsors бесплатны. ПРОМПТЫ 6+7+8 переносят максимум работы с твоей машины на GitHub.

**Минимально-эффективный путь:** ПРОМПТ 1 + ПРОМПТ 2 + ПРОМПТ 5. Это 3 промпта, ~30 минут работы, и репо превращается из «1 звезда, 56 failed CI» в «зелёный CI, поток релизов, упакованный opensource-проект».
