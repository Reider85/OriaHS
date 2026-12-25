"""Unit tests for the CI JUnit gate (PS-10)."""

from pathlib import Path

import pytest

from scripts.ci_junit_gate import SuiteStats, evaluate, format_summary, main, parse_junit

PASSING_XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" tests="3" errors="0" failures="0" skipped="1">
    <testcase classname="t" name="test_one" time="0.1" />
    <testcase classname="t" name="test_two" time="0.2" />
    <testcase classname="t" name="test_three" time="0.0">
      <skipped message="requires GPU" />
    </testcase>
  </testsuite>
</testsuites>
"""

SKIPPED_ONLY_XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="pytest" tests="2" errors="0" failures="0" skipped="2">
  <testcase classname="t" name="test_one" time="0.0">
    <skipped message="Chaos infra unavailable" />
  </testcase>
  <testcase classname="t" name="test_two" time="0.0">
    <skipped message="Chaos infra unavailable" />
  </testcase>
</testsuite>
"""

EMPTY_XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites></testsuites>
"""

FAILING_XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="pytest" tests="2" errors="1" failures="1" skipped="0">
  <testcase classname="t" name="test_one" time="0.1">
    <failure message="assert 1 == 2" />
  </testcase>
  <testcase classname="t" name="test_two" time="0.1">
    <error message="FixtureNotFoundError" />
  </testcase>
</testsuite>
"""


def _write(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path


def test_parse_junit_counts_all_outcomes(tmp_path: Path) -> None:
    stats = parse_junit(_write(tmp_path / "junit.xml", PASSING_XML), "e2e")
    assert stats == SuiteStats(label="e2e", tests=3, passed=2, failures=0, errors=0, skipped=1)


def test_evaluate_accepts_partial_skips() -> None:
    stats = [SuiteStats("e2e", 3, 2, 0, 0, 1)]
    assert evaluate(stats, min_passed=1, max_skipped=None) == []
    assert evaluate(stats, min_passed=1, max_skipped=0) == ["1 skipped (max allowed 0)"]


@pytest.mark.parametrize(
    ("xml", "expected_reason"),
    [
        (EMPTY_XML, "zero test cases executed"),
        (SKIPPED_ONLY_XML, "only 0 passed"),
        (FAILING_XML, "2 failed/errored test cases"),
    ],
)
def test_evaluate_rejects_silent_or_failing_runs(
    tmp_path: Path, xml: str, expected_reason: str
) -> None:
    stats = [parse_junit(_write(tmp_path / "junit.xml", xml), "chaos")]
    problems = evaluate(stats, min_passed=1, max_skipped=None)
    assert any(expected_reason in problem for problem in problems)


def test_format_summary_contains_counts() -> None:
    stats = SuiteStats("e2e", 3, 2, 0, 0, 1)
    text = format_summary([stats])
    assert "| e2e | 3 | 2 | 0 | 0 | 1 |" in text


def test_main_passes_and_writes_step_summary(tmp_path: Path) -> None:
    report = _write(tmp_path / "e2e.xml", PASSING_XML)
    summary_path = tmp_path / "summary.md"
    assert main([str(report), "--label", "e2e", "--summary-file", str(summary_path)]) == 0
    content = summary_path.read_text(encoding="utf-8")
    assert "**PASSED**" in content
    assert "| e2e | 3 | 2 | 0 | 0 | 1 |" in content


def test_main_fails_on_skipped_only_without_summary_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = _write(tmp_path / "chaos.xml", SKIPPED_ONLY_XML)
    assert main([str(report), "--label", "chaos"]) == 1
    assert "**FAILED**" in capsys.readouterr().out


def test_main_fails_when_reports_missing(tmp_path: Path) -> None:
    assert main([str(tmp_path / "missing.xml")]) == 2


def test_main_fails_with_no_reports() -> None:
    assert main([]) == 2
