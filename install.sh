#!/usr/bin/env bash
# PS-15: one-file OriaHS installer for POSIX (Linux/macOS), bash + curl/wget.
# Parity with install.py / install.ps1: same flags, steps, status lines, exit codes.
#
# Usage: ./install.sh [--version 0.1.0] [--dir ~/.oriahs] [--api-port 8000]
#                     [--non-interactive] [--dry-run] [--no-start]
#                     [--image ghcr.io/owner/oriahs:tag] [--upgrade]
#                     [--regenerate-secrets] [--repo Reider85/OriaHS]
#
# Exit codes: 0 success, 1 runtime error, 2 usage/preflight error.

set -euo pipefail

DEFAULT_REPO="Reider85/OriaHS"
REQUIRED_ASSETS=(docker-compose.yml qdrant_collections.yaml env.example)
SECRET_KEYS=(
    POSTGRES_PASSWORD REDIS_PASSWORD QDRANT_API_KEY
    MINIO_ROOT_USER MINIO_ROOT_PASSWORD
    MIGRATION_SNAPSHOT_S3_ACCESS_KEY MIGRATION_SNAPSHOT_S3_SECRET_KEY
    SEARCH_EVENTS_S3_ACCESS_KEY SEARCH_EVENTS_S3_SECRET_KEY
    PII_HASH_KEY AUTH_KEY_PEPPER METRICS_TOKEN GRAFANA_PASSWORD
)
READY_TIMEOUT_SECONDS=300

VERSION="latest"
TARGET_DIR="$HOME/.oriahs"
API_PORT=8000
NON_INTERACTIVE=false
DRY_RUN=false
NO_START=false
IMAGE=""
UPGRADE=false
REGENERATE_SECRETS=false
REPO=""

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
[[ -t 1 ]] || { RED=""; GREEN=""; YELLOW=""; BLUE=""; NC=""; }

status() {
    local kind="$1" message="$2" color="$BLUE"
    case "$kind" in
        PASS) color="$GREEN" ;;
        FAIL) color="$RED" ;;
        WARN) color="$YELLOW" ;;
    esac
    printf '[%s] %s\n' "$kind" "$message"
}

die() { status "FAIL" "$2"; exit "${1:-1}"; }

show_help() {
    cat << 'EOF'
One-file OriaHS installer (PS-15)

Usage: ./install.sh [options]
  --version X.Y.Z          release version (default: latest stable)
  --dir PATH               install directory (default: ~/.oriahs)
  --api-port PORT          API host port (default: 8000)
  --non-interactive        never prompt
  --dry-run                print plan without disk/network changes
  --no-start               prepare files only, do not start containers
  --image IMAGE            override the GHCR application image
  --upgrade                refresh release artifacts and image
  --regenerate-secrets     rotate secrets in .env (explicit only)
  --repo OWNER/NAME        GitHub repository (default: Reider85/OriaHS)
  --help                   show this help

Environment: ORIAHS_REPO (same as --repo), ORIAHS_API_BASE,
ORIAHS_DOWNLOAD_BASE (loopback only with --dry-run).
Exit codes: 0 success, 1 runtime error, 2 usage/preflight error.
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --version)            VERSION="${2:-}"; shift 2 ;;
        --dir)                TARGET_DIR="${2:-}"; shift 2 ;;
        --api-port)           API_PORT="${2:-}"; shift 2 ;;
        --non-interactive)    NON_INTERACTIVE=true; shift ;;
        --dry-run)            DRY_RUN=true; shift ;;
        --no-start)           NO_START=true; shift ;;
        --image)              IMAGE="${2:-}"; shift 2 ;;
        --upgrade)            UPGRADE=true; shift ;;
        --regenerate-secrets) REGENERATE_SECRETS=true; shift ;;
        --repo)               REPO="${2:-}"; shift 2 ;;
        -h|--help)            show_help; exit 0 ;;
        *)                    die 2 "unknown option: $1" ;;
    esac
done

