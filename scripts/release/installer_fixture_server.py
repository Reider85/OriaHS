#!/usr/bin/env python3
"""Loopback GitHub Release fixture for installer-smoke CI (PS-15).

Serves the same asset set published by .github/workflows/release.yml:
SHA256SUMS, docker-compose.yml, qdrant_collections.yaml, env.example, plus
`/repos/Reider85/OriaHS/releases/latest` JSON. Only used with `--dry-run`
installer invocations (real installs require HTTPS).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def build_assets(root: Path, repo: str, version: str) -> tuple[dict[str, bytes], dict[str, bytes]]:
    owner_lower = repo.split("/", 1)[0].lower()
    image = f"ghcr.io/{owner_lower}/oriahs:{version}"
    template = (root / "scripts" / "release" / "docker-compose.install.yml").read_text(
        encoding="utf-8"
    )
    assets = {
        "docker-compose.yml": template.replace("__ORIAHS_IMAGE__", image).encode("utf-8"),
        "qdrant_collections.yaml": (root / "qdrant_collections.yaml").read_bytes(),
        "env.example": (root / ".env.example").read_bytes(),
    }
    sums = "\n".join(
        f"{hashlib.sha256(content).hexdigest()}  {name}" for name, content in assets.items()
    )
    assets["SHA256SUMS"] = (sums + "\n").encode("utf-8")
    tag = f"v{version}"
    metadata = {
        "tag_name": tag,
        "html_url": f"https://github.com/{repo}/releases/tag/{tag}",
    }
    return assets, metadata


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0, help="loopback port (default: ephemeral)")
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    parser.add_argument("--repo", default="Reider85/OriaHS", help="owner/name for metadata")
    args = parser.parse_args()

    version_text = (args.root / "app" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"(\d+\.\d+\.\d+)"', version_text)
    if not match:
        raise SystemExit("cannot determine __version__ from app/__init__.py")
    assets, metadata = build_assets(args.root, args.repo, match.group(1))
    api_path = f"/repos/{args.repo}/releases/latest"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == api_path:
                body = json.dumps(metadata).encode("utf-8")
                ctype = "application/json"
            else:
                name = self.path.rsplit("/", 1)[-1]
                body = assets.get(name, b"")
                ctype = "application/octet-stream"
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"fixture-port={server.server_address[1]}", flush=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        while True:
            line = sys.stdin.readline()
            if not line:
                break
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
