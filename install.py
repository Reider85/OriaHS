#!/usr/bin/env python3
"""One-file OriaHS installer (PS-15) - Python 3.11+, standard library only.

Downloads pinned artifacts from a GitHub Release, verifies SHA-256 checksums,
generates random secrets in ``.env``, and boots the GHCR stack with Docker
Compose v2. All three installers (install.py / install.sh / install.ps1) share
the same flags, steps and exit codes; see docs/installer.md.

Usage:
    python install.py [--version 0.1.0] [--dir ~/.oriahs] [--api-port 8000]
                      [--non-interactive] [--dry-run] [--no-start]
                      [--image ghcr.io/owner/oriahs:tag] [--upgrade]
                      [--repo Reider85/OriaHS]

Exit codes:
    0 - success (or dry-run plan printed)
    1 - runtime error (download, checksum, docker, readiness)
    2 - invalid arguments or unmet preflight
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

DEFAULT_REPO = "Reider85/OriaHS"
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
TAG_RE = re.compile(r"^v\d+\.\d+\.\d+$")
CHECKSUM_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?([A-Za-z0-9_.-]+)$")
KEY_LINE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
API_KEY_RE = re.compile(r"^API key \(shown once; store it securely\):\s*(\S+)", re.MULTILINE)

REQUIRED_ASSETS = ("docker-compose.yml", "qdrant_collections.yaml", "env.example")
SECRET_KEYS = (
    "POSTGRES_PASSWORD",
    "REDIS_PASSWORD",
    "QDRANT_API_KEY",
    "MINIO_ROOT_USER",
    "MINIO_ROOT_PASSWORD",
    "MIGRATION_SNAPSHOT_S3_ACCESS_KEY",
    "MIGRATION_SNAPSHOT_S3_SECRET_KEY",
    "SEARCH_EVENTS_S3_ACCESS_KEY",
    "SEARCH_EVENTS_S3_SECRET_KEY",
    "PII_HASH_KEY",
    "AUTH_KEY_PEPPER",
    "METRICS_TOKEN",
    "GRAFANA_PASSWORD",
)
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
READY_TIMEOUT_SECONDS = 300
USER_AGENT = "oriahs-installer/1.0"


class InstallerError(Exception):
    """Installer failure carrying the process exit code."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Release:
    tag: str
    version: str
    asset_base: str
    checksums_url: str


def status(kind: str, message: str) -> None:
    """Print a parity status line shared by all three installers."""
    print(f"[{kind}] {message}", flush=True)


def require_https_or_loopback(url: str, allow_loopback_http: bool) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "https":
        return
    if (
        allow_loopback_http
        and parsed.scheme == "http"
        and (parsed.hostname or "").lower() in LOOPBACK_HOSTS
    ):
        return
    raise InstallerError(f"refusing non-HTTPS URL: {url}")


def http_get(url: str, allow_loopback_http: bool = False) -> bytes:
    """Fetch a URL, rejecting HTTPS downgrade redirects."""
    require_https_or_loopback(url, allow_loopback_http)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            require_https_or_loopback(response.geturl(), allow_loopback_http)
            return response.read()
    except (urllib.error.URLError, OSError) as exc:
        raise InstallerError(f"download failed for {url}: {exc}") from exc


def api_base_url() -> str:
    return os.environ.get("ORIAHS_API_BASE", "https://api.github.com").rstrip("/")


def asset_base_url(repo: str, tag: str) -> str:
    override = os.environ.get("ORIAHS_DOWNLOAD_BASE", "").strip().rstrip("/")
    return override or f"https://github.com/{repo}/releases/download/{tag}"


def verify_repository_url(url: str, repo: str) -> None:
    """Ensure GitHub API metadata belongs to the expected repository."""
    expected = f"https://github.com/{repo}/"
    if not url.lower().startswith(expected.lower()):
        raise InstallerError(f"release metadata does not belong to {repo}: {url}")


