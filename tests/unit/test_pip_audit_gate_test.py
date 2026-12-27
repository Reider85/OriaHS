"""Unit tests for the fail-closed pip-audit severity gate (PS-11)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from scripts.pip_audit_gate import (
    GateError,
    cvss_v3_rating,
    evaluate,
    load_allowlist,
    main,
    parse_severities,
    render_summary,
)

TODAY = date(2026, 12, 26)


def _report(*vulns: dict[str, Any], package: str = "sample") -> dict[str, Any]:
    return {"dependencies": [{"name": package, "version": "1.0.0", "vulns": list(vulns)}]}


def test_parse_severities_includes_unknown_and_rejects_garbage() -> None:
    assert parse_severities("HIGH,CRITICAL") == {"HIGH", "CRITICAL", "UNKNOWN"}
    assert parse_severities("low") == {"LOW", "UNKNOWN"}
    with pytest.raises(GateError):
        parse_severities("BOGUS")
    with pytest.raises(GateError):
        parse_severities("")


@pytest.mark.parametrize(
    ("vector", "expected"),
    [
        ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", "CRITICAL"),
        ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H", "HIGH"),
        ("CVSS:3.1/AV:L/AC:H/PR:L/UI:R/S:U/C:N/I:H/A:N", "MEDIUM"),
        ("CVSS:3.1/AV:P/AC:H/PR:H/UI:R/S:U/C:N/I:L/A:N", "LOW"),
        ("CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:N/VI:N/VA:H/SC:N/SI:N/SA:N", None),
    ],
)
def test_cvss_v3_rating(vector: str, expected: str | None) -> None:
    assert cvss_v3_rating(vector) == expected


def test_blocks_high_critical_and_missing_severity() -> None:
    report = _report(
        {"id": "CVE-H", "severity": "HIGH"},
        {"id": "CVE-C", "severity": "CRITICAL"},
        {"id": "CVE-NONE", "severity": None},
        {"id": "CVE-LOW", "severity": "LOW"},
    )
    blocking, accepted = evaluate(report, parse_severities("HIGH,CRITICAL"), {})
    assert {item["id"] for item in blocking} == {"CVE-H", "CVE-C", "CVE-NONE"}
    assert accepted == []


def test_threshold_is_configurable() -> None:
    report = _report({"id": "CVE-M", "severity": "MEDIUM"}, {"id": "CVE-C", "severity": "CRITICAL"})
    blocking, _ = evaluate(report, parse_severities("CRITICAL"), {})
    assert [item["id"] for item in blocking] == ["CVE-C"]


def test_osv_resolver_enriches_unknown_severity() -> None:
    report = _report({"id": "CVE-ENRICHED", "severity": None})
    blocking, _ = evaluate(
        report,
        parse_severities("HIGH,CRITICAL"),
        {},
        resolver=lambda vuln_id: "LOW" if vuln_id == "CVE-ENRICHED" else None,
    )
    assert blocking == []


def test_allowlist_requires_reason_expiry_and_issue(tmp_path: Path) -> None:
    valid = tmp_path / "allowlist.json"
    valid.write_text(
        json.dumps(
            {
                "ignore": [
                    {
                        "id": "CVE-1",
                        "reason": "Upstream fix pending in next release",
                        "expires_on": "2027-01-31",
                        "issue": "https://github.com/reider85/OriaHS/issues/1",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert "CVE-1" in load_allowlist(valid, TODAY)

    expired = tmp_path / "expired.json"
    expired.write_text(
        valid.read_text(encoding="utf-8").replace("2027-01-31", "2026-01-01"), encoding="utf-8"
    )
    with pytest.raises(GateError, match="expired"):
        load_allowlist(expired, TODAY)

    no_reason = tmp_path / "no-reason.json"
    no_reason.write_text(
        json.dumps(
            {
                "ignore": [
                    {
                        "id": "CVE-1",
                        "reason": "",
                        "expires_on": "2027-01-31",
                        "issue": "https://x.test",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(GateError, match="reason"):
        load_allowlist(no_reason, TODAY)


def test_allowlisted_finding_is_accepted_and_reported(tmp_path: Path) -> None:
    report_path = tmp_path / "audit.json"
    report_path.write_text(json.dumps(_report({"id": "CVE-1", "severity": None})), encoding="utf-8")
    allowlist = tmp_path / "allowlist.json"
    allowlist.write_text(
        json.dumps(
            {
                "ignore": [
                    {
                        "id": "CVE-1",
                        "reason": "No upstream fix available yet",
                        "expires_on": "2027-01-31",
                        "issue": "https://github.com/reider85/OriaHS/issues/1",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    summary_path = tmp_path / "summary.md"
    assert (
        main(
            [
                str(report_path),
                "--allowlist",
                str(allowlist),
                "--summary",
                str(summary_path),
                "--today",
                "2026-12-26",
            ]
        )
        == 0
    )
    assert "Blocking findings: **0**" in summary_path.read_text(encoding="utf-8")
    assert "Documented allowlist exceptions: **1**" in summary_path.read_text(encoding="utf-8")


def test_cli_fails_on_blocking_finding_and_summary_has_no_secrets(tmp_path: Path) -> None:
    report_path = tmp_path / "audit.json"
    report_path.write_text(
        json.dumps(
            _report({"id": "CVE-SECRET", "severity": "HIGH", "description": "ghp_secret_value"})
        ),
        encoding="utf-8",
    )
    summary_path = tmp_path / "summary.md"
    assert main([str(report_path), "--summary", str(summary_path)]) == 1
    summary = summary_path.read_text(encoding="utf-8")
    assert "CVE-SECRET" in summary
    assert "ghp_secret_value" not in summary


def test_render_summary_reports_unknown_finding() -> None:
    blocking, _ = evaluate(
        _report({"id": "CVE-X", "severity": None}), parse_severities("HIGH,CRITICAL"), {}
    )
    summary = render_summary(blocking, [], parse_severities("HIGH,CRITICAL"))
    assert "`CVE-X`" in summary
    assert "UNKNOWN" in summary
