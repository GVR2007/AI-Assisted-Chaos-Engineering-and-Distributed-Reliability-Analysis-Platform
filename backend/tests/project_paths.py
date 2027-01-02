"""Filesystem locations the test suite needs, resolved from this file."""

from __future__ import annotations

from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_ROOT / "alembic.ini"
MIGRATIONS_DIR = BACKEND_ROOT / "src" / "chaos_platform" / "migrations"

REPOSITORY_ROOT = BACKEND_ROOT.parent
#: The demo application's own manifest. The topology acceptance test reads the
#: real file rather than a copy, so renaming a demo service fails the test
#: instead of leaving a stale fixture agreeing with itself.
DEMO_COMPOSE_FILE = REPOSITORY_ROOT / "demo" / "docker-compose.yml"