REPO="${REPO:-${ORIAHS_REPO:-$DEFAULT_REPO}}"
[[ "$REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die 2 "invalid --repo: $REPO"
[[ "$API_PORT" =~ ^[0-9]+$ ]] && (( API_PORT >= 1 && API_PORT <= 65535 )) || die 2 "invalid --api-port: $API_PORT"
[[ -z "$IMAGE" || ! "$IMAGE" =~ [[:space:]] ]] || die 2 "invalid --image (no whitespace allowed)"
TARGET_DIR="${TARGET_DIR/#\~/$HOME}"

API_BASE="${ORIAHS_API_BASE:-https://api.github.com}"
API_BASE="${API_BASE%/}"

require_https_or_loopback() {
    local url="$1" scheme host
    scheme="${url%%://*}"
    host="$(echo "$url" | sed -E 's|^[a-zA-Z]+://([^/:]+).*|\1|' | tr '[:upper:]' '[:lower:]')"
    if [[ "$scheme" == "https" ]]; then
        return 0
    fi
    if [[ "$DRY_RUN" == true && "$scheme" == "http" ]]; then
        case "$host" in
            127.0.0.1|localhost|::1|'[::1]') return 0 ;;
        esac
    fi
    die 1 "refusing non-HTTPS URL: $url"
}

http_get() {
    local url="$1" proto="=https" proto_redir="=https"
    require_https_or_loopback "$url"
    if [[ "$DRY_RUN" == true && "$url" == http://* ]]; then
        proto="=http,https"; proto_redir="=http,https"
    fi
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --max-time 30 --retry 2 --proto "$proto" --proto-redir "$proto_redir" "$url" || die 1 "download failed for $url"
    elif command -v wget >/dev/null 2>&1; then
        [[ "$url" == https://* ]] || die 1 "wget requires HTTPS for $url"
        wget -qO- --timeout=30 "$url" || die 1 "download failed for $url"
    else
        die 1 "neither curl nor wget is available"
    fi
}

json_field() {
    local field="$1" body="$2"
    printf '%s' "$body" | sed -n "s/.*\"${field}\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" | head -n 1
}

sha256_of() {
    local path="$1"
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$path" | awk '{print $1}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$path" | awk '{print $1}'
    else
        die 1 "neither sha256sum nor shasum is available"
    fi
}

sum_for() {
    local name="$1" text="$2"
    printf '%s\n' "$text" | tr -d '\r' | sed -En "s/^([0-9a-fA-F]{64})[[:space:]]+\*?${name}\$/\1/p" | head -n 1 | tr '[:upper:]' '[:lower:]'
}

random_secret() {
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex 32
    else
        od -An -tx1 -N32 /dev/urandom | tr -d ' \n'
    fi
}

env_value() {
    local key="$1" fallback="${2:-}"
    if [[ -f "$TARGET_DIR/.env" ]]; then
        local raw
        raw="$(grep -E "^[[:space:]]*${key}=" "$TARGET_DIR/.env" | tail -n 1 | cut -d= -f2- || true)"
        raw="${raw%$'\r'}"
        if [[ -n "$raw" ]]; then printf '%s' "$raw"; return 0; fi
    fi
    printf '%s' "$fallback"
}

resolve_release() {
    local label url body html_url tag asset_base
    if [[ -z "$VERSION" || "$VERSION" == "latest" ]]; then
        label="latest stable release"
        url="${API_BASE}/repos/${REPO}/releases/latest"
    else
        local raw="${VERSION#v}"
        [[ "$raw" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die 2 "invalid --version: $VERSION"
        VERSION="v${raw}"
        label="$VERSION"
        url="${API_BASE}/repos/${REPO}/releases/tags/${VERSION}"
    fi
    status "STEP" "Resolving $label for $REPO"
    body="$(http_get "$url")"
    html_url="$(json_field html_url "$body")"
    if [[ -n "$html_url" ]]; then
        local expected="https://github.com/${REPO}/releases/tag/"
        local lower_url lower_expected
        lower_url="$(printf '%s' "$html_url" | tr '[:upper:]' '[:lower:]')"
        lower_expected="$(printf '%s' "$expected" | tr '[:upper:]' '[:lower:]')"
        [[ "$lower_url" == "$lower_expected"* ]] || die 1 "release metadata does not belong to $REPO: $html_url"
    fi
    tag="$(json_field tag_name "$body")"
    [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die 1 "release tag is not a stable semver tag: $tag"
    REL_TAG="$tag"
    REL_VERSION="${tag#v}"
    ASSET_BASE="${ORIAHS_DOWNLOAD_BASE:-https://github.com/${REPO}/releases/download/${tag}}"
    ASSET_BASE="${ASSET_BASE%/}"
    require_https_or_loopback "$ASSET_BASE"
}

print_plan() {
    local name sum
    status "STEP" "Dry-run plan (no disk or network changes)"
    status "DRY-RUN" "Preflight: check docker, docker compose v2, docker daemon"
    status "DRY-RUN" "Release: ${REL_TAG} (${ASSET_BASE})"
    status "DRY-RUN" "Target directory: ${TARGET_DIR}"
    status "DRY-RUN" "Image: ${APP_IMAGE}"
    status "DRY-RUN" "API URL: http://localhost:${API_PORT}/docs"
    for name in "${REQUIRED_ASSETS[@]}"; do
        sum="$(sum_for "$name" "$SUMS_TEXT")"
        status "DRY-RUN" "Artifact: ${name} from ${ASSET_BASE}/${name} (SHA-256 from SHA256SUMS, expected ${sum:-<from SHA256SUMS>})"
    done
    status "DRY-RUN" "Download SHA256SUMS from ${ASSET_BASE}/SHA256SUMS"
    status "DRY-RUN" "Verify SHA-256 for: docker-compose.yml, qdrant_collections.yaml, env.example"
    status "DRY-RUN" "Generate secrets in .env (values hidden): $(IFS=,; echo "${SECRET_KEYS[*]}")"
    status "DRY-RUN" ".env permissions: 0600"
    status "DRY-RUN" "docker compose --project-directory ${TARGET_DIR} -f docker-compose.yml --profile app pull"
    status "DRY-RUN" "docker compose --project-directory ${TARGET_DIR} -f docker-compose.yml --profile app up -d"
    status "DRY-RUN" "CREATE EXTENSION IF NOT EXISTS vector;"
    status "DRY-RUN" "docker compose run --rm migrate"
    status "DRY-RUN" "docker compose run --rm init-qdrant"
    status "DRY-RUN" "wait GET http://127.0.0.1:${API_PORT}/health/ready (timeout ${READY_TIMEOUT_SECONDS}s)"
    status "DRY-RUN" "bootstrap admin API key (printed once, never stored)"
}

preflight() {
    status "STEP" "Preflight: Docker + Docker Compose v2"
    if [[ "$DRY_RUN" == true ]]; then
        if ! command -v docker >/dev/null 2>&1; then
            status "WARN" "docker not found — a real install would stop here"
        fi
        return 0
    fi
    command -v docker >/dev/null 2>&1 || die 2 "docker is not installed (https://docs.docker.com/get-docker/)"
    docker compose version >/dev/null 2>&1 || die 2 "docker compose v2 is not available (v1 'docker-compose' is unsupported)"
    docker info >/dev/null 2>&1 || die 2 "docker daemon is not running"
    status "PASS" "docker and Docker Compose v2 are available"
}

fetch_artifacts() {
    local name sum url expected actual
    status "STEP" "Downloading and verifying release artifacts"
    mkdir -p "$TARGET_DIR"
    SUMS_TEXT="$(http_get "${ASSET_BASE}/SHA256SUMS")"
    for name in "${REQUIRED_ASSETS[@]}"; do
        sum="$(sum_for "$name" "$SUMS_TEXT")"
        [[ -n "$sum" ]] || die 1 "SHA256SUMS is missing required entry: $name"
    done
    printf '%s\n' "$SUMS_TEXT" > "$TARGET_DIR/SHA256SUMS"

    for name in "${REQUIRED_ASSETS[@]}"; do
        expected="$(sum_for "$name" "$SUMS_TEXT")"
        if [[ -f "$TARGET_DIR/$name" ]]; then
            actual="$(sha256_of "$TARGET_DIR/$name")"
            if [[ "$actual" == "$expected" ]]; then
                status "PASS" "${name} (checksum OK)"
                continue
            fi
            [[ "$UPGRADE" == true ]] || die 1 "$name differs from the release checksum; re-run with --upgrade to replace it"
        fi
        url="${ASSET_BASE}/${name}"
        status "INFO" "Downloading $url"
        http_get "$url" > "$TARGET_DIR/.${name}.part"
        actual="$(sha256_of "$TARGET_DIR/.${name}.part")"
        [[ "$actual" == "$expected" ]] || die 1 "SHA-256 mismatch for $name: expected $expected, got $actual"
        mv "$TARGET_DIR/.${name}.part" "$TARGET_DIR/$name"
        status "PASS" "${name} (SHA-256 verified)"
    done
    status "PASS" "all release artifacts verified (SHA-256)"
}

generate_env() {
    local key existing value generated=""
    status "STEP" "Generating .env secrets"
    for key in "${SECRET_KEYS[@]}"; do
        existing="$(env_value "$key")"
        if [[ -n "$existing" && "$REGENERATE_SECRETS" != true ]]; then
            value="$existing"
        else
            value="$(random_secret)"
            generated="${generated:+${generated}, }${key}"
        fi
        case "$key" in
            POSTGRES_PASSWORD)   POSTGRES_PASSWORD="$value" ;;
            REDIS_PASSWORD)      REDIS_PASSWORD="$value" ;;
            QDRANT_API_KEY)      QDRANT_API_KEY="$value" ;;
            MINIO_ROOT_USER)     MINIO_ROOT_USER="$value" ;;
            MINIO_ROOT_PASSWORD) MINIO_ROOT_PASSWORD="$value" ;;
            MIGRATION_SNAPSHOT_S3_ACCESS_KEY) MIGRATION_SNAPSHOT_S3_ACCESS_KEY="$value" ;;
            MIGRATION_SNAPSHOT_S3_SECRET_KEY) MIGRATION_SNAPSHOT_S3_SECRET_KEY="$value" ;;
            SEARCH_EVENTS_S3_ACCESS_KEY) SEARCH_EVENTS_S3_ACCESS_KEY="$value" ;;
            SEARCH_EVENTS_S3_SECRET_KEY) SEARCH_EVENTS_S3_SECRET_KEY="$value" ;;
            PII_HASH_KEY)        PII_HASH_KEY="$value" ;;
            AUTH_KEY_PEPPER)     AUTH_KEY_PEPPER="$value" ;;
            METRICS_TOKEN)       METRICS_TOKEN="$value" ;;
            GRAFANA_PASSWORD)    GRAFANA_PASSWORD="$value" ;;
        esac
    done

    local tmp="$TARGET_DIR/.env.tmp" line k
    : > "$tmp"
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%$'\r'}"
        if [[ "$line" =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)= ]]; then
            k="${BASH_REMATCH[1]}"
            case "$k" in
                API_PORT)          line="API_PORT=${API_PORT}" ;;
                APP_IMAGE)         line="APP_IMAGE=${APP_IMAGE}" ;;
                APP_PULL_POLICY)   line="APP_PULL_POLICY=always" ;;
                POSTGRES_PASSWORD) line="POSTGRES_PASSWORD=${POSTGRES_PASSWORD}" ;;
                REDIS_PASSWORD)    line="REDIS_PASSWORD=${REDIS_PASSWORD}" ;;
                QDRANT_API_KEY)    line="QDRANT_API_KEY=${QDRANT_API_KEY}" ;;
                MINIO_ROOT_USER)   line="MINIO_ROOT_USER=${MINIO_ROOT_USER}" ;;
                MINIO_ROOT_PASSWORD) line="MINIO_ROOT_PASSWORD=${MINIO_ROOT_PASSWORD}" ;;
                MIGRATION_SNAPSHOT_S3_ACCESS_KEY) line="MIGRATION_SNAPSHOT_S3_ACCESS_KEY=${MIGRATION_SNAPSHOT_S3_ACCESS_KEY}" ;;
                MIGRATION_SNAPSHOT_S3_SECRET_KEY) line="MIGRATION_SNAPSHOT_S3_SECRET_KEY=${MIGRATION_SNAPSHOT_S3_SECRET_KEY}" ;;
                SEARCH_EVENTS_S3_ACCESS_KEY) line="SEARCH_EVENTS_S3_ACCESS_KEY=${SEARCH_EVENTS_S3_ACCESS_KEY}" ;;
                SEARCH_EVENTS_S3_SECRET_KEY) line="SEARCH_EVENTS_S3_SECRET_KEY=${SEARCH_EVENTS_S3_SECRET_KEY}" ;;
                PII_HASH_KEY)      line="PII_HASH_KEY=${PII_HASH_KEY}" ;;
                AUTH_KEY_PEPPER)   line="AUTH_KEY_PEPPER=${AUTH_KEY_PEPPER}" ;;
                METRICS_TOKEN)     line="METRICS_TOKEN=${METRICS_TOKEN}" ;;
                GRAFANA_PASSWORD)  line="GRAFANA_PASSWORD=${GRAFANA_PASSWORD}" ;;
            esac
        fi
        printf '%s\n' "$line" >> "$tmp"
    done < "$TARGET_DIR/env.example"

    for pair in \
        "REDIS_PASSWORD=${REDIS_PASSWORD}" \
        "MINIO_ROOT_USER=${MINIO_ROOT_USER}" \
        "MINIO_ROOT_PASSWORD=${MINIO_ROOT_PASSWORD}" \
        "API_PORT=${API_PORT}" \
        "APP_IMAGE=${APP_IMAGE}" \
        "APP_PULL_POLICY=always" \
        "AUTH_ENABLED=true" \
        "AUTH_ALLOW_ANONYMOUS_DEV=false" \
        "ENVIRONMENT=dev" \
        "DEBUG=false"; do
        k="${pair%%=*}"
        if ! grep -qE "^[[:space:]]*${k}=" "$tmp"; then
            printf '%s\n' "$pair" >> "$tmp"
        fi
    done

    # Preserve extra variables from an existing .env.
    if [[ -f "$TARGET_DIR/.env" ]]; then
        while IFS= read -r line || [[ -n "$line" ]]; do
            if [[ "$line" =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)= ]]; then
                k="${BASH_REMATCH[1]}"
                if ! grep -qE "^[[:space:]]*${k}=" "$tmp"; then
                    printf '%s\n' "$line" >> "$tmp"
                fi
            fi
        done < "$TARGET_DIR/.env"
    fi

    chmod 600 "$tmp" 2>/dev/null || status "WARN" "could not chmod 600 .env; set permissions manually"
    mv "$tmp" "$TARGET_DIR/.env"
    status "PASS" ".env ready (generated: ${generated:-none — existing secrets kept})"
}

