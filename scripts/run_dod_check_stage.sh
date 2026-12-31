#!/usr/bin/env bash
# PS-20: POSIX entry point for the unified Stage DoD gate.
# Delegates to scripts/stage_dod_gate.py for Windows/POSIX parity.
#
# Usage: ./scripts/run_dod_check_stage.sh [--full] [--e2e] [--chaos]
#                                         [--skip-docker] [--json] [--report <path>]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

if command -v uv >/dev/null 2>&1; then
    exec uv run python scripts/stage_dod_gate.py "$@"
fi
if [[ -x "$PROJECT_ROOT/.venv/bin/python" ]]; then
    exec "$PROJECT_ROOT/.venv/bin/python" scripts/stage_dod_gate.py "$@"
fi
echo "ERROR: uv or .venv is required by the Stage DoD gate" >&2
exit 2
