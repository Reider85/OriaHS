"""PS-15: one-file installer parity, checksums, .env idempotency and dry-run."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
INSTALL_PY = ROOT / "install.py"
INSTALL_SH = ROOT / "install.sh"
INSTALL_PS1 = ROOT / "install.ps1"
REQUIRED_FLAGS = (
    "--version",
    "--dir",
    "--api-port",
    "--non-interactive",
    "--dry-run",
    "--no-start",
    "--image",
    "--upgrade",
    "--regenerate-secrets",
    "--repo",
)
REQUIRED_ASSETS = ("docker-compose.yml", "qdrant_collections.yaml", "env.example")


def load_install_module() -> Any:
    """Load root install.py without making the repo root a Python package."""
    spec = importlib.util.spec_from_file_location("oriahs_installer", INSTALL_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FixtureHandler(BaseHTTPRequestHandler):
    """Minimal local GitHub Release API + asset fixture for dry-run tests."""

    payload: dict[str, Any] = {}
    assets: dict[str, bytes] = {}

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/repos/Reider85/OriaHS/releases/latest":
            body = json.dumps(self.payload).encode("utf-8")
            ctype = "application/json"
        else:
            name = self.path.rsplit("/", 1)[-1]
            if name not in self.assets:
                self.send_error(404)
                return
            body = self.assets[name]
            ctype = "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


@pytest.fixture
def release_fixture() -> Any:
    compose = (ROOT / "scripts" / "release" / "docker-compose.install.yml").read_text(
        encoding="utf-8"
    )
    qdrant = (ROOT / "qdrant_collections.yaml").read_bytes()
    env_example = (ROOT / ".env.example").read_bytes()
    assets = {
        "docker-compose.yml": compose.encode("utf-8"),
        "qdrant_collections.yaml": qdrant,
        "env.example": env_example,
    }
    sums = "\n".join(
        f"{hashlib.sha256(content).hexdigest()}  {name}" for name, content in assets.items()
    )
    assets["SHA256SUMS"] = (sums + "\n").encode("utf-8")
    FixtureHandler.assets = assets
    FixtureHandler.payload = {
        "tag_name": "v0.1.0",
        "html_url": "https://github.com/Reider85/OriaHS/releases/tag/v0.1.0",
    }
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_install_py_compiles_and_passes_ruff() -> None:
    compiled = subprocess.run(
        [sys.executable, "-m", "py_compile", str(INSTALL_PY)], capture_output=True, text=True
    )
    assert compiled.returncode == 0, compiled.stderr
    ruff = subprocess.run(
        [sys.executable, "-m", "ruff", "check", str(INSTALL_PY)], capture_output=True, text=True
    )
    assert ruff.returncode == 0, ruff.stdout + ruff.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not available")
def test_install_sh_syntax() -> None:
    result = subprocess.run(["bash", "-n", str(INSTALL_SH)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not available")
def test_install_ps1_syntax() -> None:
    script = (
        "$errors = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{INSTALL_PS1}', "
        "[ref]$null, [ref]$errors); "
        "if ($errors.Count) { $errors | ForEach-Object { Write-Error $_ }; exit 1 }"
    )
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-Command", script], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_flag_parity_across_all_three_installers() -> None:
    py_text = INSTALL_PY.read_text(encoding="utf-8")
    sh_text = INSTALL_SH.read_text(encoding="utf-8")
    ps1_text = INSTALL_PS1.read_text(encoding="utf-8")

    py_switches = set(re.findall(r'add_argument\(\s*"(--[a-z-]+)"', py_text))
    sh_switches = set(re.findall(r"^\s+(--[a-z-]+)(?:\))?", sh_text, re.MULTILINE))
    ps1_block = re.search(r"\[CmdletBinding\(\)\]\s*param\((.*?)\n\)", ps1_text, re.S)
    assert ps1_block is not None
    ps1_names = set(re.findall(r"\$([A-Za-z][A-Za-z0-9]*)", ps1_block.group(1)))

    assert py_switches == set(REQUIRED_FLAGS)
    assert py_switches <= sh_switches
    for flag in REQUIRED_FLAGS:
        ps_name = "".join(part.capitalize() for part in flag[2:].split("-"))
        assert ps_name in ps1_names, f"install.ps1 does not declare -{ps_name}"
        assert flag in py_text and flag in sh_text

    for marker in ("DRY-RUN", "PASS", "FAIL", "STEP", "WARN", "INFO"):
        assert f'status("{marker}"' in py_text, f"install.py lacks [{marker}]"
        assert f'status "{marker}"' in sh_text, f"install.sh lacks [{marker}]"
        assert f'Write-Status "{marker}"' in ps1_text, f"install.ps1 lacks [{marker}]"


def test_parse_checksums_rejects_malformed_and_duplicates() -> None:
    mod = load_install_module()
    assert mod.parse_checksums("a" * 64 + "  env.example\n") == {"env.example": "a" * 64}
    with pytest.raises(mod.InstallerError, match="malformed"):
        mod.parse_checksums("deadbeef  env.example\n")
    with pytest.raises(mod.InstallerError, match="duplicate"):
        mod.parse_checksums(("a" * 64 + "  env.example\n") * 2)


def test_env_generation_never_rotates_existing_secrets(tmp_path: Path) -> None:
    mod = load_install_module()
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    first, generated = mod.build_env(template, {}, 8123, "ghcr.io/reider85/oriahs:0.1.0", False)
    assert set(generated) == set(mod.SECRET_KEYS)
    assert "API_PORT=8123" in first
    assert "APP_IMAGE=ghcr.io/reider85/oriahs:0.1.0" in first
    assert "APP_PULL_POLICY=always" in first
    assert "AUTH_ENABLED=true" in first
    assert "minioadmin" not in first

    env_file = tmp_path / ".env"
    env_file.write_text(first, encoding="utf-8")
    existing = mod.read_env(env_file)
    for key in mod.SECRET_KEYS:
        assert len(existing[key]) >= 32
    second, generated_again = mod.build_env(template, existing, 8123, "ghcr.io/x:0.1.0", False)
    assert generated_again == []
    assert second == first.replace("ghcr.io/reider85/oriahs:0.1.0", "ghcr.io/x:0.1.0")

    third, regenerated = mod.build_env(template, existing, 8123, "ghcr.io/x:0.1.0", True)
    assert set(regenerated) == set(mod.SECRET_KEYS)
    assert third != second


def test_dry_run_prints_plan_without_disk_changes(tmp_path: Path, release_fixture: str) -> None:
    target = tmp_path / "install-dir"
    env = os.environ.copy()
    env["ORIAHS_API_BASE"] = release_fixture
    env["ORIAHS_DOWNLOAD_BASE"] = release_fixture
    result = subprocess.run(
        [
            sys.executable,
            str(INSTALL_PY),
            "--dry-run",
            "--dir",
            str(target),
            "--api-port",
            "8123",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert not target.exists()
    for line in (
        "[DRY-RUN] Release: v0.1.0",
        "[DRY-RUN] Image: ghcr.io/reider85/oriahs:0.1.0",
        "[DRY-RUN] API URL: http://localhost:8123/docs",
        "[DRY-RUN] Verify SHA-256 for:",
        "[DRY-RUN] bootstrap admin API key",
    ):
        assert line in result.stdout
    assert "API key (shown once" not in result.stdout


def test_https_enforced_outside_dry_run(tmp_path: Path, release_fixture: str) -> None:
    env = os.environ.copy()
    env["ORIAHS_API_BASE"] = release_fixture
    env["ORIAHS_DOWNLOAD_BASE"] = release_fixture
    result = subprocess.run(
        [sys.executable, str(INSTALL_PY), "--dir", str(tmp_path / "x"), "--no-start"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 1
    assert "refusing non-HTTPS URL" in result.stdout


def test_tampered_artifact_rejected_by_sha256(
    tmp_path: Path, release_fixture: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = load_install_module()
    monkeypatch.setenv("ORIAHS_DOWNLOAD_BASE", release_fixture)
    release = mod.Release(
        tag="v0.1.0",
        version="0.1.0",
        asset_base=release_fixture,
        checksums_url=f"{release_fixture}/SHA256SUMS",
    )
    target = tmp_path / "install"
    mod.fetch_artifacts(target, release, allow_loopback_http=True, upgrade=False)
    assert (target / "docker-compose.yml").is_file()
    assert (target / "SHA256SUMS").is_file()

    # Tamper with a downloaded artifact, then re-run without --upgrade.
    (target / "docker-compose.yml").write_text("# tampered\n", encoding="utf-8")
    with pytest.raises(mod.InstallerError, match="differs from the release checksum"):
        mod.fetch_artifacts(target, release, allow_loopback_http=True, upgrade=False)
    # --upgrade replaces the tampered file after verifying SHA-256.
    mod.fetch_artifacts(target, release, allow_loopback_http=True, upgrade=True)
    assert "# tampered" not in (target / "docker-compose.yml").read_text(encoding="utf-8")


def test_checksum_mismatch_on_download_is_rejected(
    tmp_path: Path, release_fixture: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = load_install_module()
    original = FixtureHandler.assets
    bad_sums = (
        original["SHA256SUMS"]
        .decode("utf-8")
        .replace(hashlib.sha256(original["docker-compose.yml"]).hexdigest(), "0" * 64)
    )
    FixtureHandler.assets = {**original, "SHA256SUMS": bad_sums.encode("utf-8")}
    monkeypatch.setenv("ORIAHS_DOWNLOAD_BASE", release_fixture)
    release = mod.Release(
        tag="v0.1.0",
        version="0.1.0",
        asset_base=release_fixture,
        checksums_url=f"{release_fixture}/SHA256SUMS",
    )
    try:
        with pytest.raises(mod.InstallerError, match="SHA-256 mismatch"):
            mod.fetch_artifacts(
                tmp_path / "install", release, allow_loopback_http=True, upgrade=False
            )
    finally:
        FixtureHandler.assets = original


def test_install_compose_template_is_self_contained() -> None:
    template = ROOT / "scripts" / "release" / "docker-compose.install.yml"
    data = yaml.safe_load(template.read_text(encoding="utf-8"))
    assert "__ORIAHS_IMAGE__" in data["x-app-base"]["image"]
    assert {"postgres", "qdrant", "redis", "minio", "api", "migrate", "init-qdrant"} <= set(
        data["services"]
    )
    for service in data["services"].values():
        for mount in service.get("volumes", []):
            source = mount.split(":", 1)[0]
            assert source.startswith("./qdrant_collections.yaml") or not source.startswith(".")


def test_release_workflow_ships_installer_assets() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    )
    dist_steps = workflow["jobs"]["dist"]["steps"]
    prepare = next(
        step for step in dist_steps if "Prepare installer release assets" in step.get("name", "")
    )
    assert "scripts/release/docker-compose.install.yml" in prepare["run"]
    assert "qdrant_collections.yaml" in prepare["run"]
    assert ".env.example" in prepare["run"]
    assert any("sha256sum * > SHA256SUMS" in str(step.get("run", "")) for step in dist_steps)

    release_step = next(
        step
        for step in workflow["jobs"]["release"]["steps"]
        if "action-gh-release" in str(step.get("uses", ""))
    )
    for asset in ("dist/docker-compose.yml", "dist/qdrant_collections.yaml", "dist/env.example"):
        assert asset in release_step["with"]["files"]


def test_redis_password_config_keeps_dev_dsn_default() -> None:
    from app.config import RedisConfig

    assert RedisConfig().dsn == "redis://localhost:6379/0"
    assert RedisConfig(password="p@ss/word").dsn == "redis://:p%40ss%2Fword@localhost:6379/0"