dc() {
    docker compose --project-directory "$TARGET_DIR" -f "$TARGET_DIR/docker-compose.yml" --profile app "$@"
}

http_ready() {
    local url="http://127.0.0.1:${API_PORT}/health/ready"
    if command -v curl >/dev/null 2>&1; then
        curl -fsS --max-time 5 "$url" 2>/dev/null || true
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- --timeout=5 "$url" 2>/dev/null || true
    fi
}

initialize_stack() {
    local deadline pg_user pg_db listed created admin_key
    status "STEP" "Pulling and starting the stack (docker compose --profile app up -d)"
    dc pull || die 1 "docker compose pull failed"
    dc up -d --remove-orphans || die 1 "docker compose up failed"
    status "PASS" "containers started"

    status "STEP" "PostgreSQL extensions"
    pg_user="$(env_value POSTGRES_USER postgres)"
    pg_db="$(env_value POSTGRES_DB orlahs)"
    dc exec -T postgres psql -v ON_ERROR_STOP=1 -U "$pg_user" -d "$pg_db" \
        -c "CREATE EXTENSION IF NOT EXISTS vector;" \
        -c "CREATE EXTENSION IF NOT EXISTS pg_trgm;" \
        -c "CREATE EXTENSION IF NOT EXISTS pgcrypto;" >/dev/null || die 1 "could not create PostgreSQL extensions"
    status "PASS" "vector, pg_trgm, pgcrypto available"

    status "STEP" "Database migrations (alembic upgrade head)"
    dc run --rm migrate || die 1 "alembic upgrade head failed"
    status "PASS" "schema is at head"

    status "STEP" "Qdrant collection (qdrant_collections.yaml)"
    dc run --rm init-qdrant || die 1 "init_qdrant.py failed"
    status "PASS" "collection matches qdrant_collections.yaml"

    status "STEP" "Waiting for GET /health/ready on port ${API_PORT} (timeout ${READY_TIMEOUT_SECONDS}s)"
    deadline=$(( $(date +%s) + READY_TIMEOUT_SECONDS ))
    while [[ $(date +%s) -lt $deadline ]]; do
        if [[ -n "$(http_ready)" ]]; then
            status "PASS" "/health/ready answered OK"
            break
        fi
        sleep 3
    done
    [[ $(date +%s) -lt $deadline ]] || die 1 "/health/ready did not answer within ${READY_TIMEOUT_SECONDS}s; inspect: dc logs --tail=50 api"

    status "STEP" "Bootstrapping admin API key (PS-01)"
    listed="$(dc run --rm --no-deps api oriahs-manage-api-keys list)"
    if printf '%s\n' "$listed" | awk -F'\t' 'NR>1 && $2=="admin" && $7=="true" {found=1} END {exit !found}'; then
        status "INFO" "active admin API key already exists (not rotated, not displayed)"
        ADMIN_KEY=""
        return 0
    fi
    created="$(dc run --rm --no-deps api oriahs-manage-api-keys create --role admin --name bootstrap-admin)"
    ADMIN_KEY="$(printf '%s\n' "$created" | sed -n 's/^API key (shown once; store it securely):[[:space:]]*\([^[:space:]]*\).*/\1/p' | head -n 1)"
    [[ -n "$ADMIN_KEY" ]] || die 1 "could not extract generated admin API key from CLI output"
}

