"""Unit tests for the Stage DoD gate orchestrator (PS-20)."""

from __future__ import annotations

import io
import json
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scripts import stage_dod_gate as gate


def _gate(
    tmp_path: Path,
    options: gate.Options,
    monkeypatch: pytest.MonkeyPatch,
    *,
    docker: bool = False,
) -> gate.StageGate:
    obj = gate.StageGate(options, root=gate.ROOT, reports_dir=tmp_path / "reports")
    monkeypatch.setattr(obj, "_docker_ok", lambda: docker)
    monkeypatch.setattr(obj, "_run", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(obj, "stage_build", lambda: gate.StageResult("build", "passed"))
    return obj


def _by_name(results: list[gate.StageResult]) -> dict[str, gate.StageResult]:
    return {item.name: item for item in results}


def test_parse_options_flags() -> None:
    opts = gate.parse_options(["--full", "--json", "--report", "reports/gate.json"])
    assert opts.full is True
    assert opts.json_output is True
    assert opts.report == Path("reports/gate.json")


def test_parse_options_rejects_full_with_skip_docker() -> None:
    with pytest.raises(SystemExit) as exc:
        gate.parse_options(["--full", "--skip-docker"])
    assert exc.value.code == 2


def test_env_guard_blocks_prod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "prod")
    obj = _gate(tmp_path, gate.Options(), monkeypatch)
    results = _by_name(obj.execute())
    assert results["env"].status == "failed"
    assert "prod" in results["env"].reason
    assert results["lint"].status == "skipped"
    assert "env guard" in results["lint"].reason


def test_fast_gate_marks_missing_docker_as_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    obj = _gate(tmp_path, gate.Options(), monkeypatch, docker=False)
    results = _by_name(obj.execute())
    assert results["env"].status == "passed"
    assert results["lint"].status == "passed"
    assert results["typecheck"].status == "passed"
    assert results["unit"].status == "passed"
    assert results["contract"].status == "passed"
    assert results["integration"].status == "skipped"
    assert results["migration"].status == "skipped"
    assert results["docker-build"].status == "skipped"
    assert results["e2e"].status == "skipped"
    assert results["chaos"].status == "skipped"
    assert results["installer"].status == "passed"
    assert results["docs"].status == "passed"
    assert not any(item.status == "failed" for item in results.values())


def test_skip_docker_avoids_docker_stages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    obj = _gate(tmp_path, gate.Options(skip_docker=True), monkeypatch, docker=True)
    results = _by_name(obj.execute())
    for name in ("integration", "migration", "docker-build"):
        assert results[name].status == "skipped"
        assert "--skip-docker" in results[name].reason
    assert results["lint"].status == "passed"


def test_full_gate_fails_without_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    obj = _gate(tmp_path, gate.Options(full=True), monkeypatch, docker=False)
    results = _by_name(obj.execute())
    for name in ("integration", "migration", "docker-build", "e2e", "chaos"):
        assert results[name].status == "failed", name
        assert "--full" in results[name].reason


def test_full_gate_fails_when_stack_not_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    obj = _gate(tmp_path, gate.Options(full=True), monkeypatch, docker=True)
    monkeypatch.setattr(
        obj,
        "_stack_ready",
        lambda: (False, "compose services not running: postgres, qdrant, redis, api"),
    )
    monkeypatch.setattr(obj, "stage_migration", lambda: gate.StageResult("migration", "passed"))
    results = _by_name(obj.execute())
    assert results["e2e"].status == "failed"
    assert results["chaos"].status == "failed"
    assert "compose services" in results["e2e"].reason


def test_e2e_flag_enables_only_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    obj = _gate(tmp_path, gate.Options(e2e=True), monkeypatch, docker=False)
    monkeypatch.setattr(obj, "_stack_ready", lambda: (False, "Docker daemon unavailable"))
    results = _by_name(obj.execute())
    assert results["e2e"].status == "failed"
    assert results["chaos"].status == "skipped"


def test_format_table_contains_counts() -> None:
    results = [
        gate.StageResult("lint", "passed", 1.0, "ruff"),
        gate.StageResult("e2e", "failed", 2.0, "stack unavailable"),
        gate.StageResult("chaos", "skipped", 0.0, "not requested"),
    ]
    table = gate.format_table(results)
    assert "| lint | PASSED |" in table
    assert "Totals: 1 passed, 1 failed, 1 skipped" in table


def test_main_json_and_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(gate.shutil, "which", lambda _name: "/usr/bin/uv")
    monkeypatch.setattr(
        gate.StageGate,
        "execute",
        lambda self: [gate.StageResult("lint", "passed", 0.1, "ruff")],
    )
    report = tmp_path / "stage.json"
    code = gate.main(["--json", "--report", str(report)])
    assert code == 0
    payload: dict[str, Any] = json.loads(capsys.readouterr().out)
    assert payload["summary"] == {"passed": 1, "failed": 0, "skipped": 0}
    assert json.loads(report.read_text(encoding="utf-8")) == payload


def test_main_returns_one_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(gate.shutil, "which", lambda _name: "/usr/bin/uv")
    monkeypatch.setattr(
        gate.StageGate,
        "execute",
        lambda self: [gate.StageResult("integration", "failed", 0.1, "pytest failed")],
    )
    assert gate.main([]) == 1
    assert "Totals: 0 passed, 1 failed, 0 skipped" in capsys.readouterr().out


def test_validate_build_artifacts(tmp_path: Path) -> None:
    version = gate.version_from_source(gate.ROOT)
    wheel = tmp_path / f"oriahs-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name in (
            "app/main.py",
            "oriahs/__init__.py",
            "oriahs/qdrant_collections.yaml",
            "oriahs/data/alembic.ini",
            "oriahs/data/alembic/env.py",
        ):
            archive.writestr(name, "# placeholder\n")
        archive.writestr(
            "oriahs-0.0.0.dist-info/METADATA",
            f"Metadata-Version: 2.3\nName: oriahs\nVersion: {version}\n",
        )
    sdist = tmp_path / f"oriahs-{version}.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        for name in ("pyproject.toml", "README.md", "LICENSE", "install.py"):
            data = b"placeholder"
            info = tarfile.TarInfo(f"oriahs-{version}/{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    assert gate.validate_build_artifacts(tmp_path, version) == []
    wheel.unlink()
    assert gate.validate_build_artifacts(tmp_path, version)


def test_required_files_exist() -> None:
    missing = [name for name in gate.REQUIRED_FILES if not (gate.ROOT / name).is_file()]
    assert missing == []
