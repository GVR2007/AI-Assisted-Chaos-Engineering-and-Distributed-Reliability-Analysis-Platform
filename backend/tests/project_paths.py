"""Filesystem locations the test suite needs, resolved from this file."""

from __future__ import annotations

from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_ROOT / "alembic.ini"
MIGRATIONS_DIR = BACKEND_ROOT / "src" / "chaos_platform" / "migrations"

REPOSITORY_ROOT = BACKEND_ROOT.parent
#: The demo's compose file. The target allowlists are a copy of the service
#: names in it, so a test reads it rather than trusting the copy.
DEMO_COMPOSE_FILE = REPOSITORY_ROOT / "demo" / "docker-compose.yml"
