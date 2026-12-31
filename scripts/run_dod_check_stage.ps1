# PS-20: Windows entry point for the unified Stage DoD gate.
# Delegates to scripts/stage_dod_gate.py for Windows/POSIX parity.
#
# Usage: .\scripts\run_dod_check_stage.ps1 [-Full] [-E2e] [-Chaos]
#                                          [-SkipDocker] [-Json] [-Report <path>]

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path $PSScriptRoot -Parent
Set-Location $ProjectRoot

$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($uv) {
    & $uv.Source run python scripts/stage_dod_gate.py @args
    exit $LASTEXITCODE
}

$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (Test-Path $VenvPython) {
    & $VenvPython scripts/stage_dod_gate.py @args
    exit $LASTEXITCODE
}

Write-Error "uv or .venv is required by the Stage DoD gate"
exit 2