def resolve_release(repo: str, version: str | None, dry_run: bool) -> Release:
    """Resolve `latest` or an explicit semver tag through the GitHub API."""
    base = api_base_url()
    if not version or version == "latest":
        url = f"{base}/repos/{repo}/releases/latest"
        label = "latest stable release"
    else:
        raw = version[1:] if version.startswith("v") else version
        if not VERSION_RE.fullmatch(raw):
            raise InstallerError(f"invalid --version {version!r}; expected X.Y.Z or vX.Y.Z", 2)
        url = f"{base}/repos/{repo}/releases/tags/v{raw}"
        label = f"v{raw}"

    status("STEP", f"Resolving {label} for {repo}")
    raw_body = http_get(url, allow_loopback_http=dry_run)
    try:
        data = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InstallerError(f"invalid GitHub API response from {url}: {exc}") from exc
    if not isinstance(data, dict):
        raise InstallerError(f"unexpected GitHub API response from {url}")

    html_url = str(data.get("html_url") or "")
    if html_url:
        verify_repository_url(html_url, repo)
    tag = str(data.get("tag_name") or "")
    if not TAG_RE.fullmatch(tag):
        raise InstallerError(f"release tag is not a stable semver tag: {tag!r}")

    asset_base = asset_base_url(repo, tag)
    require_https_or_loopback(asset_base, allow_loopback_http=dry_run)
    return Release(
        tag=tag,
        version=tag[1:],
        asset_base=asset_base,
        checksums_url=f"{asset_base}/SHA256SUMS",
    )


def parse_checksums(text: str) -> dict[str, str]:
    """Parse a sha256sum-formatted SHA256SUMS file."""
    sums: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip().replace("\r", "")
        if not line or line.startswith("#"):
            continue
        match = CHECKSUM_RE.fullmatch(line)
        if not match:
            raise InstallerError(f"malformed SHA256SUMS line: {line!r}")
        digest, filename = match.group(1).lower(), match.group(2)
        if filename in sums:
            raise InstallerError(f"duplicate SHA256SUMS entry: {filename}")
        sums[filename] = digest
    return sums


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_sha256(path: Path, expected: str) -> None:
    actual = file_sha256(path)
    if not hmac.compare_digest(actual, expected.lower()):
        raise InstallerError(f"SHA-256 mismatch for {path.name}: expected {expected}, got {actual}")


def fetch_artifacts(
    target_dir: Path, release: Release, allow_loopback_http: bool, upgrade: bool
) -> None:
    """Download and verify every required release artifact."""
    status("STEP", f"Verifying release artifacts ({release.tag})")
    sums_text = http_get(release.checksums_url, allow_loopback_http).decode("utf-8")
    sums = parse_checksums(sums_text)
    missing = [name for name in REQUIRED_ASSETS if name not in sums]
    if missing:
        raise InstallerError(f"SHA256SUMS is missing required entries: {', '.join(missing)}")

    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "SHA256SUMS").write_text(sums_text, encoding="utf-8")

    for name in REQUIRED_ASSETS:
        expected = sums[name]
        destination = target_dir / name
        if destination.is_file() and check_sha256_safe(destination, expected):
            status("PASS", f"{name} (checksum OK)")
            continue
        if destination.is_file() and not upgrade:
            raise InstallerError(
                f"{name} differs from the release checksum; re-run with --upgrade to replace it"
            )
        url = f"{release.asset_base}/{name}"
        status("INFO", f"Downloading {url}")
        data = http_get(url, allow_loopback_http)
        part = target_dir / f".{name}.part"
        part.write_bytes(data)
        check_sha256(part, expected)
        part.replace(destination)
        status("PASS", f"{name} (SHA-256 verified)")


def check_sha256_safe(path: Path, expected: str) -> bool:
    return hmac.compare_digest(file_sha256(path), expected.lower())


def new_secret() -> str:
    """64 URL-safe characters (~384 bits of entropy)."""
    return secrets.token_urlsafe(48)


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        match = KEY_LINE_RE.match(line)
        if match:
            values[match.group(1)] = match.group(2).strip()
    return values


def restrict_env_permissions(path: Path) -> None:
    """chmod 600 on POSIX; ACL to current user on Windows (best-effort)."""
    try:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        return
    except (NotImplementedError, OSError, PermissionError):
        pass
    try:
        username = os.environ.get("USERNAME") or os.environ.get("USER")
        if not username:
            raise OSError("cannot determine current user")
        result = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{username}:(F)"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise OSError(result.stderr.strip() or "icacls failed")
        status("PASS", ".env permissions restricted with icacls")
    except (FileNotFoundError, OSError) as exc:
        status("WARN", f"could not restrict .env permissions: {exc}; set them manually")


