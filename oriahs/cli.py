"""Public console entry points for the ``oriahs`` distribution (PS-13).

``oriahs`` / ``oriahs-api`` expose ``version`` and ``serve``; the remaining
console scripts delegate to the existing ``app`` CLI modules so no logic is
duplicated.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence

from oriahs import __version__


def build_parser() -> argparse.ArgumentParser:
    """Build the ``oriahs`` / ``oriahs-api`` argument parser."""
    from app.config import get_settings

    config = get_settings()
    parser = argparse.ArgumentParser(
        prog="oriahs-api",
        description="OriaHS hybrid search backend CLI",
    )
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("version", help="Print the installed OriaHS version")

    serve = subparsers.add_parser("serve", help="Run the FastAPI application via uvicorn")
    serve.add_argument("--host", default=config.api_host, help="Bind host (env: API_HOST)")
    serve.add_argument(
        "--port", type=int, default=config.api_port, help="Bind port (env: API_PORT)"
    )
    serve.add_argument("--reload", action="store_true", help="Enable auto-reload (development)")
    serve.add_argument("--workers", type=int, default=None, help="Number of uvicorn workers")
    return parser


def _serve(args: argparse.Namespace) -> None:
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        workers=args.workers,
    )


def main(argv: Sequence[str] | None = None) -> None:
    """``python -m oriahs`` / ``oriahs`` / ``oriahs-api`` entry point."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "version":
        print(__version__)
    elif args.command == "serve":
        _serve(args)
    else:
        parser.print_help()


def api_main() -> None:
    """Console script for ``oriahs-api``."""
    main()


def eval_main() -> None:
    """Console script for ``oriahs-eval`` (nightly offline evaluation)."""
    parser = argparse.ArgumentParser(
        prog="oriahs-eval",
        description="Run the OriaHS nightly offline evaluation job",
    )
    parser.parse_args()
    from app.eval.nightly import _main

    asyncio.run(_main())


def migrate_main() -> None:
    """Console script for ``oriahs-migrate`` (embedding model migration CLI)."""
    from app.migration.__main__ import main as migration_main

    raise SystemExit(asyncio.run(migration_main()))


def init_qdrant_main() -> None:
    """Console script for ``oriahs-init-qdrant``."""
    from app.cli.init_qdrant import main as init_qdrant

    init_qdrant()


def manage_api_keys_main() -> None:
    """Console script for ``oriahs-manage-api-keys``."""
    from app.cli.manage_api_keys import cli_main

    cli_main()
