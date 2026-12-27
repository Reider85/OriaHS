"""Manage API keys for AuthN/AuthZ and tenant isolation (PS-01, PS-13).

The plaintext key is printed exactly once by ``create`` and is never stored in
PostgreSQL (only its HMAC-SHA256 digest under ``AUTH_KEY_PEPPER``). ``list``
displays metadata only — never the key or its digest.

Usage:
    oriahs-manage-api-keys create --tenant-id <uuid> --name "tenant-a"
    oriahs-manage-api-keys create --role admin --name "bootstrap-admin"
    oriahs-manage-api-keys revoke --key-id <uuid>
    oriahs-manage-api-keys list [--tenant-id <uuid>]

Exit codes:
    0 - Success
    1 - Invalid arguments or operation failed
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import cast
from uuid import UUID

from app.config import get_settings
from app.db.queries import api_keys
from app.db.session import async_session_factory


async def cmd_create(args: argparse.Namespace) -> int:
    """Create a credential and print its plaintext key once."""
    if args.role == "admin" and args.tenant_id is not None:
        print("ERROR: admin keys must not specify --tenant-id", file=sys.stderr)
        return 1
    if args.role == "tenant" and args.tenant_id is None:
        print("ERROR: tenant keys require --tenant-id", file=sys.stderr)
        return 1

    config = get_settings().auth
    async with async_session_factory() as session:
        record, raw_key = await api_keys.create_api_key(
            session,
            name=args.name,
            role=args.role,
            tenant_id=args.tenant_id,
            pepper=config.key_pepper,
            prefix_length=config.key_prefix_length,
        )
        await session.commit()

    print(f"Created {record.role} API key id={record.id} name={record.name}")
    print(f"API key (shown once; store it securely): {raw_key}")
    return 0


async def cmd_revoke(args: argparse.Namespace) -> int:
    """Revoke a credential by ID."""
    async with async_session_factory() as session:
        revoked = await api_keys.revoke_api_key(session, args.key_id)
        await session.commit()
    if not revoked:
        print(f"ERROR: active API key {args.key_id} not found", file=sys.stderr)
        return 1
    print(f"Revoked API key id={args.key_id}")
    return 0


async def cmd_list(args: argparse.Namespace) -> int:
    """List credential metadata (never the key or its digest)."""
    async with async_session_factory() as session:
        records = await api_keys.list_api_keys(session, tenant_id=args.tenant_id)
    print("id\trole\ttenant_id\tname\tkey_prefix\tis_active\tcreated_at\trevoked_at\tlast_used_at")
    for key in records:
        print(
            "\t".join(
                [
                    str(key.id),
                    key.role,
                    str(key.tenant_id) if key.tenant_id is not None else "",
                    key.name,
                    key.key_prefix,
                    str(key.is_active),
                    key.created_at.isoformat() if key.created_at else "",
                    key.revoked_at.isoformat() if key.revoked_at else "",
                    key.last_used_at.isoformat() if key.last_used_at else "",
                ]
            )
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(description="Manage OriaHS API keys (PS-01)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create", help="Create an API key (printed once)")
    create.add_argument("--name", required=True, help="Human-readable key name")
    create.add_argument("--role", choices=("tenant", "admin"), default="tenant")
    create.add_argument("--tenant-id", type=UUID, default=None, help="Required for role=tenant")
    create.set_defaults(handler=cmd_create)

    revoke = subparsers.add_parser("revoke", help="Revoke an API key")
    revoke.add_argument("--key-id", type=UUID, required=True)
    revoke.set_defaults(handler=cmd_revoke)

    list_cmd = subparsers.add_parser("list", help="List API key metadata")
    list_cmd.add_argument("--tenant-id", type=UUID, default=None)
    list_cmd.set_defaults(handler=cmd_list)

    return parser


async def main(argv: list[str] | None = None) -> int:
    """Dispatch the selected subcommand."""
    args = build_parser().parse_args(argv)
    return cast(int, await args.handler(args))


def cli_main() -> None:
    """Synchronous console-script entry point."""
    raise SystemExit(asyncio.run(main()))


if __name__ == "__main__":
    cli_main()
