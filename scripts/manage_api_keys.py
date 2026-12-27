"""Backwards-compatible shim for ``oriahs-manage-api-keys`` (PS-13).

Implementation lives in ``app.cli.manage_api_keys`` so it ships inside the wheel.
Usage:
    python scripts/manage_api_keys.py create --tenant-id <uuid> --name "tenant-a"
    python scripts/manage_api_keys.py revoke --key-id <uuid>
    python scripts/manage_api_keys.py list [--tenant-id <uuid>]
"""

from __future__ import annotations

from app.cli.manage_api_keys import (
    build_parser,
    cli_main,
    cmd_create,
    cmd_list,
    cmd_revoke,
    main,
)

__all__ = ["build_parser", "cli_main", "cmd_create", "cmd_list", "cmd_revoke", "main"]

if __name__ == "__main__":
    cli_main()
