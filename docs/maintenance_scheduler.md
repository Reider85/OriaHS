# Maintenance scheduler (PS-17)

Постоянный планировщик `app.workers.scheduler` выполняет регламентные задачи
внутри деплоя (compose profile `app`, `restart: unless-stopped`). Код задач
находится в том же образе, что и API — клонировать репозиторий в контейнере
не требуется.

## Расписания (UTC)

| Задача | Cron по умолчанию | Переменная | Startup |
|---|---|---|---|
| `partition_management` | `0 1 * * *` | `SCHEDULER_PARTITION_MANAGEMENT_CRON` | да |
| `expire_session_profiles` | `0 * * * *` | `SCHEDULER_EXPIRE_SESSION_PROFILES_CRON` | да |
| `update_tenant_stats` | `30 1 * * *` | `SCHEDULER_UPDATE_TENANT_STATS_CRON` | да |
| `nightly_eval` | `0 2 * * *` (`EVAL_CRON`) | `SCHEDULER_NIGHTLY_EVAL_CRON` | нет |

Поддерживается 5-польный cron: `*`, `*/n`, `a-b`, `a-b/n`, списки через запятую;
0 и 7 в day-of-week оба означают воскресенье; при одновременно ограниченных
dom и dow действует OR (стандартная семантика Vixie cron).

**Никогда не включать** в расписание: `alembic upgrade head`, `scripts/init_qdrant.py`,
`scripts/seed_eval_corpus.py` — это one-shot шаги развёртывания.

## Блокировки и идемпотентность

Каждая задача из фиксированного реестра имеет числовой ключ `lock_key` (1..4)
и берёт сессионную блокировку `pg_try_advisory_lock(SCHEDULER_LOCK_NAMESPACE, lock_key)`
на выделенном соединении PostgreSQL. Если блокировку держит другая реплика,
задача пропускается (`scheduler_job_runs_total{status="skipped"}`). Блокировка
снимается в `finally` до возврата соединения в пул.

Все задачи идемпотентны:
- `create_daily_partition` использует `CREATE TABLE IF NOT EXISTS`;
- архивация выполняется строго перед `DROP TABLE`, при ошибке S3 партиция не удаляется;
- `update_tenant_stats` пересчитывает `doc_count` из актуальных данных;
- `expire_session_profiles` удаляет только записи старше 24 ч;
- `nightly_eval` запускает `NightlyEvalJob().run()` (регрессия логируется как
  ошибка задачи, но не убивает процесс).

При `SIGTERM`/`SIGINT` планировщик прекращает планировать новые слоты и дожидается
завершения активной задачи (ограничение `SCHEDULER_SHUTDOWN_TIMEOUT_SECONDS`).

## Метрики и алерты

Эндпоинт `/metrics` на `SCHEDULER_METRICS_PORT` (по умолчанию `8004`),
защищённый `METRICS_TOKEN` так же, как `/metrics` API. Prometheus скрейпит
задачей `oriahs-scheduler`.

- `scheduler_job_runs_total{job,status}` — `success` / `error` / `skipped`;
- `scheduler_job_duration_seconds{job}` — гистограмма длительности;
- `scheduler_job_last_success_timestamp{job}` — unix-время последнего успеха.

Метка `job` берётся из фиксированного реестра, поэтому кардинальность ограничена.
Для алерта на «устаревший успех» (PS-18):

```promql
time() - scheduler_job_last_success_timestamp{job="partition_management"} > 172800
```

## Ручной запуск

```bash
docker compose exec scheduler python scripts/run_partition_management.py
docker compose exec scheduler python scripts/expire_session_profiles.py
docker compose exec scheduler python scripts/update_tenant_stats.py
docker compose --profile nightly run --rm nightly-eval
```

## k8s CronJob (пример на будущее)

Если планировщик выносится в Kubernetes CronJob, используйте тот же образ и
те же переменные окружения; **`pg_try_advisory_lock` остаётся обязательным**,
поскольку несколько Pod'ов могут пересечься по времени:

```yaml
apiVersion: batch/v1
kind: CronJob
metadata:
  name: oriahs-partition-management
spec:
  schedule: "0 1 * * *"
  concurrencyPolicy: Forbid
  jobTemplate:
    spec:
      template:
        spec:
          restartPolicy: OnFailure
          containers:
            - name: partition-management
              image: ghcr.io/<owner>/oriahs:<tag>
              command: ["python", "scripts/run_partition_management.py"]
              envFrom:
                - secretRef:
                    name: oriahs-env
```