def build_env(
    template: str,
    existing: dict[str, str],
    api_port: int,
    image: str,
    regenerate_secrets: bool,
) -> tuple[str, list[str]]:
    """Merge the env template with existing secrets; never rotate existing ones."""
    generated: list[str] = []
    overrides = {"API_PORT": str(api_port), "APP_IMAGE": image, "APP_PULL_POLICY": "always"}
    secret_set = set(SECRET_KEYS)
    result: dict[str, str] = {}
    order: list[str] = []

    def put(key: str, value: str) -> None:
        if key not in result:
            order.append(key)
        result[key] = value

    for line in template.splitlines():
        match = KEY_LINE_RE.match(line)
        if not match:
            continue
        key, current = match.group(1), match.group(2).strip()
        if key in overrides:
            put(key, overrides.pop(key))
        elif key in secret_set:
            if existing.get(key) and not regenerate_secrets:
                put(key, existing[key])
            else:
                put(key, new_secret())
                generated.append(key)
        elif key in existing and existing[key]:
            put(key, existing[key])
        else:
            put(key, current)

    # Keys absent from the template (or added by a newer release) come last.
    for key in ("REDIS_PASSWORD", "MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"):
        if key not in result:
            if existing.get(key) and not regenerate_secrets:
                put(key, existing[key])
            else:
                put(key, new_secret())
                generated.append(key)
    for key, value in overrides.items():
        put(key, value)
    defaults = {
        "AUTH_ENABLED": "true",
        "AUTH_ALLOW_ANONYMOUS_DEV": "false",
        "ENVIRONMENT": "dev",
        "DEBUG": "false",
    }
    for key, value in defaults.items():
        if key not in result:
            put(key, value)
    # Preserve user-defined keys not present in the template.
    for key, value in existing.items():
        if key not in result:
            put(key, value)

    lines = [f"{key}={result[key]}" for key in order]
    return "\n".join(lines) + "\n", generated


def write_env(path: Path, content: str) -> None:
    if os.name == "posix":
        os.umask(0o077)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        restrict_env_permissions(path)
    else:
        path.write_text(content, encoding="utf-8")
        restrict_env_permissions(path)


