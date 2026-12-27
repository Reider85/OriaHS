"""Fail-closed severity gate for pip-audit JSON reports (PS-11).

pip-audit often emits `severity: null` for PyPI/OSV advisories without a CVSS
score. Those findings are treated as `UNKNOWN` and escalated to the configured
threshold (fail-closed) unless a valid, non-expired allowlist entry documents
an explicit reason and issue link.

Usage:
    uv run python scripts/pip_audit_gate.py reports/pip-audit.json \
        --min-severity HIGH,CRITICAL \
        --allowlist .github/security-allowlist.json \
        --enrich-osv
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

SEVERITY_ORDER: dict[str, int] = {
    "LOW": 0,
    "MODERATE": 1,
    "MEDIUM": 1,
    "HIGH": 2,
    "CRITICAL": 3,
}
DEFAULT_SEVERITY = "HIGH,CRITICAL"
CVSS_V3_METRICS: dict[str, dict[str, float]] = {
    "AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2},
    "AC": {"L": 0.77, "H": 0.44},
    "UI": {"N": 0.85, "R": 0.62},
    "CIA": {"H": 0.56, "L": 0.22, "N": 0.0},
}
OSV_API_URL = "https://api.osv.dev/v1/vulns"
OSV_TIMEOUT_SECONDS = 5
OSV_WORKERS = 8


class GateError(ValueError):
    """Invalid report, allowlist, or threshold configuration."""


def parse_severities(raw: str) -> set[str]:
    """Parse a comma-separated severity threshold; UNKNOWN is always included."""
    values = {part.strip().upper() for part in raw.split(",") if part.strip()}
    unknown = values - set(SEVERITY_ORDER)
    if not values or unknown:
        raise GateError(
            f"invalid severities {sorted(unknown) or '[]'}: expected LOW,MODERATE,HIGH,CRITICAL"
        )
    return values | {"UNKNOWN"}


def cvss_v3_rating(vector: str) -> str | None:
    """Derive a qualitative rating from a CVSS v3.x base vector."""
    if not vector.startswith("CVSS:3."):
        return None
    metrics = dict(part.split(":", 1) for part in vector.split("/") if ":" in part)
    try:
        av = CVSS_V3_METRICS["AV"][metrics["AV"]]
        ac = CVSS_V3_METRICS["AC"][metrics["AC"]]
        ui = CVSS_V3_METRICS["UI"][metrics["UI"]]
        c = CVSS_V3_METRICS["CIA"][metrics["C"]]
        i = CVSS_V3_METRICS["CIA"][metrics["I"]]
        a = CVSS_V3_METRICS["CIA"][metrics["A"]]
        scope_changed = metrics["S"] == "C"
        pr_values = (
            {"N": 0.85, "L": 0.68, "H": 0.50}
            if scope_changed
            else {"N": 0.85, "L": 0.62, "H": 0.27}
        )
        pr = pr_values[metrics["PR"]]
    except KeyError:
        return None

    iss = 1 - (1 - c) * (1 - i) * (1 - a)
    if scope_changed:
        impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15
    else:
        impact = 6.42 * iss
    exploitability = 8.22 * av * ac * pr * ui
    if impact <= 0:
        return "LOW"
    raw_score = (
        min(1.08 * (impact + exploitability), 10)
        if scope_changed
        else min(impact + exploitability, 10)
    )
    score = math.ceil(raw_score * 10 - 1e-9) / 10
    if score >= 9.0:
        return "CRITICAL"
    if score >= 7.0:
        return "HIGH"
    if score >= 4.0:
        return "MEDIUM"
    return "LOW"


def osv_resolver(vuln_id: str) -> str | None:
    """Resolve a qualitative severity from the free OSV API, if available."""
    url = f"{OSV_API_URL}/{urllib.parse.quote(vuln_id, safe='')}"
    try:
        with urllib.request.urlopen(url, timeout=OSV_TIMEOUT_SECONDS) as response:
            payload: dict[str, Any] = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    database_severity = (payload.get("database_specific") or {}).get("severity")
    if isinstance(database_severity, str) and database_severity.upper() in SEVERITY_ORDER:
        return database_severity.upper()
    for entry in payload.get("severity", []):
        vector = entry.get("score")
        if isinstance(vector, str) and vector.startswith("CVSS:3."):
            rating = cvss_v3_rating(vector)
            if rating is not None:
                return rating
    return None


def load_allowlist(path: Path | None, today: date) -> dict[str, dict[str, str]]:
    """Load and validate the documented vulnerability allowlist."""
    if path is None or not path.exists():
        return {}
    try:
        payload: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GateError(f"cannot read allowlist {path}: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("ignore"), list):
        raise GateError("allowlist must be an object with an 'ignore' list")

    entries: dict[str, dict[str, str]] = {}
    for item in payload["ignore"]:
        if not isinstance(item, dict):
            raise GateError("allowlist entries must be objects")
        vuln_id = str(item.get("id", "")).strip()
        reason = str(item.get("reason", "")).strip()
        expires_raw = str(item.get("expires_on", "")).strip()
        issue = str(item.get("issue", "")).strip()
        if not vuln_id:
            raise GateError("allowlist entry is missing 'id'")
        if len(reason) < 10:
            raise GateError(f"allowlist entry {vuln_id} needs a documented 'reason' (>= 10 chars)")
        if not issue.startswith(("https://", "http://")):
            raise GateError(f"allowlist entry {vuln_id} needs a valid 'issue' URL")
        try:
            expires_on = date.fromisoformat(expires_raw)
        except ValueError as exc:
            raise GateError(f"allowlist entry {vuln_id} needs 'expires_on' as YYYY-MM-DD") from exc
        if expires_on < today:
            raise GateError(f"allowlist entry {vuln_id} expired on {expires_on.isoformat()}")
        if vuln_id in entries:
            raise GateError(f"duplicate allowlist entry for {vuln_id}")
        entries[vuln_id] = {
            "reason": reason,
            "expires_on": expires_on.isoformat(),
            "issue": issue,
        }
    return entries


def resolve_severity(vuln: dict[str, Any], resolver: Callable[[str], str | None] | None) -> str:
    """Return the highest available severity, defaulting to UNKNOWN."""
    declared = vuln.get("severity")
    if isinstance(declared, str) and declared.upper() in SEVERITY_ORDER:
        return declared.upper()
    if resolver is not None:
        enriched = resolver(str(vuln.get("id", "")))
        if isinstance(enriched, str) and enriched.upper() in SEVERITY_ORDER:
            return enriched.upper()
    return "UNKNOWN"


def evaluate(
    report: dict[str, Any],
    threshold: set[str],
    allowlist: dict[str, dict[str, str]],
    resolver: Callable[[str], str | None] | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Return (blocking_findings, allowlisted_findings)."""
    dependencies = report.get("dependencies")
    if not isinstance(dependencies, list):
        raise GateError("pip-audit report must contain a 'dependencies' list")

    min_rank = min(SEVERITY_ORDER[item] for item in threshold if item in SEVERITY_ORDER)
    blocking: list[dict[str, str]] = []
    accepted: list[dict[str, str]] = []
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            raise GateError("dependency entries must be objects")
        package = str(dependency.get("name", "unknown"))
        version = str(dependency.get("version", "unknown"))
        for vuln in dependency.get("vulns", []):
            if not isinstance(vuln, dict):
                raise GateError("vulnerability entries must be objects")
            vuln_id = str(vuln.get("id", "UNKNOWN"))
            severity = resolve_severity(vuln, resolver)
            finding = {
                "id": vuln_id,
                "package": package,
                "version": version,
                "severity": severity,
                "fix_versions": ", ".join(vuln.get("fix_versions") or []),
            }
            if severity == "UNKNOWN" or SEVERITY_ORDER.get(severity, min_rank) >= min_rank:
                if vuln_id in allowlist:
                    accepted.append(finding)
                else:
                    blocking.append(finding)
    return blocking, accepted


