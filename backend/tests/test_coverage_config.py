"""The coverage gate is itself part of task 1's acceptance, so it is tested.

A plain substring check is easy to defeat: appending a second
``--cov-fail-under=0`` wins over an earlier 80, and dropping ``--cov``
disables measurement altogether while leaving the 80 in place. These
assertions target the effective configuration instead.
"""

import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"

MINIMUM_COVERAGE = 80
REQUIRED_OMIT_PATTERNS = {"*/migrations/*", "*/_generated/*"}


def _config() -> dict:
    return tomllib.loads(PYPROJECT.read_text())


def _addopts() -> list[str]:
    addopts = _config()["tool"]["pytest"]["ini_options"]["addopts"]
    return addopts if isinstance(addopts, list) else addopts.split()


def _flag_values(prefix: str) -> list[str]:
    return [opt.split("=", 1)[1] for opt in _addopts() if opt.startswith(f"{prefix}=")]


def test_coverage_measurement_is_switched_on() -> None:
    # A --cov-fail-under without a --cov measures nothing and always passes.
    assert _flag_values("--cov"), "--cov is missing, so coverage is not measured"


def test_effective_coverage_floor_is_at_least_eighty() -> None:
    # Arrange: the last occurrence is the one pytest honours.
    values = _flag_values("--cov-fail-under")

    # Assert
    assert values, "--cov-fail-under is missing"
    assert float(values[-1]) >= MINIMUM_COVERAGE


def test_branch_coverage_is_enabled() -> None:
    assert _config()["tool"]["coverage"]["run"]["branch"] is True


def test_namespace_packages_are_measured() -> None:
    # Without this, a subpackage lacking __init__.py is invisible to coverage
    # and its untested statements never count against the gate.
    assert _config()["tool"]["coverage"]["report"]["include_namespace_packages"] is True


def test_only_migrations_and_generated_files_are_excluded() -> None:
    # Arrange: an exact set, so nobody can quietly omit application code.
    omit = set(_config()["tool"]["coverage"]["run"]["omit"])

    # Assert
    assert REQUIRED_OMIT_PATTERNS <= omit
    assert omit - REQUIRED_OMIT_PATTERNS == {"*/__main__.py"}
