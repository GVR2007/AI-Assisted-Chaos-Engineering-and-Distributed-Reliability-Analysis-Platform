"""Tests for typed settings: fail-fast loading and secret non-disclosure.

The secret values below are invented for the suite. Each one is a distinctive
string so a test can assert, by substring, that it never reaches a repr, a
string conversion, an error message or a log record.
"""

import logging
import os
import subprocess
import sys
import traceback
from pathlib import Path

import pytest
from pydantic import ValidationError

from chaos_platform.settings import (
    DEFAULT_CLAUDE_MODEL_ID,
    DEFAULT_CLAUDE_TIMEOUT_SECONDS,
    ENV_PREFIX,
    MAXIMUM_CLAUDE_TIMEOUT_SECONDS,
    MAXIMUM_PORT,
    MINIMUM_PORT,
    MINIMUM_API_TOKEN_LENGTH,
    REDACTED,
    UNSET,
    Environment,
    LogLevel,
    Settings,
    SettingsError,
    describe_settings,
    load_settings,
    log_settings,
    log_unknown_variables,
    unknown_variables,
)

DB_PASSWORD = "unmistakable-database-password"
API_TOKEN = "unmistakable-api-auth-token"
CLAUDE_KEY = "unmistakable-claude-api-key"
SECRET_VALUES = (DB_PASSWORD, API_TOKEN, CLAUDE_KEY)

