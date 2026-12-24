#!/usr/bin/env python3
"""Chaos engineering weekly runner (PR-09, PS-08).

Executes the ``tests/chaos`` pytest suite (kill Qdrant, delay reranker, fill
Redis cache, trace validation) against a running non-prod stack, parses the
JUnit XML into a JSON report, updates Prometheus chaos metrics and exits with
a non-zero code if any scenario fails or infrastructure is unavailable.
"""

import argparse
import asyncio
import json
import logging
import shlex
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from prometheus_client import CollectorRegistry, push_to_gateway

from app.config import ChaosConfig, get_settings
from app.observability import metrics as chaos_metrics

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

SCENARIOS = ("kill_qdrant", "delay_reranker", "fill_redis_cache", "trace_validation")


def _port_open(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _container_state(container: str) -> str:
    try:
        result = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Running}}", container],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker unavailable: {exc}"
    if result.returncode != 0:
        return f"container missing: {result.stderr.strip()}"
    return "running" if result.stdout.strip() == "true" else "stopped"


def _infra_status(config: ChaosConfig) -> dict[str, str]:
    """Report availability of the local chaos stack without injecting faults."""
    statuses = {
        "qdrant_container": _container_state(config.qdrant_container_name),
        "redis_container": _container_state(config.redis_container_name),
        "qdrant_port": (
            "ok" if _port_open(config.qdrant_host, config.qdrant_port) else "unreachable"
        ),
        "redis_port": ("ok" if _port_open(config.redis_host, config.redis_port) else "unreachable"),
    }
    parts = urlsplit(config.api_base_url)
    statuses["api_port"] = (
        "ok" if _port_open(parts.hostname or "localhost", parts.port or 80) else "unreachable"
    )
    return statuses


def _parse_junit(xml_path: Path) -> dict[str, Any]:
    """Convert pytest JUnit XML into a structured scenario report."""
    tree = ET.parse(xml_path)  # noqa: S314 - local pytest-generated XML
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    tests: dict[str, Any] = {}
    for suite in suites:
        for case in suite.findall("testcase"):
            name = case.attrib.get("name", "unknown")
            entry: dict[str, Any] = {
                "name": name,
                "status": "passed",
                "duration_ms": int(float(case.attrib.get("time", 0)) * 1000),
                "errors": [],
            }
            failure = case.find("failure")
            error = case.find("error")
            skipped = case.find("skipped")
            if failure is not None or error is not None:
                node = failure if failure is not None else error
                entry["status"] = "failed"
                assert node is not None
                entry["errors"].append(node.attrib.get("message") or (node.text or "").strip())
            elif skipped is not None:
                entry["status"] = "skipped"
                entry["errors"].append(skipped.attrib.get("message") or "skipped")
            tests[name] = entry
    return tests


