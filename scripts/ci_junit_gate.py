#!/usr/bin/env python3
"""CI JUnit gate for nightly e2e/chaos suites (PS-10).

Parses pytest JUnit XML reports and fails when mandatory suites did not
actually execute (e.g. silently deselected by ``addopts`` or skipped because
Docker/infrastructure was unavailable) or reported failures/errors.

Usage:
    python scripts/ci_junit_gate.py reports/e2e.xml --label e2e --min-passed 1

When ``GITHUB_STEP_SUMMARY`` is set, a Markdown summary is appended to it.
"""

import argparse
import os
import sys
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SuiteStats:
    """Aggregated JUnit counts for a single report."""

    label: str
    tests: int
    passed: int
    failures: int
    errors: int
    skipped: int


def parse_junit(path: Path, label: str) -> SuiteStats:
    """Count passed/failed/error/skipped cases in a pytest JUnit XML file."""
    root = ET.parse(path).getroot()  # noqa: S314 - local pytest-generated XML
    passed = failures = errors = skipped = 0
    for case in root.iter("testcase"):
        if case.find("failure") is not None:
            failures += 1
        elif case.find("error") is not None:
            errors += 1
        elif case.find("skipped") is not None:
            skipped += 1
        else:
            passed += 1
    return SuiteStats(
        label=label,
        tests=passed + failures + errors + skipped,
        passed=passed,
        failures=failures,
        errors=errors,
        skipped=skipped,
    )


def format_summary(stats: Sequence[SuiteStats]) -> str:
    """Render a human-readable Markdown summary."""
    lines = [
        "## CI suite execution summary",
        "",
        "| Suite | Tests | Passed | Failed | Errors | Skipped |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for item in stats:
        lines.append(
            f"| {item.label} | {item.tests} | {item.passed} | "
            f"{item.failures} | {item.errors} | {item.skipped} |"
        )
    return "\n".join(lines)


def evaluate(stats: Sequence[SuiteStats], *, min_passed: int, max_skipped: int | None) -> list[str]:
    """Return reasons why the gate should fail (empty means success)."""
    problems: list[str] = []
    if not stats:
        return ["no JUnit reports were provided"]
    total_passed = sum(item.passed for item in stats)
    total_skipped = sum(item.skipped for item in stats)
    total_failed = sum(item.failures + item.errors for item in stats)
    total_tests = sum(item.tests for item in stats)
    if total_tests == 0:
        problems.append("zero test cases executed")
    if total_passed < min_passed:
        problems.append(
            f"only {total_passed} passed (required >= {min_passed}); "
            "suite was deselected, skipped or could not run"
        )
    if total_failed:
        problems.append(f"{total_failed} failed/errored test cases")
    if max_skipped is not None and total_skipped > max_skipped:
        problems.append(f"{total_skipped} skipped (max allowed {max_skipped})")
    return problems


def write_summary(summary: str, path: Path | None) -> None:
    """Append the summary to GITHUB_STEP_SUMMARY when configured."""
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(summary + "\n")


def build_parser() -> argparse.ArgumentParser:
    """CLI parser for the JUnit gate."""
    parser = argparse.ArgumentParser(description="Fail CI when a mandatory suite did not run.")
    parser.add_argument("reports", type=Path, nargs="*", help="pytest JUnit XML files")
    parser.add_argument("--label", default="suite", help="Name of the suite in the summary")
    parser.add_argument(
        "--min-passed", type=int, default=1, help="Minimum passed test cases (default: 1)"
    )
    parser.add_argument(
        "--max-skipped", type=int, default=None, help="Maximum allowed skipped test cases"
    )
    parser.add_argument(
        "--summary-file",
        type=Path,
        default=None,
        help="Markdown summary output (default: $GITHUB_STEP_SUMMARY)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns a process exit code."""
    args = build_parser().parse_args(argv)
    summary_file = args.summary_file
    if summary_file is None and os.environ.get("GITHUB_STEP_SUMMARY"):
        summary_file = Path(os.environ["GITHUB_STEP_SUMMARY"])

    if not args.reports:
        message = "No JUnit XML reports found — mandatory suite did not run."
        print(message, file=sys.stderr)
        write_summary(f"## CI suite execution summary\n\n**FAILED**: {message}", summary_file)
        return 2

    try:
        stats = [parse_junit(path, args.label) for path in args.reports]
    except (OSError, ET.ParseError) as exc:
        message = f"Cannot read JUnit report: {exc}"
        print(message, file=sys.stderr)
        write_summary(f"## CI suite execution summary\n\n**FAILED**: {message}", summary_file)
        return 2

    summary = format_summary(stats)
    problems = evaluate(stats, min_passed=args.min_passed, max_skipped=args.max_skipped)
    if problems:
        summary += "\n**FAILED**:\n" + "\n".join(f"- {problem}" for problem in problems)
    else:
        summary += "\n**PASSED**: mandatory suite executed successfully."
    print(summary)
    write_summary(summary, summary_file)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
