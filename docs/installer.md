# One-file installers (PS-15)

Three self-contained, single-file installers bring up OriaHS on a clean machine
with **Docker + Docker Compose v2** and **no repository clone**:

| File | Platform | Requirements |
|---|---|---|
| `install.py` | Linux / macOS / Windows | Python 3.11+, **stdlib only** (no `uv`, no pip packages) |
| `install.sh` | Linux / macOS | `bash`, `curl` or `wget`, `sha256sum`/`shasum`, Docker Compose v2 |
| `install.ps1` | Windows | Windows PowerShell 5.1+ or PowerShell 7, Docker Compose v2 |

All three have identical flags, steps, status lines and exit codes.

## Quick start

Download the installer for your platform from the repository (or a GitHub
Release) and run:

```bash
# POSIX
curl -fsSLO https://raw.githubusercontent.com/Reider85/OriaHS/main/install.sh
./install.sh --dry-run          # inspect the plan first
./install.sh                    # latest stable release -> ~/.oriahs
```

```powershell
# Windows PowerShell
Invoke-WebRequest https://raw.githubusercontent.com/Reider85/OriaHS/main/install.ps1 -OutFile install.ps1
.\install.ps1 -DryRun
.\install.ps1
```

```bash
# Cross-platform Python
python install.py --version 0.1.0 --dir "$HOME/.oriahs" --api-port 8000
```

On first run the installer:

1. Resolves the version through the GitHub API (`latest` = newest stable release)
   and validates the expected repository/tag.
2. Downloads `SHA256SUMS`, `docker-compose.yml`, `qdrant_collections.yaml` and
   `env.example` from the GitHub Release over HTTPS and verifies every SHA-256
   checksum before using any file.
3. Generates random secrets in `<dir>/.env` (PostgreSQL, Redis, Qdrant API key,
   MinIO/S3 root credentials, `PII_HASH_KEY`, `AUTH_KEY_PEPPER`, `METRICS_TOKEN`,
   Grafana password) and restricts file permissions (`chmod 600` / `icacls`).
4. Pulls `ghcr.io/<owner>/oriahs:<version>`, runs
   `docker compose --profile app up -d`, creates PostgreSQL extensions
   (`vector`, `pg_trgm`, `pgcrypto`), runs `alembic upgrade head` and
   `init_qdrant.py`, then waits for `GET /health/ready`.
5. Creates a bootstrap admin API key (PS-01) if none exists and prints the
   URL, version and **plaintext key exactly once** — it is never written to
   `.env` or to logs. If an active admin key already exists, nothing is rotated
   or displayed.

## Flags (parity table)

| Meaning | `install.py` | `install.sh` | `install.ps1` | Default |
|---|---|---|---|---|
| Release version | `--version` | `--version` | `-Version` | `latest` |
| Install directory | `--dir` | `--dir` | `-Dir` | `~/.oriahs` |
| API host port | `--api-port` | `--api-port` | `-ApiPort` | `8000` |
| Never prompt | `--non-interactive` | `--non-interactive` | `-NonInteractive` | off |
| Print plan, no changes | `--dry-run` | `--dry-run` | `-DryRun` | off |
| Prepare files only | `--no-start` | `--no-start` | `-NoStart` | off |
| Override image | `--image` | `--image` | `-Image` | `ghcr.io/<owner>/oriahs:<version>` |
| Refresh release assets | `--upgrade` | `--upgrade` | `-Upgrade` | off |
| Rotate `.env` secrets | `--regenerate-secrets` | `--regenerate-secrets` | `-RegenerateSecrets` | off |
| GitHub `owner/repo` | `--repo` | `--repo` | `-Repo` | `Reider85/OriaHS` |
| Help | `--help` | `--help` | `-Help` | — |

`ORIAHS_REPO` is equivalent to `--repo`/`-Repo`.

**Exit codes:** `0` success, `1` runtime error (network, SHA-256, Docker,
readiness), `2` invalid arguments or unmet preflight (Docker missing).

`--dry-run` reads release metadata only (GitHub API + `SHA256SUMS`) and prints
the complete plan, including expected checksums and the names of secrets that
would be generated — never their values. It makes no disk changes and tolerates
a missing Docker installation (prints `[WARN]`).

`--no-start` downloads/verifies artifacts and writes `.env`, then prints the
`docker compose ... up -d` command to run manually.

## Upgrade

```bash
./install.sh --upgrade                 # latest stable
./install.sh --upgrade --version 0.2.0 # pinned release
```

`--upgrade` replaces `docker-compose.yml`, `qdrant_collections.yaml`,
`env.example` and `SHA256SUMS` with verified artifacts of the selected release,
pulls the new image, restarts the stack and re-runs migrations/init-qdrant.
**Existing `.env` secrets are preserved**; use `--regenerate-secrets` only when
you intentionally want to rotate them (rotation invalidates existing admin API
key digests under `AUTH_KEY_PEPPER`, so create a new key afterwards).

Without `--upgrade`, a local artifact whose checksum differs from the release is
rejected instead of silently overwritten.

## Uninstall

```bash
cd ~/.oriahs
docker compose --profile app down -v   # removes containers and volumes
cd .. && rm -rf ~/.oriahs              # removes downloaded files and .env
```

```powershell
Set-Location "$HOME\.oriahs"
docker compose --profile app down -v
Set-Location $HOME
Remove-Item -Recurse -Force "$HOME\.oriahs"
```

`-v` drops PostgreSQL/Qdrant/Redis/MinIO data; omit it if you plan to reinstall
with the same data.

## Security notes

- Downloads use HTTPS only; GitHub API metadata must match the configured
  repository and release tags must be stable `vX.Y.Z`. Redirects to non-HTTPS
  URLs are rejected.
- Every downloaded artifact is verified against `SHA256SUMS` from the same
  release before it is used. Tampered artifacts cause a non-zero exit.
- Secrets are generated with a CSPRNG (`secrets.token_urlsafe`,
  `/dev/urandom`/`openssl`, or .NET `RandomNumberGenerator`) and are never
  passed on the command line, written to logs, or printed by `--dry-run`.
- No remote scripts are downloaded or executed.
- If the GHCR package is private, run `docker login ghcr.io` first; the installer
  will report a clear error when the image pull is denied.

## Testing & CI

- Syntax: `python -m py_compile install.py`, `ruff check install.py`,
  `bash -n install.sh`, `shellcheck install.sh`, PowerShell parser check.
- `.github/workflows/installer-smoke.yml` runs dry-run checks on Ubuntu,
  Windows and macOS plus flag/output parity checks, and an optional Docker
  end-to-end smoke pinned to `vars.INSTALLER_E2E == 'true'`.
- `tests/unit/test_installers_test.py` covers checksum verification, `.env`
  idempotency and loopback fixture dry-runs.