def render_summary(
    blocking: list[dict[str, str]], accepted: list[dict[str, str]], threshold: set[str]
) -> str:
    """Render a secret-free Markdown summary for the CI job summary."""
    lines = [
        "## pip-audit gate",
        "",
        f"- Threshold: `{', '.join(sorted(threshold))}` (missing CVSS = `UNKNOWN` -> fail-closed)",
        f"- Blocking findings: **{len(blocking)}**",
        f"- Documented allowlist exceptions: **{len(accepted)}**",
        "",
    ]
    if blocking:
        lines += ["| ID | Package | Version | Severity | Fix |", "|---|---|---|---|---|"]
        for item in sorted(
            blocking,
            key=lambda row: (-SEVERITY_ORDER.get(row["severity"], 0), row["package"], row["id"]),
        ):
            lines.append(
                f"| `{item['id']}` | `{item['package']}` | `{item['version']}` "
                f"| {item['severity']} | {item['fix_versions'] or '—'} |"
            )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="pip-audit JSON report")
    parser.add_argument(
        "--min-severity", default=DEFAULT_SEVERITY, help="comma-separated failing severities"
    )
    parser.add_argument(
        "--allowlist", type=Path, default=None, help="JSON allowlist with reason, expiry and issue"
    )
    parser.add_argument(
        "--enrich-osv", action="store_true", help="resolve missing severities via the free OSV API"
    )
    parser.add_argument(
        "--summary", type=Path, default=None, help="write a secret-free Markdown summary"
    )
    parser.add_argument(
        "--today", type=date.fromisoformat, default=None, help="override today's date (testing)"
    )
    args = parser.parse_args(argv)

    today = args.today or datetime.now(UTC).date()
    try:
        threshold = parse_severities(args.min_severity)
        allowlist = load_allowlist(args.allowlist, today)
        try:
            report: dict[str, Any] = json.loads(args.report.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise GateError(f"cannot read report {args.report}: {exc}") from exc

        resolver: Callable[[str], str | None] | None = None
        if args.enrich_osv:
            vuln_ids = sorted(
                {
                    str(vuln.get("id", ""))
                    for dep in report.get("dependencies", [])
                    for vuln in dep.get("vulns", [])
                }
            )
            with ThreadPoolExecutor(max_workers=OSV_WORKERS) as pool:
                cache: dict[str, str | None] = dict(
                    zip(vuln_ids, pool.map(osv_resolver, vuln_ids), strict=True)
                )
            resolver = cache.get

        blocking, accepted = evaluate(report, threshold, allowlist, resolver)
    except GateError as exc:
        print(f"pip-audit gate error: {exc}", file=sys.stderr)
        return 2

    summary = render_summary(blocking, accepted, threshold)
    if args.summary is not None:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        args.summary.write_text(summary, encoding="utf-8")
    print(summary, end="")
    return 1 if blocking else 0


if __name__ == "__main__":
    raise SystemExit(main())