main() {
    resolve_release
    APP_IMAGE="${IMAGE:-ghcr.io/$(echo "${REPO%%/*}" | tr '[:upper:]' '[:lower:]')/oriahs:${REL_VERSION}}"
    status "INFO" "OriaHS installer — version ${REL_VERSION}, repo ${REPO}, dir ${TARGET_DIR}, non-interactive: ${NON_INTERACTIVE}"

    if [[ "$DRY_RUN" == true ]]; then
        SUMS_TEXT="$(http_get "${ASSET_BASE}/SHA256SUMS")"
        print_plan
        return 0
    fi

    fetch_artifacts
    preflight
    generate_env

    if [[ "$NO_START" == true ]]; then
        status "PASS" "--no-start: files prepared, containers not started"
        status "INFO" "Next: docker compose --project-directory ${TARGET_DIR} -f docker-compose.yml --profile app up -d"
        return 0
    fi

    initialize_stack
    status "PASS" "stack is up"
    printf '  API         http://localhost:%s/docs\n' "$API_PORT"
    printf '  Version     %s (%s)\n' "$REL_VERSION" "$APP_IMAGE"
    printf '  Directory   %s\n' "$TARGET_DIR"
    if [[ -n "${ADMIN_KEY:-}" ]]; then
        printf '  Admin API key (shown ONCE; store it securely, it is not saved):\n'
        printf '  %s\n' "$ADMIN_KEY"
    else
        printf '  Admin API key: existing active key in PostgreSQL (not displayed)\n'
    fi
    printf '  Stop:       docker compose --profile app down -v\n'
}

main "$@"
