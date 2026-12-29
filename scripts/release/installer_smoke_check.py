#!/usr/bin/env python3
"""Run dry-run smoke checks for all available one-file installers (PS-15).

Uses the loopback fixture from installer_fixture_server.py to avoid network
dependencies in CI. Only `--dry-run` invocations are made (HTTP loopback is
rejected for real installs by the installers themselves).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from installer_fixture_server import ROOT, build_assets

PARITY_LINES = (
    "Release: v",
    "Image: ghcr.io/",
    "API URL: http://localhost:8123/docs",
    "Download SHA256SUMS from",
    "Verify SHA-256 for: docker-compose.yml, qdrant_collections.yaml, env.example",
    "Generate secrets in .env (values hidden):",
    "--profile app up -d",
    "wait GET http://127.0.0.1:8123/health/ready",
    "bootstrap admin API key (printed once, never stored)",
)


def fail(message: str, detail: str = "") -> int:
    """Report a failure to the log and to GitHub Actions annotations."""
    print(message)
    if detail:
        print(detail)
    summary = (message + ("\n" + detail if detail else "")).replace("%", "%25")
    summary = summary.replace("\r", "").replace("\n", "%0A")
    print(f"::error::{summary}")
    return 1


def find_bash() -> str | None:
    """Find a working bash, skipping the Windows WSL launcher (System32\\bash.exe)."""
    candidates = [shutil.which("bash")]
    if os.name == "nt":
        candidates.extend(
            str(Path(directory) / "bash.exe")
            for directory in os.environ.get("PATH", "").split(os.pathsep)
            if directory
        )
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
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


def start_fixture(root: Path, repo: str, version: str) -> tuple[str, ThreadingHTTPServer]:
    assets, metadata = build_assets(root, repo, version)
    api_path = f"/repos/{repo}/releases/latest"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == api_path:
                body = json.dumps(metadata).encode("utf-8")
                ctype = "application/json"
            else:
                body = assets.get(self.path.rsplit("/", 1)[-1], b"")
                ctype = "application/octet-stream"
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{server.server_address[1]}", server


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect", choices=("py", "sh", "ps1"), default="py")
    parser.add_argument("--repo", default="Reider85/OriaHS")
    args = parser.parse_args()

    version = re.search(
        r'__version__\s*=\s*"(\d+\.\d+\.\d+)"',
        (ROOT / "app" / "__init__.py").read_text(encoding="utf-8"),
    )
    if not version:
        raise SystemExit("cannot determine __version__")
    base_url, server = start_fixture(ROOT, args.repo, version.group(1))
    env = os.environ.copy()
    env["ORIAHS_API_BASE"] = base_url
    env["ORIAHS_DOWNLOAD_BASE"] = base_url
    env["ORIAHS_REPO"] = args.repo

    bash = find_bash()
    commands: list[tuple[str, list[str]]] = [
        ("py", [sys.executable, str(ROOT / "install.py"), "--dry-run", "--api-port", "8123"]),
        *(
            [("sh", [bash, str(ROOT / "install.sh"), "--dry-run", "--api-port", "8123"])]
            if bash
            else []
        ),
        (
            "ps1",
            [
                "pwsh",
                "-NoProfile",
                "-File",
                str(ROOT / "install.ps1"),
                "-DryRun",
                "-ApiPort",
                "8123",
            ],
        ),
    ]
    try:
        outputs: dict[str, str] = {}
        with tempfile.TemporaryDirectory(prefix="oriahs-installer-smoke-") as tmp:
            for name, command in commands:
                if command[0] is None or shutil.which(command[0]) is None:
                    print(f"[SKIP] {name}: no usable {'bash' if name == 'sh' else command[0]}")
                    continue
                target = Path(tmp) / name
                cmd = [*command, "--dir" if name != "ps1" else "-Dir", str(target)]
                result = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
                if result.returncode != 0:
                    return fail(
                        f"[FAIL] {name} exited {result.returncode}",
                        f"{result.stdout}\n{result.stderr}",
                    )
                if target.exists():
                    return fail(f"[FAIL] {name} created files during --dry-run")
                for expected in PARITY_LINES:
                    if expected not in result.stdout:
                        return fail(f"[FAIL] {name} output missing {expected!r}", result.stdout)
                outputs[name] = result.stdout
                print(f"[PASS] {name} dry-run parity OK")

        if args.expect not in outputs:
            return fail(f"[FAIL] expected installer {args.expect!r} was not executed")
        if len(outputs) > 1:
            reference = next(iter(outputs.values()))
            for name, output in outputs.items():
                dry_lines = [line for line in output.splitlines() if "[DRY-RUN]" in line]
                ref_lines = [line for line in reference.splitlines() if "[DRY-RUN]" in line]
                if len(dry_lines) != len(ref_lines):
                    return fail(f"[FAIL] {name} dry-run line count differs from parity baseline")
        return 0
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