class ChaosRunner:
    """Orchestrates weekly chaos scenarios and generates a JSON report."""

    def __init__(
        self,
        config: ChaosConfig,
        output_dir: Path,
        *,
        dry_run: bool = False,
        upload_metrics: bool = False,
        upload_s3: bool = False,
        pytest_args: list[str] | None = None,
    ) -> None:
        # Production guard must fire before any destructive operation.
        config.ensure_non_production()
        self.config = config
        self.output_dir = output_dir
        self.dry_run = dry_run
        self.upload_metrics = upload_metrics
        self.upload_s3 = upload_s3
        self.pytest_args = pytest_args or []
        self.timestamp = datetime.now(UTC)
        self.results: dict[str, Any] = {
            "timestamp": self.timestamp.isoformat(),
            "environment": config.environment,
            "config": {
                "qdrant_container_name": config.qdrant_container_name,
                "redis_container_name": config.redis_container_name,
                "api_base_url": config.api_base_url,
                "redis_maxmemory_mb": config.redis_maxmemory_mb,
                "redis_fill_percentage": config.redis_fill_percentage,
                "search_slo_ms": config.search_slo_ms,
                "report_s3_bucket": config.report_s3_bucket,
                "metrics_port": config.metrics_port,
            },
            "scenarios": list(SCENARIOS),
            "tests": {},
            "summary": {
                "total_tests": 0,
                "passed_tests": 0,
                "failed_tests": 0,
                "skipped_tests": 0,
                "total_duration_ms": 0,
            },
        }

    def build_command(self, junit_path: Path) -> list[str]:
        """Build the pytest command running the real chaos scenarios."""
        return [
            sys.executable,
            "-m",
            "pytest",
            "tests/chaos",
            "-m",
            "chaos",
            "-o",
            "addopts=",
            "--junitxml",
            str(junit_path),
            "-v",
            *self.pytest_args,
        ]

    async def run(self) -> int:
        """Run scenarios (or print the dry-run plan) and write the JSON report."""
        if self.dry_run:
            plan = {
                "dry_run": True,
                "environment": self.config.environment,
                "infra": _infra_status(self.config),
                "scenarios": list(SCENARIOS),
                "command": " ".join(self.build_command(Path("<junit.xml>"))),
            }
            logger.info("Chaos dry-run: %s", json.dumps(plan, indent=2))
            return 0

        self.output_dir.mkdir(parents=True, exist_ok=True)
        junit_path = self.output_dir / f"junit_{self.timestamp.strftime('%Y%m%d_%H%M%S')}.xml"
        command = self.build_command(junit_path)
        self.results["command"] = command
        logger.info("Starting chaos engineering weekly run: %s", " ".join(command))

        start = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            stdout, _ = await asyncio.wait_for(
                proc.communicate(), timeout=self.config.run_timeout_seconds
            )
            returncode = proc.returncode if proc.returncode is not None else 1
            output = stdout.decode("utf-8", errors="replace") if stdout else ""
        except TimeoutError:
            returncode = 124
            output = f"Chaos run exceeded {self.config.run_timeout_seconds}s timeout"
        except OSError as exc:
            returncode = 3
            output = f"Failed to launch pytest: {exc}"

        self.results["summary"]["total_duration_ms"] = int((time.monotonic() - start) * 1000)
        self.results["exit_code"] = returncode
        self.results["pytest_output_tail"] = "\n".join(output.splitlines()[-40:])

        if junit_path.exists():
            tests = _parse_junit(junit_path)
            self.results["tests"] = tests
            self.results["junit_file"] = str(junit_path)
            self._update_metrics(tests)
        else:
            self.results["errors"] = [output or "pytest produced no JUnit report"]
            chaos_metrics.chaos_last_run_timestamp.set(time.time())

        summary = self.results["summary"]
        summary["total_tests"] = len(self.results["tests"])
        summary["passed_tests"] = sum(
            1 for t in self.results["tests"].values() if t["status"] == "passed"
        )
        summary["failed_tests"] = sum(
            1 for t in self.results["tests"].values() if t["status"] == "failed"
        )
        summary["skipped_tests"] = sum(
            1 for t in self.results["tests"].values() if t["status"] == "skipped"
        )
        logger.info("Chaos run completed: %s", summary)

        report_file = self._write_report()
        self.results["metadata"] = {
            "generated_by": "OriaHS Chaos Runner",
            "version": "2.0.0",
            "output_file": str(report_file),
        }
        # Rewrite report with metadata included (no second log line).
        self._write_report(report_file, log=False)

        if self.upload_metrics:
            await self._upload_metrics()
        if self.upload_s3:
            await self._upload_to_s3(report_file)

        if returncode != 0 or summary["failed_tests"] > 0:
            return 1
        if summary["skipped_tests"] > 0 or summary["total_tests"] == 0:
            logger.error("Chaos scenarios were skipped or none ran (infra unavailable)")
            return 2
        return 0

    def _update_metrics(self, tests: dict[str, Any]) -> None:
        for name, entry in tests.items():
            scenario = name.split("::")[0]
            if entry["status"] == "passed":
                chaos_metrics.chaos_scenarios_passed_total.labels(scenario=scenario).inc()
            elif entry["status"] == "failed":
                chaos_metrics.chaos_scenarios_failed_total.labels(scenario=scenario).inc()
        chaos_metrics.chaos_last_run_timestamp.set(time.time())

    def _write_report(self, path: Path | None = None, *, log: bool = True) -> Path:
        target = (
            path
            or self.output_dir / f"chaos_report_{self.timestamp.strftime('%Y%m%d_%H%M%S')}.json"
        )
        target.write_text(json.dumps(self.results, indent=2, default=str))
        if log:
            logger.info("Report generated: %s", target)
        return target

    async def _upload_metrics(self) -> None:
        if not self.config.metrics_gateway:
            logger.warning("CHAOS_METRICS_GATEWAY is not set; skipping metrics upload")
            return
        registry = CollectorRegistry()
        registry.register(chaos_metrics.chaos_scenarios_passed_total)
        registry.register(chaos_metrics.chaos_scenarios_failed_total)
        registry.register(chaos_metrics.chaos_last_run_timestamp)
        try:
            await asyncio.to_thread(
                push_to_gateway,
                gateway=self.config.metrics_gateway,
                job="chaos_engineering",
                registry=registry,
            )
            logger.info("Chaos metrics pushed to %s", self.config.metrics_gateway)
        except Exception as exc:
            logger.error("Failed to upload metrics: %s", exc)

    async def _upload_to_s3(self, report_file: Path) -> None:
        if not self.config.report_s3_bucket:
            logger.warning("CHAOS_REPORT_S3_BUCKET is not set; skipping S3 upload")
            return

        def _upload() -> None:
            import boto3

            boto3.client("s3").upload_file(
                str(report_file), self.config.report_s3_bucket or "", report_file.name
            )

        try:
            await asyncio.to_thread(_upload)
            logger.info("Report uploaded to S3 bucket %s", self.config.report_s3_bucket)
        except Exception as exc:
            logger.error("Failed to upload report to S3: %s", exc)


def build_parser() -> argparse.ArgumentParser:
    """CLI parser for the weekly chaos runner."""
    parser = argparse.ArgumentParser(
        description="Run OriaHS weekly chaos scenarios against a non-prod stack."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate non-prod guard and print the plan without injecting faults.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory for JSON/JUnit reports (default: CHAOS_REPORT_OUTPUT_DIR).",
    )
    parser.add_argument(
        "--pytest-args",
        default="",
        help="Extra arguments passed to pytest (shell-quoted string).",
    )
    parser.add_argument(
        "--upload-metrics",
        action="store_true",
        help="Push chaos metrics to CHAOS_METRICS_GATEWAY (Prometheus Pushgateway).",
    )
    parser.add_argument(
        "--upload-s3",
        action="store_true",
        help="Upload the JSON report to CHAOS_REPORT_S3_BUCKET.",
    )
    return parser


async def main(argv: list[str] | None = None) -> int:
    """Entry point; returns a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    config = get_settings().chaos
    config.ensure_non_production()
    output_dir = args.output_dir or Path(config.report_output_dir)
    runner = ChaosRunner(
        config,
        output_dir,
        dry_run=args.dry_run,
        upload_metrics=args.upload_metrics,
        upload_s3=args.upload_s3,
        pytest_args=shlex.split(args.pytest_args),
    )
    return await runner.run()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
