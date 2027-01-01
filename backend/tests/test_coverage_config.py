"""The coverage gate itself is part of task 1's acceptance, so it is tested.

These assertions fail loudly if someone weakens the gate or stops excluding
migrations and generated files.
"""

import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _config() -> dict:
    return tomllib.loads(PYPROJECT.read_text())


def test_pytest_enforces_an_eighty_percent_coverage_floor() -> None:
    # Arrange
    addopts = _config()["tool"]["pytest"]["ini_options"]["addopts"]

    # Assert
    assert "--cov-fail-under=80" in addopts


def test_migrations_are_excluded_from_coverage() -> None:
    # Arrange
    omit = _config()["tool"]["coverage"]["run"]["omit"]

    # Assert
    assert "*/migrations/*" in omit


def test_generated_files_are_excluded_from_coverage() -> None:
    # Arrange
    omit = _config()["tool"]["coverage"]["run"]["omit"]

    # Assert
    assert "*/_generated/*" in omit