def run_command(args: list[str], capture: bool = False, check: bool = True) -> str:
    """Run a local command; never pass secrets on the command line."""
    try:
        result = subprocess.run(
            args,
            capture_output=capture,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise InstallerError(f"command not found: {args[0]} ({exc})") from exc
    if check and result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() if capture else ""
        hint = f": {detail}" if detail else ""
        raise InstallerError(f"command failed (exit {result.returncode}): {' '.join(args)}{hint}")
    return (result.stdout or "") if capture else ""


def preflight(dry_run: bool) -> None:
    status("STEP", "Preflight: Docker + Docker Compose v2")
    if dry_run:
        if not shutil.which("docker"):
            status("WARN", "docker not found - a real install would stop here")
        return
    if not shutil.which("docker"):
        raise InstallerError("docker is not installed (https://docs.docker.com/get-docker/)", 2)
    run_command(["docker", "compose", "version"])
    run_command(["docker", "info"])
    status("PASS", "docker and Docker Compose v2 are available")


def compose_args(target_dir: Path, extra: list[str]) -> list[str]:
    return [
        "docker",
        "compose",
        "--project-directory",
        str(target_dir),
        "-f",
        str(target_dir / "docker-compose.yml"),
        "--profile",
        "app",
        *extra,
    ]


def wait_for_readiness(target_dir: Path, api_port: int, timeout: int) -> None:
    status("STEP", f"Waiting for GET /health/ready on port {api_port} (timeout {timeout}s)")
    url = f"http://127.0.0.1:{api_port}/health/ready"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                if response.status == 200:
                    status("PASS", f"/health/ready: {response.read().decode('utf-8', 'replace')}")
                    return
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(3)
    raise InstallerError(
        f"/health/ready did not answer within {timeout}s; "
        f"inspect logs with: docker compose --project-directory {target_dir} "
        "-f docker-compose.yml --profile app logs --tail=50 api"
    )


def bootstrap_admin_key(target_dir: Path) -> str | None:
    """Create one bootstrap admin key if none exists; returns plaintext once."""
    status("STEP", "Bootstrapping admin API key (PS-01)")
    listed = run_command(
        compose_args(
            target_dir, ["run", "--rm", "--no-deps", "api", "oriahs-manage-api-keys", "list"]
        ),
        capture=True,
    )
    for line in listed.splitlines()[1:]:
        cols = line.split("\t")
        if len(cols) >= 7 and cols[1] == "admin" and cols[6] == "true":
            status("INFO", "active admin API key already exists (not rotated, not displayed)")
            return None
    created = run_command(
        compose_args(
            target_dir,
            [
                "run",
                "--rm",
                "--no-deps",
                "api",
                "oriahs-manage-api-keys",
                "create",
                "--role",
                "admin",
                "--name",
                "bootstrap-admin",
            ],
        ),
        capture=True,
    )
    match = API_KEY_RE.search(created)
    if not match:
        raise InstallerError("could not extract generated admin API key from CLI output")
    return match.group(1)


def initialize_stack(target_dir: Path, api_port: int, timeout: int) -> str | None:
    status("STEP", "Pulling and starting the stack (docker compose --profile app up -d)")
    run_command(compose_args(target_dir, ["pull"]))
    run_command(compose_args(target_dir, ["up", "-d", "--remove-orphans"]))
    status("PASS", "containers started")

    status("STEP", "PostgreSQL extensions")
    env_values = read_env(target_dir / ".env")
    pg_user = env_values.get("POSTGRES_USER") or "postgres"
    pg_db = env_values.get("POSTGRES_DB") or "orlahs"
    run_command(
        compose_args(
            target_dir,
            [
                "exec",
                "-T",
                "postgres",
                "psql",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                pg_user,
                "-d",
                pg_db,
                "-c",
                "CREATE EXTENSION IF NOT EXISTS vector;",
                "-c",
                "CREATE EXTENSION IF NOT EXISTS pg_trgm;",
                "-c",
                "CREATE EXTENSION IF NOT EXISTS pgcrypto;",
            ],
        )
    )
    status("PASS", "vector, pg_trgm, pgcrypto available")

    status("STEP", "Database migrations (alembic upgrade head)")
    run_command(compose_args(target_dir, ["run", "--rm", "migrate"]))
    status("PASS", "schema is at head")

    status("STEP", "Qdrant collection (qdrant_collections.yaml)")
    run_command(compose_args(target_dir, ["run", "--rm", "init-qdrant"]))
    status("PASS", "collection matches qdrant_collections.yaml")

    wait_for_readiness(target_dir, api_port, timeout)
    return bootstrap_admin_key(target_dir)


def print_plan(
    release: Release, target_dir: Path, image: str, api_port: int, sums_text: str
) -> None:
    status("STEP", "Dry-run plan (no disk or network changes)")
    status("DRY-RUN", "Preflight: check docker, docker compose v2, docker daemon")
    status("DRY-RUN", f"Release: {release.tag} ({release.asset_base})")
    status("DRY-RUN", f"Target directory: {target_dir}")
    status("DRY-RUN", f"Image: {image}")
    status("DRY-RUN", f"API URL: http://localhost:{api_port}/docs")
    sums = parse_checksums(sums_text)
    for name in REQUIRED_ASSETS:
        expected = sums.get(name, "<from SHA256SUMS>")
        status(
            "DRY-RUN",
            f"Artifact: {name} from {release.asset_base}/{name} "
            f"(SHA-256 from SHA256SUMS, expected {expected})",
        )
    status("DRY-RUN", f"Download SHA256SUMS from {release.checksums_url}")
    status("DRY-RUN", f"Verify SHA-256 for: {', '.join(REQUIRED_ASSETS)}")
    status("DRY-RUN", f"Generate secrets in .env (values hidden): {', '.join(SECRET_KEYS)}")
    status("DRY-RUN", ".env permissions: 0600")
    status(
        "DRY-RUN",
        f"docker compose --project-directory {target_dir} -f docker-compose.yml --profile app pull",
    )
    status(
        "DRY-RUN",
        f"docker compose --project-directory {target_dir} -f docker-compose.yml --profile app up -d",
    )
    status("DRY-RUN", "CREATE EXTENSION IF NOT EXISTS vector;")
    status("DRY-RUN", "docker compose run --rm migrate")
    status("DRY-RUN", "docker compose run --rm init-qdrant")
    status(
        "DRY-RUN",
        f"wait GET http://127.0.0.1:{api_port}/health/ready (timeout {READY_TIMEOUT_SECONDS}s)",
    )
    status("DRY-RUN", "bootstrap admin API key (printed once, never stored)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="One-file OriaHS installer (PS-15)")
    parser.add_argument(
        "--version", default="latest", help="release version X.Y.Z (default: latest)"
    )
    parser.add_argument(
        "--dir", default="~/.oriahs", help="installation directory (default: ~/.oriahs)"
    )
    parser.add_argument("--api-port", type=int, default=8000, help="API host port (default: 8000)")
    parser.add_argument("--non-interactive", action="store_true", help="never prompt")
    parser.add_argument("--dry-run", action="store_true", help="print plan without changes")
    parser.add_argument("--no-start", action="store_true", help="prepare files only, do not start")
    parser.add_argument("--image", default=None, help="override the GHCR application image")
    parser.add_argument(
        "--upgrade", action="store_true", help="refresh release artifacts and image"
    )
    parser.add_argument(
        "--regenerate-secrets", action="store_true", help="rotate secrets in .env (explicit only)"
    )
    parser.add_argument(
        "--repo", default=None, help="GitHub repo owner/name (default: Reider85/OriaHS)"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        repo = args.repo or os.environ.get("ORIAHS_REPO") or DEFAULT_REPO
        if not REPO_RE.fullmatch(repo):
            raise InstallerError(f"invalid --repo {repo!r}; expected owner/name", 2)
        if not 1 <= args.api_port <= 65535:
            raise InstallerError(f"invalid --api-port {args.api_port}; expected 1..65535", 2)
        if args.image and re.search(r"\s", args.image):
            raise InstallerError("invalid --image (whitespace is not allowed)", 2)

        target_dir = Path(args.dir).expanduser().resolve()
        release = resolve_release(repo, args.version, args.dry_run)
        owner_lower = repo.split("/", 1)[0].lower()
        image = args.image or f"ghcr.io/{owner_lower}/oriahs:{release.version}"

        status(
            "INFO",
            f"OriaHS installer - version {release.version}, repo {repo}, dir {target_dir}, "
            f"non-interactive: {args.non_interactive}",
        )
        if args.dry_run:
            sums_text = http_get(release.checksums_url, allow_loopback_http=True).decode("utf-8")
            print_plan(release, target_dir, image, args.api_port, sums_text)
            return 0

        status("STEP", "Downloading and verifying release artifacts")
        fetch_artifacts(target_dir, release, allow_loopback_http=False, upgrade=args.upgrade)
        status("PASS", "all release artifacts verified (SHA-256)")
        preflight(dry_run=False)

        status("STEP", "Generating .env secrets")
        template = (target_dir / "env.example").read_text(encoding="utf-8")
        env_text, generated = build_env(
            template,
            read_env(target_dir / ".env"),
            args.api_port,
            image,
            args.regenerate_secrets,
        )
        write_env(target_dir / ".env", env_text)
        status(
            "PASS",
            f".env ready (generated: {', '.join(generated) or 'none - existing secrets kept'})",
        )

        if args.no_start:
            status("PASS", "--no-start: files prepared, containers not started")
            status(
                "INFO",
                f"Next: docker compose --project-directory {target_dir} -f docker-compose.yml --profile app up -d",
            )
            return 0

        admin_key = initialize_stack(target_dir, args.api_port, READY_TIMEOUT_SECONDS)
        status("PASS", "stack is up")
        print(f"  API         http://localhost:{args.api_port}/docs")
        print(f"  Version     {release.version} ({image})")
        print(f"  Directory   {target_dir}")
        if admin_key:
            print("  Admin API key (shown ONCE; store it securely, it is not saved):")
            print(f"  {admin_key}")
        else:
            print("  Admin API key: existing active key in PostgreSQL (not displayed)")
        print("  Stop:       docker compose --profile app down -v")
        return 0
    except InstallerError as exc:
        status("FAIL", str(exc))
        return exc.code
    except KeyboardInterrupt:
        status("FAIL", "interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
