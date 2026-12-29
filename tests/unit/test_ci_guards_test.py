"""Regression guards for the Nightly CI failure modes (PS-10, run 52265619158).

1. Alembic ``server_default=sa.text(...)`` must be a valid PostgreSQL default
   expression: an unquoted word such as ``init`` is parsed as a column reference
   and breaks ``alembic upgrade head`` on a fresh database.
2. The ``unit`` job in ``nightly.yml`` must not inherit ``RERANKER_MOCK_MODE``:
   config default tests assert ``mock_mode is False``.
3. Alembic revision IDs must fit Alembic's ``alembic_version.version_num``
   column (VARCHAR(32)), otherwise ``upgrade head`` fails when recording the
   applied revision.
4. Nightly e2e/chaos test apps must stub bge-m3 inference and disable FastText
   auto-download; raw SQL in ``conn.execute`` breaks on SQLAlchemy 2.0.
"""

import ast
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = ROOT / "alembic" / "versions"
NIGHTLY_WORKFLOW = ROOT / ".github" / "workflows" / "nightly.yml"

_NUMERIC_LITERAL = re.compile(r"^-?\d+(?:\.\d+)?$")
_QUOTED_LITERAL = re.compile(r"^'(?:[^']|'')*'(?:::[A-Za-z_][A-Za-z0-9_ ]*)?$")
_FUNCTION_CALL = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\s*\(.*\)$")
_KEYWORDS = {"true", "false", "null"}


def _is_text_call(func: ast.expr) -> bool:
    return (isinstance(func, ast.Attribute) and func.attr == "text") or (
        isinstance(func, ast.Name) and func.id == "text"
    )


def _server_default_expressions(path: Path) -> list[tuple[int, str]]:
    """Collect string literals passed to ``sa.text(...)`` as ``server_default``."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for kw in node.keywords:
            if kw.arg != "server_default":
                continue
            value = kw.value
            if (
                isinstance(value, ast.Call)
                and _is_text_call(value.func)
                and value.args
                and isinstance(value.args[0], ast.Constant)
                and isinstance(value.args[0].value, str)
            ):
                found.append((value.lineno, value.args[0].value))
    return found


def _is_valid_default(expr: str) -> bool:
    text = expr.strip()
    return bool(
        text.lower() in _KEYWORDS
        or _NUMERIC_LITERAL.fullmatch(text)
        or _QUOTED_LITERAL.fullmatch(text)
        or _FUNCTION_CALL.fullmatch(text)
    )


def test_alembic_server_defaults_are_valid_sql_expressions() -> None:
    """Unquoted string defaults become column references in PostgreSQL."""
    migrations = sorted(MIGRATIONS_DIR.glob("*.py"))
    assert migrations, "no Alembic migrations found"

    invalid = [
        f"{path.name}:{lineno}: server_default=sa.text({expr!r})"
        for path in migrations
        for lineno, expr in _server_default_expressions(path)
        if not _is_valid_default(expr)
    ]
    assert not invalid, "invalid Alembic server_default expressions:\n" + "\n".join(invalid)


def test_model_migrations_status_default_is_quoted() -> None:
    """Regression for 010_model_migrations: ``DEFAULT init`` must be ``DEFAULT 'init'``."""
    expressions = _server_default_expressions(MIGRATIONS_DIR / "010_model_migrations.py")
    assert any(expr == "'init'" for _, expr in expressions)


def test_alembic_revision_ids_fit_version_table() -> None:
    """Alembic's default ``alembic_version.version_num`` is VARCHAR(32)."""
    too_long: list[str] = []
    for path in sorted(MIGRATIONS_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            if not any(
                isinstance(target, ast.Name) and target.id == "revision" for target in node.targets
            ):
                continue
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                revision = node.value.value
                if len(revision) > 32:
                    too_long.append(f"{path.name}: {revision!r} ({len(revision)} chars)")
    assert not too_long, "revision IDs exceed VARCHAR(32):\n" + "\n".join(too_long)


@pytest.fixture(scope="module")
def nightly_jobs() -> dict[str, object]:
    workflow = yaml.safe_load(NIGHTLY_WORKFLOW.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    assert isinstance(jobs, dict)
    return jobs


def test_nightly_unit_job_does_not_inherit_reranker_mock_mode(
    nightly_jobs: dict[str, object],
) -> None:
    """``RERANKER_MOCK_MODE=true`` leaks into config-default unit assertions."""
    workflow = yaml.safe_load(NIGHTLY_WORKFLOW.read_text(encoding="utf-8"))
    top_env = workflow.get("env") or {}
    assert "RERANKER_MOCK_MODE" not in top_env

    unit = nightly_jobs["unit"]
    assert isinstance(unit, dict)
    assert "RERANKER_MOCK_MODE" not in (unit.get("env") or {})
    for step in unit["steps"]:
        assert "RERANKER_MOCK_MODE" not in (step.get("env") or {})


@pytest.mark.parametrize("job_name", ["integration", "e2e", "nightly-eval", "chaos"])
def test_nightly_stack_jobs_enable_reranker_mock_mode(
    nightly_jobs: dict[str, object], job_name: str
) -> None:
    """Stack jobs run CPU-only and must avoid downloading the 2.3 GB reranker."""
    job = nightly_jobs[job_name]
    assert isinstance(job, dict)
    env = job.get("env") or {}
    assert env.get("RERANKER_MOCK_MODE") == "true"


def test_nightly_disables_fasttext_autodownload(nightly_jobs: dict[str, object]) -> None:
    """dl.fbaipublicfiles.com returns 403 on CI runners; fall back to langdetect.

    Scoped to stack jobs only: ``TestLangIdConfig`` asserts the default is True
    in the unit job.
    """
    workflow = yaml.safe_load(NIGHTLY_WORKFLOW.read_text(encoding="utf-8"))
    assert "LANGID_AUTO_DOWNLOAD" not in (workflow.get("env") or {})
    for name in ("integration", "e2e", "nightly-eval", "chaos"):
        job = nightly_jobs[name]
        assert isinstance(job, dict)
        assert (job.get("env") or {}).get("LANGID_AUTO_DOWNLOAD") == "false"


@pytest.mark.parametrize("conftest", ["tests/e2e/conftest.py", "tests/chaos/conftest.py"])
def test_in_process_test_apps_stub_embeddings(conftest: str) -> None:
    """In-process ASGI test apps must not download BAAI/bge-m3 (HF 429 → 504)."""
    source = (ROOT / conftest).read_text(encoding="utf-8")
    assert "patch_deterministic_embeddings" in source


def test_chaos_metrics_fixture_is_callable() -> None:
    """Chaos scenarios call ``chaos_metrics(name, value)``, not unpack a tuple."""
    tree = ast.parse((ROOT / "tests/chaos/conftest.py").read_text(encoding="utf-8"))
    callables = [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        and any(isinstance(item, ast.FunctionDef) and item.name == "__call__" for item in node.body)
    ]
    assert callables, "chaos_metrics fixture must return a callable collector"


def test_e2e_conftest_executes_only_executable_sql() -> None:
    """SQLAlchemy 2.0 rejects raw strings passed to ``Connection.execute``."""
    tree = ast.parse((ROOT / "tests/e2e/conftest.py").read_text(encoding="utf-8"))
    invalid: list[int] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "execute"
            and node.args
        ):
            continue
        arg = node.args[0]
        if isinstance(arg, ast.JoinedStr) or (
            isinstance(arg, ast.Constant) and isinstance(arg.value, str)
        ):
            invalid.append(node.lineno)
    assert not invalid, f"raw SQL strings in conn.execute at lines: {invalid}"
