"""Behaviour that must survive the review-remediation fixes.

These tests exist to catch a fix that changes intended behaviour rather than
correcting a defect. They pin the contract as it stood before remediation:
a valid environment loads, the documented defaults hold, the accepted DSN
schemes are accepted, AI stays optional, secrets stay masked, and the
fail-fast message still names the variables at fault.

If one of these changes colour, a fix altered behaviour and must be reworked.
"""

from __future__ import annotations

import pytest

from chaos_platform.settings import (
    DEFAULT_CLAUDE_MODEL_ID,
    Environment,
    LogLevel,
    SettingsError,
    describe_settings,
    load_settings,
)

VALID_DSN = "postgresql://chaos:fake-test-password@localhost:5432/chaos_test"
VALID_TOKEN = "fake-test-api-token-0123456789"


def test_a_valid_environment_still_loads_with_the_documented_defaults() -> None:
    # Act
    settings = load_settings()

    # Assert - the defaults an operator is promised in .env.example and README
    assert settings.api_host == "127.0.0.1"
    assert settings.api_port == 8000
    assert settings.environment is Environment.LOCAL
    assert settings.log_level is LogLevel.INFO
    assert settings.claude_model_id == DEFAULT_CLAUDE_MODEL_ID
    assert str(settings.prometheus_base_url).startswith("http://localhost:9090")
    assert str(settings.tempo_base_url).startswith("http://localhost:3200")
    assert str(settings.loki_base_url).startswith("http://localhost:3100")


def test_required_values_round_trip_unchanged() -> None:
    # Act
    settings = load_settings()

    # Assert - the loader must not rewrite what the operator supplied
    assert settings.database_url.get_secret_value() == VALID_DSN
    assert settings.api_auth_token.get_secret_value() == VALID_TOKEN


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://chaos:pw@localhost:5432/chaos",
        "postgresql+psycopg://chaos:pw@localhost:5432/chaos",
        "postgresql+asyncpg://chaos:pw@localhost:5432/chaos",
    ],
)
def test_every_accepted_dsn_scheme_keeps_loading(
    monkeypatch: pytest.MonkeyPatch, dsn: str
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_DATABASE_URL", dsn)

    # Act / Assert - tightening DSN validation must not reject these
    assert load_settings().database_url.get_secret_value() == dsn


def test_ai_analysis_stays_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange / Act / Assert - absent key disables, present key enables
    monkeypatch.delenv("CHAOS_CLAUDE_API_KEY", raising=False)
    assert load_settings().is_ai_analysis_enabled is False

    monkeypatch.setenv("CHAOS_CLAUDE_API_KEY", "fake-test-claude-key")
    assert load_settings().is_ai_analysis_enabled is True


def test_secrets_are_still_masked_in_the_rendered_settings() -> None:
    # Act
    described = describe_settings(load_settings())

    # Assert
    assert VALID_DSN not in str(described)
    assert VALID_TOKEN not in str(described)


def test_settings_remain_immutable() -> None:
    # Arrange
    settings = load_settings()

    # Act / Assert
    with pytest.raises(Exception, match="frozen"):
        settings.api_port = 1234  # type: ignore[misc]


def test_the_fail_fast_message_still_names_the_missing_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.delenv("CHAOS_DATABASE_URL", raising=False)

    # Act / Assert - this is task 3's acceptance criterion
    with pytest.raises(SettingsError, match="CHAOS_DATABASE_URL"):
        load_settings()
