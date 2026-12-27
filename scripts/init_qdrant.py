"""Backwards-compatible shim for ``oriahs-init-qdrant`` (PS-13).

Implementation lives in ``app.cli.init_qdrant`` so it ships inside the wheel.
Usage:
    python scripts/init_qdrant.py [--config qdrant_collections.yaml] [--url http://localhost:6333]
"""

from pathlib import Path

from app.cli.init_qdrant import (
    CONFIG_FILENAME,
    _build_create_params,
    _diff_collection,
    _effective_replication,
    _load_specs,
    _sync_payload_indexes,
    build_parser,
    init_collection,
    main,
    resolve_default_config,
)

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / CONFIG_FILENAME

__all__ = [
    "CONFIG_FILENAME",
    "DEFAULT_CONFIG",
    "_build_create_params",
    "_diff_collection",
    "_effective_replication",
    "_load_specs",
    "_sync_payload_indexes",
    "build_parser",
    "init_collection",
    "main",
    "resolve_default_config",
]

if __name__ == "__main__":
    main()
