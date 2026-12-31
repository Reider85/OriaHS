#!/usr/bin/env python3
"""PS-20 unified Stage Definition of Done gate.

Runs the fast stage gate by default and every mandatory check with ``--full``.
Both ``scripts/run_dod_check_stage.sh`` and ``scripts/run_dod_check_stage.ps1``
delegate to this stdlib-only orchestrator to guarantee Windows/POSIX parity.

Usage:
    python scripts/stage_dod_gate.py [--full] [--e2e] [--chaos]
                                     [--skip-docker] [--json]
                                     [--report reports/stage-dod.json]

Exit codes: 0 - passed/skipped only, 1 - at least one failed stage, 2 - usage error.
Reports and logs are written under ``reports/stage-dod/`` (gitignored); no secrets
or environment values are stored.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
LINT_PATHS = ("app", "oriahs", "tests", "scripts", "install.py")
REQUIRED_FILES = (
    "README.md",
    "AGENTS.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "CHANGELOG.md",
    "LICENSE",
    "pyproject.toml",
    "alembic.ini",
    "install.py",
    "install.sh",
    "install.ps1",
    "docker-compose.yml",
    "analitics/BACKLOG.md",
    "analitics/PROD-STAGE-PROMPTS.md",
    "docs/stage_dod.md",
    ".github/workflows/stage-dod.yml",
)
REQUIRED_COMPOSE_SERVICES = ("postgres", "qdrant", "redis", "api")
MIGRATION_IMAGE_ENV = "STAGE_MIGRATION_IMAGE"
DEFAULT_MIGRATION_IMAGE = "pgvector/pgvector:pg16"
EPHEMERAL_PG_PASSWORD = "stage-dod-ephemeral"  # noqa: S105 - disposable test container only
PROD_ENVIRONMENTS = {"prod", "production"}


@dataclass(frozen=True)
class Options:
    """Parsed CLI options for the stage gate."""

    full: bool = False
    e2e: bool = False
    chaos: bool = False
    skip_docker: bool = False
    json_output: bool = False
    report: Path | None = None


@dataclass
class StageResult:
    """Outcome of one stage (or a skipped optional stage)."""

    name: str
    status: str  # passed | failed | skipped
    duration_seconds: float = 0.0
    reason: str = ""
    details: list[str] = field(default_factory=list)


def build_parser() -> argparse.ArgumentParser:
    """CLI parser for the stage gate."""
    parser = argparse.ArgumentParser(description="OriaHS Production Stage DoD gate (PS-20)")
    parser.add_argument("--full", action="store_true", help="Run every stage incl. slow/e2e/chaos")
    parser.add_argument("--e2e", action="store_true", help="Enable the e2e stage")
    parser.add_argument("--chaos", action="store_true", help="Enable the chaos stage")
    parser.add_argument(
        "--skip-docker",
        action="store_true",
        help="Skip Docker-dependent stages (cannot be combined with --full)",
    )
    parser.add_argument(
        "--json", action="store_true", dest="json_output", help="Print JSON summary"
    )
    parser.add_argument("--report", type=Path, default=None, help="Write JSON report to this path")
    return parser


def parse_options(argv: Sequence[str] | None = None) -> Options:
    """Parse and validate CLI options."""
    parser = build_parser()
    ns = parser.parse_args(argv)
    if ns.full and ns.skip_docker:
        parser.error("--full cannot be combined with --skip-docker")
    return Options(
        full=ns.full,
        e2e=ns.e2e,
        chaos=ns.chaos,
        skip_docker=ns.skip_docker,
        json_output=ns.json_output,
        report=ns.report,
    )


def format_table(results: Sequence[StageResult]) -> str:
    """Render the final passed/failed/skipped summary table."""
    lines = [
        "## Stage DoD gate summary",
        "",
        "| Stage | Status | Duration (s) | Details |",
        "| --- | --- | ---: | --- |",
    ]
    for item in results:
        detail = (item.reason + ("; " + "; ".join(item.details) if item.details else "")).replace(
            "|", "\\|"
        )
        lines.append(
            f"| {item.name} | {item.status.upper()} | {item.duration_seconds:.2f} | {detail} |"
        )
    counts = {
        status: sum(1 for item in results if item.status == status)
        for status in ("passed", "failed", "skipped")
    }
    lines.append("")
    lines.append("Totals: {passed} passed, {failed} failed, {skipped} skipped".format(**counts))
    return "\n".join(lines)


def version_from_source(root: Path) -> str:
    """Read the single source of version from ``app/__init__.py``."""
    text = (root / "app" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"', text)
    if match is None:
        raise ValueError("cannot determine __version__ from app/__init__.py")
    return match.group(1)


def validate_build_artifacts(dist_dir: Path, version: str) -> list[str]:
    """Check that wheel/sdist exist and carry the required PS-13 package data."""
    files = sorted(dist_dir.iterdir()) if dist_dir.is_dir() else []
    wheels = [p for p in files if p.name.startswith(f"oriahs-{version}-") and p.suffix == ".whl"]
    sdists = [
        p for p in files if p.name.startswith(f"oriahs-{version}") and p.name.endswith(".tar.gz")
    ]
    problems: list[str] = []
    if len(wheels) != 1:
        problems.append(f"expected exactly one wheel for {version}, found {len(wheels)}")
    if len(sdists) != 1:
        problems.append(f"expected exactly one sdist for {version}, found {len(sdists)}")
    if wheels:
        with zipfile.ZipFile(wheels[0]) as archive:
            names = set(archive.namelist())
            required = (
                "app/main.py",
                "oriahs/__init__.py",
                "oriahs/qdrant_collections.yaml",
                "oriahs/data/alembic.ini",
                "oriahs/data/alembic/env.py",
            )
            for name in required:
                if name not in names:
                    problems.append(f"wheel missing {name}")
            metadata = next((n for n in names if n.endswith(".dist-info/METADATA")), None)
            if metadata is None:
                problems.append("wheel missing .dist-info/METADATA")
            else:
                meta = archive.read(metadata).decode("utf-8", errors="replace")
                if f"Version: {version}" not in meta or "Name: oriahs" not in meta:
                    problems.append("wheel metadata name/version mismatch")
    if sdists:
        with tarfile.open(sdists[0], "r:gz") as archive:
            names = set(archive.getnames())
            for name in ("pyproject.toml", "README.md", "LICENSE", "install.py"):
                if not any(entry.endswith(f"/{name}") or entry == name for entry in names):
                    problems.append(f"sdist missing {name}")
    return problems


def find_bash() -> str | None:
    """Find a usable bash executable (skip the Windows WSL launcher)."""
    candidates: list[str] = []
    if os.name == "nt":
        candidates.extend(
            (
                r"C:\Program Files\Git\bin\bash.exe",
                r"C:\Program Files\Git\usr\bin\bash.exe",
            )
        )
    which = shutil.which("bash")
    if which:
        candidates.append(which)
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen or not Path(candidate).is_file():
            continue
        seen.add(candidate)
        try:
            probe = subprocess.run(
                [candidate, "-c", "echo ok"],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0 and probe.stdout.strip() == "ok":
            return candidate
    return None


def find_powershell() -> str | None:
    """Find a PowerShell executable (pwsh preferred, Windows PowerShell fallback)."""
    for name in ("pwsh", "powershell", "powershell.exe"):
        found = shutil.which(name)
        if found:
            return found
    return None


def dotenv_env_value(root: Path, key: str) -> str | None:
    """Read one key from .env without loading or exposing secrets."""
    env_file = root / ".env"
    if not env_file.is_file():
        return None
    for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].lstrip()
        name, sep, raw = stripped.partition("=")
        if sep and name.strip() == key:
            return raw.strip().strip("\"'")
    return None


class StageGate:
    """Executes every PS-20 stage and collects a machine-readable summary."""

    def __init__(self, options: Options, *, root: Path = ROOT, reports_dir: Path) -> None:
        self.options = options
        self.root = root
        self.reports_dir = reports_dir
        self.reports_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _uv(*args: str) -> list[str]:
        return ["uv", "run", *args]

    def _log_path(self, name: str) -> Path:
        return self.reports_dir / f"{name}.log"

    def _display_path(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return path.as_posix()

    def _run(
        self,
        cmd: Sequence[str],
        *,
        log: Path | None = None,
        env: dict[str, str] | None = None,
        append: bool = False,
    ) -> int:
        """Run a subprocess, tee output to stderr and the stage log."""
        process_env = os.environ.copy()
        if env:
            process_env.update(env)
        prefix = f"[cmd] {' '.join(cmd)}\n"
        try:
            if log is not None:
                with log.open("a" if append else "w", encoding="utf-8") as handle:
                    handle.write(prefix)
                    handle.flush()
                    with subprocess.Popen(
                        list(cmd),
                        cwd=self.root,
                        env=process_env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    ) as proc:
                        assert proc.stdout is not None
                        for line in proc.stdout:
                            sys.stderr.write(line)
                            handle.write(line)
                        proc.stdout.close()
                        code = proc.wait()
            else:
                with subprocess.Popen(
                    list(cmd),
                    cwd=self.root,
                    env=process_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                ) as proc:
                    assert proc.stdout is not None
                    for line in proc.stdout:
                        sys.stderr.write(line)
                    proc.stdout.close()
                    code = proc.wait()
        except OSError as exc:
            sys.stderr.write(f"[cmd error] {exc}\n")
            return 127
        return code

    def _commands(
        self,
        name: str,
        commands: Sequence[tuple[str, list[str]]],
        *,
        env: dict[str, str] | None = None,
        log_name: str | None = None,
    ) -> StageResult:
        log = self._log_path(log_name or name)
        for index, (label, cmd) in enumerate(commands):
            code = self._run(cmd, log=log, env=env, append=index > 0)
            if code != 0:
                return StageResult(
                    name,
                    "failed",
                    reason=f"{label} failed (exit {code})",
                    details=[f"log: {self._display_path(log)}"],
                )
        return StageResult(name, "passed", reason=", ".join(label for label, _ in commands))

    def _junit_gate(self, name: str, reports: Sequence[Path], label: str) -> StageResult:
        if not reports:
            return StageResult(name, "failed", reason=f"no JUnit reports for {label}")
        cmd = self._uv(
            "python",
            "scripts/ci_junit_gate.py",
            *(self._display_path(path) for path in reports),
            "--label",
            label,
            "--min-passed",
            "1",
        )
        return self._commands(name, [(f"{label} junit gate", cmd)], log_name=f"{name}-gate")

    def _docker_ok(self) -> bool:
        try:
            probe = subprocess.run(
                ["docker", "info", "--format", "{{.Server.Version}}"],
                cwd=self.root,
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return probe.returncode == 0 and bool(probe.stdout.strip())

    def _compose_running_services(self) -> set[str]:
        try:
            probe = subprocess.run(
                ["docker", "compose", "ps", "--format", "json"],
                cwd=self.root,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            return set()
        if probe.returncode != 0:
            return set()
        running: set[str] = set()
        for line in probe.stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            service = data.get("Service")
            state = str(data.get("State", "")).lower()
            status = str(data.get("Status", "")).lower()
            if service and (state == "running" or status.startswith("up")):
                running.add(str(service))
        return running

    def _api_base_url(self) -> str:
        for key in ("STAGE_API_BASE_URL", "CHAOS_API_BASE_URL", "API_BASE_URL"):
            value = os.environ.get(key)
            if value:
                return value.rstrip("/")
        port = os.environ.get("API_PORT") or dotenv_env_value(self.root, "API_PORT") or "8000"
        return f"http://localhost:{port}"

    def _api_ready(self, base_url: str) -> bool:
        target = f"{base_url}/health/ready"
        try:
            with urlopen(target, timeout=5) as response:  # noqa: S310 - local non-prod stack only
                return response.status < 400
        except (OSError, URLError, ValueError):
            return False

    def _stack_ready(self) -> tuple[bool, str]:
        if not self._docker_ok():
            return False, "Docker daemon unavailable"
        running = self._compose_running_services()
        missing = sorted(set(REQUIRED_COMPOSE_SERVICES) - running)
        if missing:
            return False, f"compose services not running: {', '.join(missing)}"
        base_url = self._api_base_url()
        if not self._api_ready(base_url):
            return False, f"API not ready at {base_url}"
        return True, f"non-prod stack ready at {base_url}"

    def _skip_or_fail(self, name: str, reason: str, *, need_docker: bool = False) -> StageResult:
        if self.options.full:
            return StageResult(name, "failed", reason=f"{reason} (required by --full)")
        if need_docker and self.options.skip_docker:
            return StageResult(name, "skipped", reason=f"{reason} (--skip-docker)")
        return StageResult(name, "skipped", reason=f"WARNING: {reason}")

    def _docker_prerequisite(self, name: str) -> StageResult | None:
        if self.options.skip_docker:
            return StageResult(name, "skipped", reason="--skip-docker")
        if not self._docker_ok():
            return self._skip_or_fail(name, "Docker daemon unavailable", need_docker=True)
        return None

    def _record(self, name: str, action: Callable[[], StageResult]) -> StageResult:
        started = time.monotonic()
        try:
            result = action()
        except Exception as exc:  # noqa: BLE001 - report stage errors without aborting the gate
            result = StageResult(name, "failed", reason=f"{type(exc).__name__}: {exc}")
        result.duration_seconds = round(time.monotonic() - started, 2)
        sys.stderr.write(f"[{result.status.upper()}] {name}: {result.reason}\n")
        return result

    def check_env(self) -> StageResult:
        """Refuse to run against prod environments or prod secrets."""
        prod_keys: list[str] = []
        for key in ("ENVIRONMENT", "CHAOS_ENVIRONMENT"):
            for source, value in (
                ("env", os.environ.get(key)),
                (".env", dotenv_env_value(self.root, key)),
            ):
                if value and value.strip().lower() in PROD_ENVIRONMENTS:
                    prod_keys.append(f"{key}({source})")
        if prod_keys:
            return StageResult(
                "env",
                "failed",
                reason=f"refusing to run stage gate against prod: {', '.join(prod_keys)}",
            )
        return StageResult("env", "passed", reason="non-prod guard OK")

    def stage_lint(self) -> StageResult:
        return self._commands(
            "lint",
            [
                ("ruff check", self._uv("ruff", "check", *LINT_PATHS)),
                ("ruff format --check", self._uv("ruff", "format", "--check", *LINT_PATHS)),
            ],
        )

    def stage_typecheck(self) -> StageResult:
        return self._commands("typecheck", [("mypy", self._uv("mypy", "app/", "oriahs/"))])

    def stage_unit(self) -> StageResult:
        junit = self._log_path("unit").with_suffix(".xml")
        result = self._commands(
            "unit",
            [
                (
                    "pytest unit",
                    self._uv(
                        "pytest",
                        "tests/unit/",
                        "tests/test_smoke.py",
                        "-m",
                        "not slow",
                        "-q",
                        f"--junitxml={self._display_path(junit)}",
                    ),
                )
            ],
        )
        return (
            result if result.status != "passed" else self._junit_gate("unit", [junit], "stage-unit")
        )

    def stage_contract(self) -> StageResult:
        junit = self._log_path("contract").with_suffix(".xml")
        result = self._commands(
            "contract",
            [
                (
                    "pytest contract",
                    self._uv(
                        "pytest",
                        "tests/contract/",
                        "-q",
                        f"--junitxml={self._display_path(junit)}",
                    ),
                )
            ],
        )
        return (
            result
            if result.status != "passed"
            else self._junit_gate("contract", [junit], "stage-contract")
        )

    def stage_integration(self) -> StageResult:
        blocked = self._docker_prerequisite("integration")
        if blocked is not None:
            return blocked
        junit = self._log_path("integration").with_suffix(".xml")
        cmd = ["pytest", "tests/integration/", "-o", "addopts=", "-q"]
        if not self.options.full:
            cmd.extend(["-m", "not slow"])
        cmd.append(f"--junitxml={self._display_path(junit)}")
        result = self._commands(
            "integration",
            [("pytest integration", self._uv(*cmd))],
            env={"RERANKER_MOCK_MODE": "true"},
        )
        return (
            result
            if result.status != "passed"
            else self._junit_gate("integration", [junit], "stage-integration")
        )

    def stage_e2e(self) -> StageResult:
        if not (self.options.full or self.options.e2e):
            return StageResult("e2e", "skipped", reason="enabled only by --full/--e2e")
        ready, reason = self._stack_ready()
        if not ready:
            suffix = " (required by --full)" if self.options.full else ""
            return StageResult(
                "e2e", "failed", reason=f"non-prod stack unavailable: {reason}{suffix}"
            )
        junit = self._log_path("e2e").with_suffix(".xml")
        result = self._commands(
            "e2e",
            [
                (
                    "pytest e2e",
                    self._uv(
                        "pytest",
                        "tests/e2e/",
                        "-o",
                        "addopts=",
                        "-q",
                        f"--junitxml={self._display_path(junit)}",
                    ),
                )
            ],
            env={"RERANKER_MOCK_MODE": "true"},
        )
        return (
            result if result.status != "passed" else self._junit_gate("e2e", [junit], "stage-e2e")
        )

    def stage_chaos(self) -> StageResult:
        if not (self.options.full or self.options.chaos):
            return StageResult("chaos", "skipped", reason="enabled only by --full/--chaos")
        ready, reason = self._stack_ready()
        if not ready:
            suffix = " (required by --full)" if self.options.full else ""
            return StageResult(
                "chaos", "failed", reason=f"non-prod stack unavailable: {reason}{suffix}"
            )
        chaos_dir = self.reports_dir / "chaos"
        chaos_dir.mkdir(parents=True, exist_ok=True)
        result = self._commands(
            "chaos",
            [
                (
                    "run_chaos_weekly",
                    self._uv(
                        "python",
                        "scripts/run_chaos_weekly.py",
                        "--output-dir",
                        self._display_path(chaos_dir),
                    ),
                )
            ],
            env={
                "RERANKER_MOCK_MODE": "true",
                "CHAOS_API_BASE_URL": self._api_base_url(),
            },
        )
        if result.status != "passed":
            return result
        return self._junit_gate("chaos", sorted(chaos_dir.glob("junit_*.xml")), "stage-chaos")

    def stage_migration(self) -> StageResult:
        blocked = self._docker_prerequisite("migration")
        if blocked is not None:
            return blocked
        name = f"oriahs-stage-dod-mig-{uuid4().hex[:10]}"
        image = os.environ.get(MIGRATION_IMAGE_ENV, DEFAULT_MIGRATION_IMAGE)
        env = {
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_USER": "postgres",
            "POSTGRES_PASSWORD": EPHEMERAL_PG_PASSWORD,
            "POSTGRES_DB": "postgres",
        }
        log = self._log_path("migration")
        try:
            start = self._run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--rm",
                    "--name",
                    name,
                    "-e",
                    f"POSTGRES_PASSWORD={EPHEMERAL_PG_PASSWORD}",
                    "-p",
                    "127.0.0.1::5432",
                    image,
                ],
                log=log,
            )
            if start != 0:
                return StageResult(
                    "migration", "failed", reason="cannot start ephemeral PostgreSQL"
                )
            ready = False
            for _ in range(60):
                check = subprocess.run(
                    ["docker", "exec", name, "pg_isready", "-U", "postgres"],
                    cwd=self.root,
                    capture_output=True,
                    check=False,
                    timeout=10,
                )
                if check.returncode == 0:
                    ready = True
                    break
                time.sleep(1)
            if not ready:
                return StageResult("migration", "failed", reason="ephemeral PostgreSQL not ready")
            port_probe = subprocess.run(
                ["docker", "port", name, "5432/tcp"],
                cwd=self.root,
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            port_lines = [line.strip() for line in port_probe.stdout.splitlines() if line.strip()]
            if port_probe.returncode != 0 or not port_lines:
                return StageResult("migration", "failed", reason="cannot resolve ephemeral PG port")
            port = port_lines[0].rsplit(":", 1)[-1]
            env["POSTGRES_PORT"] = port
            result = self._commands(
                "migration",
                [
                    ("alembic upgrade head", self._uv("alembic", "upgrade", "head")),
                    ("alembic downgrade -1", self._uv("alembic", "downgrade", "-1")),
                    ("alembic upgrade head", self._uv("alembic", "upgrade", "head")),
                ],
                env=env,
            )
            if result.status == "passed":
                result.reason = "upgrade head -> downgrade -1 -> upgrade head (ephemeral PG)"
            return result
        finally:
            try:
                subprocess.run(
                    ["docker", "rm", "-f", name],
                    cwd=self.root,
                    capture_output=True,
                    check=False,
                    timeout=30,
                )
            except (OSError, subprocess.SubprocessError):
                pass

    def stage_build(self) -> StageResult:
        result = self._commands(
            "build",
            [("uv build", ["uv", "build", "--out-dir", "dist"])],
        )
        if result.status != "passed":
            return result
        try:
            problems = validate_build_artifacts(self.root / "dist", version_from_source(self.root))
        except (OSError, ValueError, zipfile.BadZipFile, tarfile.TarError) as exc:
            return StageResult("build", "failed", reason=f"artifact validation error: {exc}")
        if problems:
            return StageResult("build", "failed", reason="; ".join(problems))
        result.reason = "wheel + sdist built and validated (PS-13)"
        return result

    def stage_docker_build(self) -> StageResult:
        if self.options.skip_docker:
            return StageResult("docker-build", "skipped", reason="--skip-docker")
        if not self._docker_ok():
            return self._skip_or_fail("docker-build", "Docker daemon unavailable", need_docker=True)
        return self._commands(
            "docker-build",
            [("docker build", ["docker", "build", "-q", "-t", "oriahs-stage-dod:local", "."])],
        )

    def stage_installer(self) -> StageResult:
        commands: list[tuple[str, list[str]]] = [
            (
                "installer dry-run parity",
                self._uv("python", "scripts/release/installer_smoke_check.py", "--expect", "py"),
            )
        ]
        bash = find_bash()
        if bash:
            commands.append(("install.sh syntax", [bash, "-n", "install.sh"]))
        pwsh = find_powershell()
        if pwsh:
            parse_cmd = (
                "$errors=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
                "'install.ps1',[ref]$null,[ref]$errors); "
                "if($errors.Count){$errors|Out-String|Write-Error; exit 1}"
            )
            commands.append(("install.ps1 syntax", [pwsh, "-NoProfile", "-Command", parse_cmd]))
        result = self._commands("installer", commands)
        if result.status != "passed":
            return result
        skipped: list[str] = []
        if not bash:
            skipped.append("sh")
        if shutil.which("pwsh") is None:
            skipped.append("ps1 dry-run")
        if skipped:
            result.details.append(
                f"unavailable locally: {', '.join(skipped)} (see installer-smoke CI)"
            )
        return result

    def stage_docs(self) -> StageResult:
        missing = [
            name
            for name in REQUIRED_FILES
            if not (self.root / name).is_file() or (self.root / name).stat().st_size == 0
        ]
        if missing:
            return StageResult(
                "docs", "failed", reason=f"missing required files: {', '.join(missing)}"
            )
        return self._commands(
            "docs",
            [("check_markdown_links", self._uv("python", "scripts/check_markdown_links.py"))],
        )

    def execute(self) -> list[StageResult]:
        """Run the ordered stage pipeline, aborting only on the non-prod env guard."""
        results: list[StageResult] = []
        env_result = self._record("env", self.check_env)
        results.append(env_result)
        if env_result.status == "failed":
            for name in (
                "lint",
                "typecheck",
                "unit",
                "contract",
                "integration",
                "e2e",
                "chaos",
                "migration",
                "build",
                "docker-build",
                "installer",
                "docs",
            ):
                results.append(StageResult(name, "skipped", reason="blocked by env guard"))
            return results
        stages = (
            ("lint", self.stage_lint),
            ("typecheck", self.stage_typecheck),
            ("unit", self.stage_unit),
            ("contract", self.stage_contract),
            ("integration", self.stage_integration),
            ("e2e", self.stage_e2e),
            ("chaos", self.stage_chaos),
            ("migration", self.stage_migration),
            ("build", self.stage_build),
            ("docker-build", self.stage_docker_build),
            ("installer", self.stage_installer),
            ("docs", self.stage_docs),
        )
        for name, action in stages:
            results.append(self._record(name, action))
        return results


def build_payload(options: Options, results: Sequence[StageResult], reports_dir: Path) -> dict:
    """Compose the JSON report payload (no secrets or environment values)."""
    return {
        "schema": "oriahs.stage_dod.v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "full" if options.full else "fast",
        "options": {
            "full": options.full,
            "e2e": options.e2e,
            "chaos": options.chaos,
            "skip_docker": options.skip_docker,
        },
        "reports_dir": reports_dir.as_posix(),
        "summary": {
            "passed": sum(1 for r in results if r.status == "passed"),
            "failed": sum(1 for r in results if r.status == "failed"),
            "skipped": sum(1 for r in results if r.status == "skipped"),
        },
        "stages": [asdict(r) for r in results],
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns the process exit code."""
    options = parse_options(argv)
    if shutil.which("uv") is None:
        sys.stderr.write("ERROR: uv is required by the Stage DoD gate (install astral-sh/uv).\n")
        return 2
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    reports_dir = ROOT / "reports" / "stage-dod" / f"{stamp}-{os.getpid()}"
    gate = StageGate(options, root=ROOT, reports_dir=reports_dir)
    results = gate.execute()
    payload = build_payload(options, results, reports_dir)
    if options.report is not None:
        report_path = options.report
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        sys.stderr.write(f"Report written to {report_path}\n")
    if options.json_output:
        print(json.dumps(payload, indent=2))
    else:
        print(format_table(results))
    return 1 if payload["summary"]["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
