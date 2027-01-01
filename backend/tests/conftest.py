"""A complete, obviously fake environment for every backend test.

The settings loader reads the real process environment, so any test module
that imports the application needs its variables in place *before* import
time. Assigning them in this module body is what guarantees that: pytest
imports ``conftest.py`` before it imports any test module. The autouse fixture
then re-applies the same baseline around each test, so a test that deletes a
variable to prove the fail-fast path cannot leak into its neighbours.

None of these values are real credentials, and none of them reach a service:
the suite never opens a connection.
"""

import os
from pathlib import Path
from typing import Final

import pytest

from chaos_platform.settings import ENV_PREFIX

# Pointing the loader at a tracked empty file keeps a developer's real
# backend/.env out of the suite without relying on a missing path, which the
# loader now refuses. The file is deliberately extension-less: .gitignore
# excludes every *.env variant, so an `.env`-suffixed fixture would not be
# committed and CI would not have it.
_EMPTY_ENV_FILE: Final = str(
    Path(__file__).resolve().parent / "fixtures" / "empty_env_file"
)

TEST_ENVIRONMENT: Final[dict[str, str]] = {
    "CHAOS_ENV_FILE": _EMPTY_ENV_FILE,
    "CHAOS_DATABASE_URL": "postgresql://chaos:fake-test-password@localhost:5432/chaos_test",
    "CHAOS_API_AUTH_TOKEN": "fake-test-api-token-0123456789",
}

os.environ.update(TEST_ENVIRONMENT)


@pytest.fixture(autouse=True)
def baseline_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install exactly the baseline environment around every test.

    Clearing every CHAOS_* variable first matters: without it a developer who
    exports one inherits it into the suite. An exported CHAOS_CLAUDE_API_KEY
    failed two tests, and an exported default could also mask a wrong default
    by supplying the expected value from the shell.
    """
    for name in [key for key in os.environ if key.upper().startswith(ENV_PREFIX)]:
        monkeypatch.delenv(name, raising=False)
    for name, value in TEST_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