DATABASE_URL = f"postgresql://chaos:{DB_PASSWORD}@localhost:5432/chaos"

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]
ENV_EXAMPLE = BACKEND_ROOT / ".env.example"
_EMPTY_FIXTURE = str(Path(__file__).resolve().parent / "fixtures" / "empty_env_file")


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Settings loaded from an environment carrying every distinctive secret."""
    monkeypatch.setenv("CHAOS_DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("CHAOS_API_AUTH_TOKEN", API_TOKEN)
    monkeypatch.setenv("CHAOS_CLAUDE_API_KEY", CLAUDE_KEY)
    return load_settings()


# --------------------------------------------------------------------------
# Typed values and defaults
# --------------------------------------------------------------------------


def test_api_binds_to_localhost_by_default(settings: Settings) -> None:
    # The design pins a localhost bind so the control plane is not exposed.
    assert settings.api_host == "127.0.0.1"
    assert settings.api_port == 8000


def test_optional_settings_fall_back_to_safe_non_secret_defaults(
    settings: Settings,
) -> None:
    # Assert
    assert settings.environment is Environment.LOCAL
    assert settings.log_level is LogLevel.INFO
    assert settings.claude_model_id == DEFAULT_CLAUDE_MODEL_ID
    assert str(settings.prometheus_base_url).rstrip("/") == "http://localhost:9090"
    assert str(settings.tempo_base_url).rstrip("/") == "http://localhost:3200"
    assert str(settings.loki_base_url).rstrip("/") == "http://localhost:3100"


def test_environment_and_log_level_are_parsed_into_enums(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_ENVIRONMENT", "ci")
    monkeypatch.setenv("CHAOS_LOG_LEVEL", "DEBUG")

    # Act
    loaded = load_settings()

    # Assert
    assert loaded.environment is Environment.CI
    assert loaded.log_level is LogLevel.DEBUG


def test_secret_values_are_readable_only_through_get_secret_value(
    settings: Settings,
) -> None:
    # Assert
    assert settings.database_url.get_secret_value() == DATABASE_URL
    assert settings.api_auth_token.get_secret_value() == API_TOKEN
    assert settings.claude_api_key is not None
    assert settings.claude_api_key.get_secret_value() == CLAUDE_KEY


def test_ai_analysis_is_disabled_when_no_claude_key_is_configured() -> None:
    # The design makes AI analysis optional: a run completes without a key.
    loaded = load_settings()

    assert loaded.claude_api_key is None
    assert loaded.is_ai_analysis_enabled is False


def test_ai_analysis_is_enabled_when_a_claude_key_is_configured(
    settings: Settings,
) -> None:
    assert settings.is_ai_analysis_enabled is True


def test_settings_are_immutable(settings: Settings) -> None:
    # Arrange / Act / Assert
    with pytest.raises(ValidationError, match="frozen"):
        settings.api_port = 9999  # type: ignore[misc]


# --------------------------------------------------------------------------
# Fail fast, naming the variable
# --------------------------------------------------------------------------


def test_loading_names_the_single_missing_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.delenv("CHAOS_DATABASE_URL")

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()

    # Assert
    assert "CHAOS_DATABASE_URL" in str(raised.value)
    assert "CHAOS_API_AUTH_TOKEN" not in str(raised.value)


def test_loading_names_every_missing_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.delenv("CHAOS_DATABASE_URL")
    monkeypatch.delenv("CHAOS_API_AUTH_TOKEN")

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()

    # Assert
    message = str(raised.value)
    assert "CHAOS_DATABASE_URL" in message
    assert "CHAOS_API_AUTH_TOKEN" in message


def test_an_out_of_range_port_is_refused_and_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_API_PORT", "70000")

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()

    # Assert
    assert "CHAOS_API_PORT" in str(raised.value)


def test_a_database_url_that_is_not_postgres_is_refused_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_DATABASE_URL", f"mysql://chaos:{DB_PASSWORD}@localhost/chaos")

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()

    # Assert: the variable is named, the credential inside it is not shown.
    assert "CHAOS_DATABASE_URL" in str(raised.value)
    assert DB_PASSWORD not in str(raised.value)


def test_a_short_api_auth_token_is_refused_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_API_AUTH_TOKEN", "short")

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()

    # Assert
    assert "CHAOS_API_AUTH_TOKEN" in str(raised.value)
    assert "short" not in str(raised.value)


def test_a_floating_model_alias_is_refused_because_the_model_must_be_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange: the design pins the model version, so an alias is not a pin.
    monkeypatch.setenv("CHAOS_CLAUDE_MODEL_ID", "claude-sonnet-latest")

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()

    # Assert
    assert "CHAOS_CLAUDE_MODEL_ID" in str(raised.value)


def test_the_ai_request_deadline_has_a_documented_default() -> None:
    # Assert - design section 11: nothing in the critical path waits on the
    # API, so the deadline is configuration rather than a magic number.
    assert load_settings().claude_timeout_seconds == DEFAULT_CLAUDE_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("0", id="zero"),
        pytest.param("-1", id="negative"),
        pytest.param(str(MAXIMUM_CLAUDE_TIMEOUT_SECONDS + 1), id="above-the-maximum"),
        pytest.param("soon", id="not-a-number"),
    ],
)
def test_an_unusable_ai_request_deadline_is_refused_and_named(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    # Arrange - a zero deadline fails every call before it is sent, and a
    # deadline of an hour is indistinguishable from having none.
    monkeypatch.setenv("CHAOS_CLAUDE_TIMEOUT_SECONDS", value)

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()

    # Assert
    assert "CHAOS_CLAUDE_TIMEOUT_SECONDS" in str(raised.value)


def test_a_blank_claude_key_is_refused_rather_than_read_as_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange: an empty value is a mistake, not a decision to disable AI.
    monkeypatch.setenv("CHAOS_CLAUDE_API_KEY", "   ")

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()

    # Assert
    assert "CHAOS_CLAUDE_API_KEY" in str(raised.value)


def test_a_blank_model_id_is_refused_and_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHAOS_CLAUDE_MODEL_ID", "  ")

    with pytest.raises(SettingsError) as raised:
        load_settings()

    assert "CHAOS_CLAUDE_MODEL_ID" in str(raised.value)


def test_a_blank_api_host_is_refused_and_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHAOS_API_HOST", "")

    with pytest.raises(SettingsError) as raised:
        load_settings()

    assert "CHAOS_API_HOST" in str(raised.value)


def test_an_unknown_log_level_is_refused_and_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHAOS_LOG_LEVEL", "CHATTY")

    with pytest.raises(SettingsError) as raised:
        load_settings()

    assert "CHAOS_LOG_LEVEL" in str(raised.value)


# --------------------------------------------------------------------------
# No secret is printable
# --------------------------------------------------------------------------


@pytest.mark.parametrize("secret", SECRET_VALUES)
def test_repr_and_str_of_the_settings_object_hide_every_secret(
    settings: Settings, secret: str
) -> None:
    assert secret not in repr(settings)
    assert secret not in str(settings)


@pytest.mark.parametrize(
    ("field_name", "secret"),
    [
        ("database_url", DB_PASSWORD),
        ("api_auth_token", API_TOKEN),
        ("claude_api_key", CLAUDE_KEY),
    ],
)
def test_repr_and_str_of_each_secret_field_hide_its_value(
    settings: Settings, field_name: str, secret: str
) -> None:
    # Arrange
    value = getattr(settings, field_name)

    # Assert
    assert secret not in repr(value)
    assert secret not in str(value)
    assert secret not in f"{value}"


@pytest.mark.parametrize("secret", SECRET_VALUES)
def test_serialising_the_settings_never_emits_a_secret(
    settings: Settings, secret: str
) -> None:
    assert secret not in str(settings.model_dump())
    assert secret not in settings.model_dump_json()


def test_describe_settings_redacts_every_secret_field(settings: Settings) -> None:
    # Act
    described = describe_settings(settings)

    # Assert
    assert described["database_url"] == REDACTED
    assert described["api_auth_token"] == REDACTED
    assert described["claude_api_key"] == REDACTED
    assert described["api_host"] == "127.0.0.1"
    assert described["claude_model_id"] == DEFAULT_CLAUDE_MODEL_ID
    assert set(described) == set(Settings.model_fields)


def test_describe_settings_marks_an_unconfigured_secret_as_unset() -> None:
    # Arrange: no Claude key in the baseline environment.
    loaded = load_settings()

    # Assert
    assert describe_settings(loaded)["claude_api_key"] == UNSET


@pytest.mark.parametrize("secret", SECRET_VALUES)
def test_logging_the_settings_never_writes_a_secret(
    settings: Settings, secret: str, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange
    caplog.set_level(logging.DEBUG)

    # Act
    log_settings(settings)

    # Assert
    assert caplog.records, "log_settings wrote no record"
    assert secret not in caplog.text
    for record in caplog.records:
        assert secret not in record.getMessage()


def test_logging_the_settings_still_reports_the_useful_fields(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    log_settings(settings)

    assert "local" in caplog.text
    assert DEFAULT_CLAUDE_MODEL_ID in caplog.text


# --------------------------------------------------------------------------
# The example file and the ignore rule
# --------------------------------------------------------------------------


def _documented_variables() -> set[str]:
    """Variables the example documents, whether active or commented out.

    An optional secret is shipped commented out so that copying the file does
    not configure it, but it is still documented and must still be listed.
    """
    return {
        line.lstrip().lstrip("#").split("=", 1)[0].strip()
        for line in ENV_EXAMPLE.read_text().splitlines()
        if "=" in line
    }


def test_env_example_documents_every_setting() -> None:
    # Arrange
    expected = {f"{ENV_PREFIX}{name.upper()}" for name in Settings.model_fields}

    # Assert
    assert _documented_variables() == expected


def test_env_example_carries_placeholders_rather_than_credentials() -> None:
    # Arrange
    lines = [
        line.lstrip().lstrip("#")
        for line in ENV_EXAMPLE.read_text().splitlines()
        if "=" in line
    ]
    secret_lines = [
        line
        for line in lines
        if "DATABASE_URL" in line or "TOKEN" in line or "API_KEY" in line
    ]

    # Assert
    assert secret_lines
    assert all("replace-me" in line for line in secret_lines)


@pytest.mark.parametrize(
    "candidate",
    [
        "backend/.env",
        "backend/.env.local",
        "backend/.env.production",
        "backend/.env.demo",
        "backend/.env.bak",
        "backend/prod.env",
        ".envrc",
        "backend/.env~",
        "backend/env.local",
    ],
)
def test_every_env_file_variant_is_git_ignored(candidate: str) -> None:
    # Act: ask git itself, rather than string-matching the .gitignore text.
    result = subprocess.run(
        ["git", "check-ignore", "-q", candidate],
        cwd=str(REPO_ROOT),
        capture_output=True,
    )

    # Assert
    assert result.returncode == 0, f"{candidate} is committable"


def test_the_example_env_file_stays_tracked() -> None:
    # Act
    result = subprocess.run(
        ["git", "check-ignore", "-q", "backend/.env.example"],
        cwd=str(REPO_ROOT),
        capture_output=True,
    )

    # Assert: ignoring the example would hide the only documentation of the
    # variables from anyone cloning the repo.
    assert result.returncode != 0


@pytest.mark.parametrize(
    ("variable", "value", "secret"),
    [
        ("CHAOS_DATABASE_URL", f"mysql://chaos:{DB_PASSWORD}@localhost/chaos", DB_PASSWORD),
        ("CHAOS_API_AUTH_TOKEN", "rejected-token", "rejected-token"),
    ],
)
def test_the_whole_traceback_of_a_rejected_secret_is_free_of_its_value(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str, secret: str
) -> None:
    # Arrange: pydantic's own ValidationError quotes the rejected input, so
    # the loader must not chain it. This checks the rendered traceback, not
    # only the message.
    monkeypatch.setenv(variable, value)

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()
    rendered = "".join(
        traceback.format_exception(
            type(raised.value), raised.value, raised.value.__traceback__
        )
    )

    # Assert
    assert variable in rendered
    assert secret not in rendered
    assert "ValidationError" not in rendered


# --- F1: the published example must not be usable as real configuration ---


def test_copying_env_example_unedited_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Arrange: exactly what `cp .env.example .env` produces, nothing edited.
    env_file = tmp_path / ".env"
    env_file.write_text(ENV_EXAMPLE.read_text())
    for name in ("CHAOS_DATABASE_URL", "CHAOS_API_AUTH_TOKEN", "CHAOS_CLAUDE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CHAOS_ENV_FILE", str(env_file))

    # Act / Assert: the placeholders must not pass for real credentials.
    with pytest.raises(SettingsError) as raised:
        load_settings()
    assert "CHAOS_DATABASE_URL" in str(raised.value)
    assert "CHAOS_API_AUTH_TOKEN" in str(raised.value)


def test_the_example_does_not_enable_ai_analysis(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Arrange: the example, with only the two required values replaced.
    env_file = tmp_path / ".env"
    env_file.write_text(ENV_EXAMPLE.read_text())
    monkeypatch.delenv("CHAOS_CLAUDE_API_KEY", raising=False)
    monkeypatch.setenv("CHAOS_ENV_FILE", str(env_file))
    monkeypatch.setenv("CHAOS_DATABASE_URL", "postgresql://u:p@localhost:5432/db")
    monkeypatch.setenv("CHAOS_API_AUTH_TOKEN", "a-real-generated-token-0123")

    # Act / Assert: AI stays off until a key is deliberately configured.
    assert load_settings().is_ai_analysis_enabled is False


# --- F2: observability URLs must not smuggle credentials past redaction ---


@pytest.mark.parametrize(
    "variable",
    ["CHAOS_PROMETHEUS_BASE_URL", "CHAOS_TEMPO_BASE_URL", "CHAOS_LOKI_BASE_URL"],
)
def test_a_backend_url_carrying_credentials_is_refused(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    # Arrange: userinfo in the URL is the one secret redaction cannot mask,
    # because the field is a URL rather than a SecretStr.
    monkeypatch.setenv(variable, "http://admin:url-embedded-password@backend:9090")

    # Act / Assert
    with pytest.raises(SettingsError) as raised:
        load_settings()
    message = str(raised.value)
    assert variable in message
    assert "url-embedded-password" not in message


@pytest.mark.parametrize(
    "variable",
    ["CHAOS_PROMETHEUS_BASE_URL", "CHAOS_TEMPO_BASE_URL", "CHAOS_LOKI_BASE_URL"],
)
def test_a_credential_free_backend_url_is_accepted(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    # Arrange / Act / Assert: the fix must not reject ordinary URLs.
    monkeypatch.setenv(variable, "http://observability.internal:9090/base")
    assert load_settings() is not None


def test_describe_masks_a_credentialed_url_even_if_validation_is_bypassed() -> None:
    # Arrange: a URL field added later without the rejecting validator. This
    # cannot arise through load_settings, which is why it is exercised here.
    from pydantic import AnyHttpUrl

    from chaos_platform.settings import _describe_value

    # Act
    rendered = _describe_value(AnyHttpUrl("http://admin:bypassed-password@host:9090"))

    # Assert
    assert rendered == REDACTED
    assert "bypassed-password" not in rendered


def _empty_env_file(directory: Path) -> Path:
    """An existing but empty env file, which the loader accepts."""
    path = directory / "empty_env_file"
    path.write_text("")
    return path


# --- F4: the startup record must actually reach a handler ---


def test_the_settings_record_is_emitted_by_a_real_process(
    tmp_path: Path,
) -> None:
    # Arrange: a real interpreter, so no caplog handler can fake the result.
    script = "import chaos_platform.app  # noqa: F401"
    backend_root = Path(__file__).resolve().parents[1]
    environment = {
        **os.environ,
        # Pin the import path to this tree. Without it the editable install
        # decides which chaos_platform is imported, so the test could pass
        # against source other than the one under test.
        "PYTHONPATH": str(backend_root / "src"),
        "CHAOS_ENV_FILE": str(_empty_env_file(tmp_path)),
        "CHAOS_DATABASE_URL": "postgresql://u:p@localhost:5432/db",
        "CHAOS_API_AUTH_TOKEN": "a-real-generated-token-0123",
        "CHAOS_LOG_LEVEL": "INFO",
    }
    environment.pop("CHAOS_CLAUDE_API_KEY", None)

    # Act
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=environment,
        cwd=str(Path(__file__).resolve().parents[1]),
    )

    # Assert
    assert result.returncode == 0, result.stderr
    combined = result.stdout + result.stderr
    assert "settings loaded" in combined
    assert "u:p@localhost" not in combined


# --- F5: required values that are present but unusable ---


@pytest.mark.parametrize(
    "token",
    ["                ", "\t\t\t\t\t\t\t\t\t\t\t\t\t\t\t\t", "token with spaces 0123"],
)
def test_a_token_made_of_whitespace_is_refused(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    # Arrange: long enough to pass the length check, useless as a credential.
    monkeypatch.setenv("CHAOS_API_AUTH_TOKEN", token)

    # Act / Assert
    with pytest.raises(SettingsError, match="CHAOS_API_AUTH_TOKEN"):
        load_settings()


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://",
        "postgresql://localhost:5432",
        "postgresql://localhost:5432/",
        "postgresql:///chaos",
    ],
)
def test_a_dsn_without_a_host_and_database_is_refused(
    monkeypatch: pytest.MonkeyPatch, dsn: str
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_DATABASE_URL", dsn)

    # Act / Assert: failing here beats failing at the first query.
    with pytest.raises(SettingsError) as raised:
        load_settings()
    assert "CHAOS_DATABASE_URL" in str(raised.value)


# --- F8: pydantic's own error rendering must not quote the input ---


def test_constructing_settings_directly_does_not_render_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange: load_settings suppresses the chained error, but a script or a
    # later test that builds Settings() itself bypasses that protection.
    monkeypatch.delenv("CHAOS_DATABASE_URL", raising=False)

    # Act
    with pytest.raises(ValidationError) as raised:
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            api_auth_token="fake-token-0123456789",
            claude_api_key="sk-must-not-be-rendered",
        )

    # Assert
    assert "sk-must-not-be-rendered" not in str(raised.value)


def test_the_suppressed_cause_does_not_expose_the_rejected_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_DATABASE_URL", "mysql://u:context-leaked-pw@h/db")

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()

    # Assert: `from None` hides the cause from the traceback, but it stays
    # reachable on __context__, so the rendering itself must be clean.
    assert "context-leaked-pw" not in str(raised.value)
    assert "context-leaked-pw" not in str(raised.value.__context__)


# --- F7: an env file the operator asked for must exist ---


def test_an_explicitly_named_env_file_that_is_missing_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Arrange: a mistyped path, with the required variables already exported
    # so nothing else would fail.
    missing = tmp_path / "typo.env"
    monkeypatch.setenv("CHAOS_ENV_FILE", str(missing))

    # Act / Assert: silently falling back to defaults hides the typo.
    with pytest.raises(SettingsError) as raised:
        load_settings()
    assert str(missing) in str(raised.value)


def test_an_env_file_that_is_a_directory_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_ENV_FILE", str(tmp_path))

    # Act / Assert
    with pytest.raises(SettingsError):
        load_settings()


def test_an_absent_default_env_file_is_still_tolerated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Arrange: no CHAOS_ENV_FILE at all, and no .env on disk.
    monkeypatch.delenv("CHAOS_ENV_FILE", raising=False)
    monkeypatch.chdir(tmp_path)

    # Act / Assert: the implicit default stays optional, since the environment
    # alone is a legitimate way to configure the platform.
    assert load_settings() is not None


# --- F10: the env file must actually be read ---


def test_values_are_read_from_the_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Arrange: only the file supplies these, so reading it is the only way.
    env_file = tmp_path / "from_file_env"
    env_file.write_text(
        "CHAOS_DATABASE_URL=postgresql://filed:pw@file-host:5432/file_db\n"
        "CHAOS_API_AUTH_TOKEN=token-from-the-env-file-01\n"
        "CHAOS_ENVIRONMENT=ci\n"
    )
    for name in ("CHAOS_DATABASE_URL", "CHAOS_API_AUTH_TOKEN", "CHAOS_ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CHAOS_ENV_FILE", str(env_file))

    # Act
    settings = load_settings()

    # Assert
    assert settings.environment is Environment.CI
    assert "file-host" in settings.database_url.get_secret_value()


def test_a_process_variable_overrides_the_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Arrange
    env_file = tmp_path / "overridden_env"
    env_file.write_text("CHAOS_ENVIRONMENT=ci\n")
    monkeypatch.setenv("CHAOS_ENV_FILE", str(env_file))
    monkeypatch.setenv("CHAOS_ENVIRONMENT", "demo")

    # Act / Assert: the process environment is the more specific source.
    assert load_settings().environment is Environment.DEMO


def test_a_secret_rejected_from_the_env_file_is_not_echoed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Arrange
    env_file = tmp_path / "bad_secret_env"
    env_file.write_text("CHAOS_DATABASE_URL=mysql://u:file-secret-pw@h/db\n")
    monkeypatch.delenv("CHAOS_DATABASE_URL", raising=False)
    monkeypatch.setenv("CHAOS_ENV_FILE", str(env_file))

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()

    # Assert
    assert "CHAOS_DATABASE_URL" in str(raised.value)
    assert "file-secret-pw" not in str(raised.value)


# --- F12: a misspelled variable must not pass unnoticed ---


def test_unknown_chaos_variables_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange: a plausible typo of an optional variable.
    monkeypatch.setenv("CHAOS_API_PRT", "9000")

    # Act
    unknown = unknown_variables()

    # Assert
    assert "CHAOS_API_PRT" in unknown


def test_known_variables_are_not_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_API_PORT", "9000")
    monkeypatch.setenv("CHAOS_ENV_FILE", _EMPTY_FIXTURE)

    # Act
    unknown = unknown_variables()

    # Assert: the bootstrap variable is legitimate despite not being a field.
    assert "CHAOS_API_PORT" not in unknown
    assert "CHAOS_ENV_FILE" not in unknown


@pytest.mark.parametrize(
    "owned_elsewhere",
    ["CHAOS_PLATFORM_DATABASE_URL", "CHAOS_TEST_DATABASE_URL", "CHAOS_TEST_POSTGRES_PORT"],
)
def test_variables_owned_by_other_components_are_reported_not_rejected(
    monkeypatch: pytest.MonkeyPatch, owned_elsewhere: str
) -> None:
    # Arrange: other tasks introduce their own CHAOS_* variables. Refusing
    # them would stop the platform booting once those land, so the loader
    # reports and continues.
    monkeypatch.setenv(owned_elsewhere, "x")

    # Act / Assert
    assert owned_elsewhere in unknown_variables()
    assert load_settings() is not None


def test_a_typo_is_warned_about_rather_than_ignored(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_API_PRT", "9000")

    # Act
    with caplog.at_level(logging.WARNING):
        log_unknown_variables()

    # Assert
    assert "CHAOS_API_PRT" in caplog.text


def test_nothing_is_warned_about_when_every_variable_is_recognised(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange: assert about APPLICATION variables only. The test harness owns
    # CHAOS_TEST_* and CI exports them for its Postgres service, so they are
    # genuinely unrecognised by the settings model and would be reported.
    monkeypatch.delenv("CHAOS_API_PRT", raising=False)
    for name in [key for key in os.environ if key.upper().startswith("CHAOS_TEST_")]:
        monkeypatch.delenv(name, raising=False)

    # Act
    with caplog.at_level(logging.WARNING):
        log_unknown_variables()

    # Assert
    assert caplog.text == ""


def test_a_variable_owned_by_the_test_harness_is_reported_not_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange: the accepted cost of reporting rather than refusing. The
    # settings model does not know other components' variables, so it names
    # them - but it must never refuse to boot because of one.
    monkeypatch.setenv("CHAOS_TEST_DATABASE_URL", "postgresql://x@localhost/y")

    # Act / Assert
    assert "CHAOS_TEST_DATABASE_URL" in unknown_variables()
    assert load_settings() is not None


# --- F16: boundaries, which mutating the comparisons did not disturb ---


@pytest.mark.parametrize(
    ("length", "accepted"),
    [(MINIMUM_API_TOKEN_LENGTH - 1, False), (MINIMUM_API_TOKEN_LENGTH, True)],
)
def test_the_token_length_boundary_is_exact(
    monkeypatch: pytest.MonkeyPatch, length: int, accepted: bool
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_API_AUTH_TOKEN", "t" * length)

    # Act / Assert
    if accepted:
        assert load_settings() is not None
    else:
        with pytest.raises(SettingsError, match="CHAOS_API_AUTH_TOKEN"):
            load_settings()


@pytest.mark.parametrize(
    ("port", "accepted"),
    [
        (MINIMUM_PORT - 1, False),
        (MINIMUM_PORT, True),
        (MAXIMUM_PORT, True),
        (MAXIMUM_PORT + 1, False),
    ],
)
def test_the_port_range_boundaries_are_exact(
    monkeypatch: pytest.MonkeyPatch, port: int, accepted: bool
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_API_PORT", str(port))

    # Act / Assert
    if accepted:
        assert load_settings().api_port == port
    else:
        with pytest.raises(SettingsError, match="CHAOS_API_PORT"):
            load_settings()


@pytest.mark.parametrize(
    "dsn",
    [
        "postgres://chaos:pw@localhost:5432/chaos",
        "mysql://chaos:pw@localhost:3306/chaos",
        "sqlite:///chaos.db",
    ],
)
def test_a_non_postgres_dsn_is_refused(
    monkeypatch: pytest.MonkeyPatch, dsn: str
) -> None:
    # Arrange: `postgres://` in particular is a near-miss of an accepted scheme.
    monkeypatch.setenv("CHAOS_DATABASE_URL", dsn)

    # Act / Assert
    with pytest.raises(SettingsError, match="CHAOS_DATABASE_URL"):
        load_settings()


def test_the_suite_passes_even_when_chaos_variables_are_exported(
    tmp_path: Path,
) -> None:
    # Arrange: reproduce the original defect - a developer with CHAOS_* in
    # their shell saw failures. Asserting the baseline fixture alone cannot
    # prove this, because the condition only exists outside the suite.
    environment = {
        **os.environ,
        "CHAOS_CLAUDE_API_KEY": "sk-ambient-from-the-developers-shell",
        "CHAOS_API_PORT": "9999",
        "CHAOS_LOG_LEVEL": "DEBUG",
    }
    backend_root = Path(__file__).resolve().parents[1]

    # Act: a nested session over the tests the ambient values would disturb.
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-q", "--no-cov", "-p", "no:cacheprovider",
            "tests/test_settings.py", "-k", "ai_analysis or unconfigured_secret or documented_defaults",
        ],
        capture_output=True,
        text=True,
        env=environment,
        cwd=str(backend_root),
    )

    # Assert
    assert result.returncode == 0, result.stdout + result.stderr


# --- F18: the DSN parser itself must not quote the credential ---


@pytest.mark.parametrize(
    "dsn",
    [
        # Characters that NFKC-normalise to a URL delimiter make urlsplit
        # raise, and its message quotes the whole netloc.
        "postgresql://user:nfkc-leak-password\uff20x@localhost:5432/db",
        "postgresql://user:nfkc-leak-password@local\u2100host:5432/db",
    ],
)
def test_a_dsn_that_cannot_be_parsed_does_not_quote_the_password(
    monkeypatch: pytest.MonkeyPatch, dsn: str
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_DATABASE_URL", dsn)

    # Act
    with pytest.raises(SettingsError) as raised:
        load_settings()

    # Assert: the variable is named, the credential is not, anywhere.
    rendered = "".join(
        traceback.format_exception(
            type(raised.value), raised.value, raised.value.__traceback__
        )
    )
    assert "CHAOS_DATABASE_URL" in str(raised.value)
    assert "nfkc-leak-password" not in str(raised.value)
    assert "nfkc-leak-password" not in rendered


@pytest.mark.parametrize(
    "url",
    ["http://backend:9090/?token=query-string-token", "http://backend:9090/#frag"],
)
def test_a_backend_url_with_a_query_or_fragment_is_refused(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    # Arrange: a query string is a common hiding place for an access token,
    # and it would be logged exactly like embedded userinfo.
    monkeypatch.setenv("CHAOS_PROMETHEUS_BASE_URL", url)

    # Act / Assert
    with pytest.raises(SettingsError) as raised:
        load_settings()
    assert "CHAOS_PROMETHEUS_BASE_URL" in str(raised.value)
    assert "query-string-token" not in str(raised.value)


# --- C2: a URL shape that slips past the userinfo check ---


@pytest.mark.parametrize(
    "url",
    [
        # Parses as host 'admin', port 12, path '/SEKRET@prom', so .username
        # and .password are both empty and the userinfo guard never fires.
        "http://admin:12/url-shape-secret@prom",
        "http://user@host:9090/tail@more",
    ],
)
def test_a_backend_url_with_an_at_sign_past_the_host_is_refused(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    # Arrange
    monkeypatch.setenv("CHAOS_PROMETHEUS_BASE_URL", url)

    # Act / Assert
    with pytest.raises(SettingsError) as raised:
        load_settings()
    assert "CHAOS_PROMETHEUS_BASE_URL" in str(raised.value)
    assert "url-shape-secret" not in str(raised.value)
