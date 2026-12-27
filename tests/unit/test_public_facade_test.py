"""PS-13: public `oriahs` facade, wheel metadata, extras and console scripts."""

from __future__ import annotations

import importlib.metadata
import subprocess
import sys
import tomllib
from importlib import resources
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI

import oriahs
from app import __version__
from oriahs import cli as public_cli

ROOT = Path(__file__).resolve().parents[2]

PUBLIC_NAMES = (
    "__version__",
    "create_app",
    "get_settings",
    "AppConfig",
    "SearchRequest",
    "SearchResponse",
    "IndexRequest",
    "IndexResponse",
    "AuthContext",
)


def test_public_facade_exports() -> None:
    for name in PUBLIC_NAMES:
        assert hasattr(oriahs, name), f"missing public export: {name}"
        assert name in oriahs.__all__
    assert oriahs.__version__ == __version__
    assert oriahs.__version__ == importlib.metadata.version("oriahs")
    assert isinstance(oriahs.create_app(), FastAPI)


def test_py_typed_markers() -> None:
    assert resources.files("oriahs").joinpath("py.typed").is_file()
    assert resources.files("app").joinpath("py.typed").is_file()


def test_init_qdrant_resolves_config() -> None:
    from app.cli.init_qdrant import resolve_default_config

    assert resolve_default_config().is_file()


def test_pyproject_packages_extras_and_scripts() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    wheel = data["tool"]["hatch"]["build"]["targets"]["wheel"]

    assert wheel["packages"] == ["app", "oriahs"]
    assert "qdrant_collections.yaml" in wheel["force-include"]

    runtime = {dep.split(">=")[0].split("[")[0].lower() for dep in project["dependencies"]}
    assert "pytest-mock" not in runtime
    for heavy in (
        "torch",
        "flagembedding",
        "sentence-transformers",
        "pyarrow",
        "boto3",
        "scikit-learn",
        "fasttext-wheel",
        "cyrtranslit",
    ):
        assert heavy not in runtime

    extras = project["optional-dependencies"]
    assert {"embedding", "rerank", "eval", "langid", "all"} <= set(extras)
    all_names = {dep.split(">=")[0].lower() for dep in extras["all"]}
    for extra in ("embedding", "rerank", "eval", "langid"):
        assert {dep.split(">=")[0].lower() for dep in extras[extra]} <= all_names

    dev = data["dependency-groups"]["dev"]
    assert any(dep.startswith("pytest-mock") for dep in dev)

    scripts = project["scripts"]
    assert {
        "oriahs",
        "oriahs-api",
        "oriahs-eval",
        "oriahs-migrate",
        "oriahs-init-qdrant",
        "oriahs-manage-api-keys",
    } <= set(scripts)
    assert all(target.startswith("oriahs.cli:") for target in scripts.values())


def test_console_scripts_are_installed() -> None:
    entry_points = {ep.name for ep in importlib.metadata.entry_points(group="console_scripts")}
    assert {
        "oriahs-api",
        "oriahs-eval",
        "oriahs-migrate",
        "oriahs-init-qdrant",
        "oriahs-manage-api-keys",
    } <= entry_points


def test_cli_version_and_help(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    public_cli.main(["version"])
    assert capsys.readouterr().out.strip() == __version__

    with pytest.raises(SystemExit) as exc:
        public_cli.main(["--help"])
    assert exc.value.code == 0
    assert "serve" in capsys.readouterr().out

    for entry in (
        public_cli.eval_main,
        public_cli.migrate_main,
        public_cli.init_qdrant_main,
        public_cli.manage_api_keys_main,
    ):
        monkeypatch.setattr("sys.argv", ["oriahs-cmd", "--help"])
        with pytest.raises(SystemExit) as exc:
            entry()
        assert exc.value.code == 0
        capsys.readouterr()


def test_facade_import_does_not_load_heavy_ml_stack() -> None:
    code = (
        "import sys, oriahs; "
        "heavy = {'torch', 'FlagEmbedding', 'sentence_transformers'}; "
        "assert not (heavy & set(sys.modules)), heavy & set(sys.modules); "
        "assert oriahs.__version__"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_publish_workflow_uses_trusted_publishing() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "publish-pypi.yml").read_text(encoding="utf-8")
    )
    triggers = workflow.get("on", workflow.get(True))
    assert triggers["push"]["tags"] == ["v*.*.*"]
    assert "workflow_dispatch" in triggers
    publish = workflow["jobs"]["publish"]
    assert publish["permissions"] == {"id-token": "write"}
    assert publish["environment"]["name"] == "pypi"
    assert "pypa/gh-action-pypi-publish" in str(publish["steps"])
