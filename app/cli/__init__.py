"""Packaged CLI implementations shared by ``oriahs-*`` scripts and ``scripts/`` shims (PS-13)."""

from app.cli.init_qdrant import main as init_qdrant_main
from app.cli.manage_api_keys import main as manage_api_keys_main

__all__ = ["init_qdrant_main", "manage_api_keys_main"]
