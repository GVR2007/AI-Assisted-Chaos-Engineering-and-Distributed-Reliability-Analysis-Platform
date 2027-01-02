"""Typed application settings, validated once at startup.

Every value is read from the process environment under the ``CHAOS_`` prefix,
optionally seeded from an env file. Three properties matter here:

* **Fail fast.** :func:`load_settings` refuses to return a half-configured
  object. When a required variable is absent it raises :class:`SettingsError`
  naming each variable the operator has to set.
* **Secrets stay secret.** Credentials are held in ``pydantic.SecretStr``, so a
  repr, an f-string, a traceback, a JSON dump or a log record shows a mask
  rather than the value. Error messages name variables, never their contents,
  and the pydantic failure that caused them is not chained, because its own
  rendering would quote the rejected input.
* **Settings are immutable.** The model is frozen, so ordinary assignment is
  refused after validation. It is a guard against accident, not against code
  that deliberately reaches past it with ``object.__setattr__``.
"""

from __future__ import annotations

import hmac
import logging
import os
from enum import StrEnum
from typing import Any, Final

from pydantic import (
    AnyHttpUrl,
    AnyUrl,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from .dsn import PLACEHOLDER_MARKER, InvalidDatabaseUrl, validate_database_url

#: The package logger. Configuring this one parent applies the level to
#: every module below it.
PACKAGE_LOGGER_NAME: Final = __name__.split(".", 1)[0]
LOG_FORMAT: Final = "%(asctime)s %(levelname)s %(name)s: %(message)s"

LOGGER: Final = logging.getLogger(__name__)

ENV_PREFIX: Final = "CHAOS_"
#: Bootstrap variable. It cannot live in the env file it selects, so it is not
#: a settings field; it exists so tests and CI can pin the file explicitly.
ENV_FILE_VARIABLE: Final = "CHAOS_ENV_FILE"
DEFAULT_ENV_FILE: Final = ".env"

#: An "@" anywhere in a base URL means a credential, however it parses.
CREDENTIAL_MARKER: Final = "@"

REDACTED: Final = "<redacted>"
UNSET: Final = "<unset>"

#: Pinned per design section 11: the model version is configuration, not a
#: moving target, so the report of a run can name the model that produced it.
DEFAULT_CLAUDE_MODEL_ID: Final = "claude-sonnet-5-6"
FLOATING_MODEL_SUFFIX: Final = "-latest"

#: Section 11: nothing in the critical path waits on the API. The deadline is
#: short enough that a stalled call is abandoned well inside a stage, and
#: there is no retry behind it, so this is the whole cost of a bad call.
DEFAULT_CLAUDE_TIMEOUT_SECONDS: Final = 20.0
#: A deadline longer than this is indistinguishable from none at all.
MAXIMUM_CLAUDE_TIMEOUT_SECONDS: Final = 120.0

MINIMUM_API_TOKEN_LENGTH: Final = 16
MINIMUM_PORT: Final = 1
MAXIMUM_PORT: Final = 65535

#: Defaults live here as named constants rather than inline literals, so
#: the value an operator inherits has one spelling and one place to change.
DEFAULT_API_HOST: Final = "127.0.0.1"
DEFAULT_API_PORT: Final = 8000
DEFAULT_PROMETHEUS_BASE_URL: Final = "http://localhost:9090"
DEFAULT_TEMPO_BASE_URL: Final = "http://localhost:3200"
DEFAULT_LOKI_BASE_URL: Final = "http://localhost:3100"


class Environment(StrEnum):
    """Where this process is running."""

    LOCAL = "local"
    CI = "ci"
    DEMO = "demo"


class LogLevel(StrEnum):
    """Log levels accepted by the standard library logger."""

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class SettingsError(RuntimeError):
    """The environment cannot produce a usable configuration."""


class Settings(BaseSettings):
    """The platform's configuration, typed and validated.

    Required fields have no default on purpose: a default database URL or auth
    token would either be a hardcoded secret or a silent connection to the
    wrong system. Everything else carries a safe, non-secret default.
    """

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        case_sensitive=False,
        extra="ignore",
        frozen=True,
        validate_default=True,
        # Pydantic renders the rejected input in its own error text. For these
        # fields that input is a credential, so a script building Settings()
        # directly - bypassing load_settings - would print it.
        hide_input_in_errors=True,
    )

    # Required: no safe default exists.
    database_url: SecretStr
    #: The operator token. Holding it permits every control action.
    api_auth_token: SecretStr
    #: The viewer token, optional. Unset means no read-only access exists,
    #: which is the safer default: an absent variable must not mint a role.
    api_viewer_token: SecretStr | None = None

    # Control plane. Localhost by default, per design section 9.
    api_host: str = DEFAULT_API_HOST
    api_port: int = Field(
        default=DEFAULT_API_PORT, ge=MINIMUM_PORT, le=MAXIMUM_PORT
    )

    # AI analysis is optional: without a key a run still completes, with its
    # analysis section marked unavailable (design section 11).
    claude_api_key: SecretStr | None = None
    claude_model_id: str = DEFAULT_CLAUDE_MODEL_ID
    #: The per-request deadline. ``gt=0`` rather than ``ge=0``: a zero
    #: deadline would make every call fail before it was sent, which reads as
    #: an outage rather than as the "AI disabled" the operator meant.
    claude_timeout_seconds: float = Field(
        default=DEFAULT_CLAUDE_TIMEOUT_SECONDS,
        gt=0,
        le=MAXIMUM_CLAUDE_TIMEOUT_SECONDS,
    )

    # Observability backends.
    prometheus_base_url: AnyHttpUrl = DEFAULT_PROMETHEUS_BASE_URL  # type: ignore[assignment]
    tempo_base_url: AnyHttpUrl = DEFAULT_TEMPO_BASE_URL  # type: ignore[assignment]
    loki_base_url: AnyHttpUrl = DEFAULT_LOKI_BASE_URL  # type: ignore[assignment]

    environment: Environment = Environment.LOCAL
    log_level: LogLevel = LogLevel.INFO

    @property
    def is_ai_analysis_enabled(self) -> bool:
        """Whether AI-assisted analysis has the credential it needs."""
        return self.claude_api_key is not None

    # Validators reject a value without quoting it, so the reason can be
    # shown to an operator while the value itself stays out of the message.

    @field_validator(
        "database_url",
        "api_auth_token",
        "api_viewer_token",
        "claude_api_key",
        mode="after",
    )
    @classmethod
    def _reject_placeholder(cls, value: SecretStr | None) -> SecretStr | None:
        """Refuse a value copied straight out of .env.example.

        The published placeholders are long enough to satisfy the other checks,
        so without this an unedited copy boots with a credential that anyone
        who has read the repository already knows.
        """
        if value is not None and PLACEHOLDER_MARKER in value.get_secret_value().lower():
            raise ValueError(
                f"still holds the {PLACEHOLDER_MARKER!r} placeholder from "
                ".env.example; generate a real value"
            )
        return value

    @field_validator("database_url", mode="after")
    @classmethod
    def _require_postgres_dsn(cls, value: SecretStr) -> SecretStr:
        """Delegate to the one shared rule, so the migration tooling and the
        API can never disagree about which DSNs are usable."""
        try:
            validate_database_url(value.get_secret_value())
        except InvalidDatabaseUrl as error:
            raise ValueError(str(error)) from None
        return value

    @field_validator("api_auth_token", "api_viewer_token", mode="after")
    @classmethod
    def _require_substantial_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        token = value.get_secret_value()
        if len(token) < MINIMUM_API_TOKEN_LENGTH:
            raise ValueError(f"must be at least {MINIMUM_API_TOKEN_LENGTH} characters")
        # Whitespace padded a token to the minimum length while leaving it
        # trivially guessable, and a blank token is no credential at all.
        if any(character.isspace() for character in token):
            raise ValueError("must not contain whitespace")
        return value

    @model_validator(mode="after")
    def _require_distinct_tokens(self) -> Settings:
        """Refuse a viewer token equal to the operator token.

        Identical tokens would make the viewer role indistinguishable from
        the operator role -- whichever matched first would decide authority,
        so the weaker role would silently grant the stronger one.
        """
        if self.api_viewer_token is None:
            return self
        if hmac.compare_digest(
            self.api_viewer_token.get_secret_value(),
            self.api_auth_token.get_secret_value(),
        ):
            raise ValueError(
                "CHAOS_API_VIEWER_TOKEN must differ from CHAOS_API_AUTH_TOKEN;"
                " an identical token would grant operator authority"
            )
        return self

    @field_validator("claude_api_key", mode="after")
    @classmethod
    def _reject_blank_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().strip():
            raise ValueError(
                "must not be blank; leave the variable unset to disable AI analysis"
            )
        return value

    @field_validator("claude_model_id", mode="after")
    @classmethod
    def _require_pinned_model(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        if value.endswith(FLOATING_MODEL_SUFFIX):
            raise ValueError(
                f"must be a pinned model id, not a {FLOATING_MODEL_SUFFIX} alias"
            )
        return value

    @field_validator(
        "prometheus_base_url", "tempo_base_url", "loki_base_url", mode="after"
    )
    @classmethod
    def _reject_embedded_credentials(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        """Refuse a backend URL that carries userinfo.

        Redaction keys off the field's type, and these fields are URLs rather
        than secrets, so a password inside one would be logged verbatim on
        every boot. Rejecting it keeps the "secrets stay secret" property
        true for the whole model instead of only the SecretStr fields.
        """
        if value.username or value.password:
            raise ValueError(
                "must not embed credentials in the URL, because they would be "
                "logged in clear text"
            )
        # A query string is meaningless on a base URL and is a common place to
        # hide an access token, which would be logged the same way.
        if value.query or value.fragment:
            raise ValueError("must be a base URL, without a query or fragment")
        # The checks above read parsed fields, and a credential can hide from
        # them: "http://admin:12/secret@prom" parses as host 'admin', port 12,
        # path '/secret@prom', so username and password are both empty. Reject
        # the marker itself rather than trusting the parse to surface it.
        if CREDENTIAL_MARKER in str(value):
            raise ValueError(
                f"must not contain {CREDENTIAL_MARKER!r}; a credential in the "
                "URL would be logged in clear text"
            )
        return value

    @field_validator("api_host", mode="after")
    @classmethod
    def _require_host(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


def load_settings() -> Settings:
    """Read, validate and return the settings, or refuse to continue.

    Raises:
        SettingsError: when a required variable is missing or a value is
            invalid. The message names every variable at fault.
    """
    env_file = os.environ.get(ENV_FILE_VARIABLE, DEFAULT_ENV_FILE)
    # An explicitly named file must exist. Falling back to defaults on a typo
    # leaves the operator with a normal-looking startup and the wrong
    # configuration. The implicit default stays optional, because configuring
    # entirely through the environment is legitimate.
    if ENV_FILE_VARIABLE in os.environ and not os.path.isfile(env_file):
        raise SettingsError(
            f"{ENV_FILE_VARIABLE} names {env_file!r}, which is not a readable file"
        )
    try:
        return Settings(_env_file=env_file)  # type: ignore[call-arg]
    except ValidationError as error:
        # The cause is suppressed deliberately. A pydantic ValidationError
        # renders the rejected input, which for these fields is a credential,
        # and a chained exception would print it with the traceback. The
        # message below carries the variable name and the reason instead.
        raise SettingsError(_explain(error)) from None


def describe_settings(settings: Settings) -> dict[str, str]:
    """Render the settings for humans, with every secret replaced by a marker.

    Redaction is driven by the field's runtime type: a ``SecretStr``, and any
    URL carrying userinfo, render as a marker. A credential added later is
    masked only if it is declared as one of those - a plain ``str`` field
    holding a secret would print. Declare secrets as ``SecretStr``.
    """
    fields = type(settings).model_fields
    return {name: _describe_value(getattr(settings, name)) for name in fields}


def unknown_variables() -> list[str]:
    """CHAOS_* variables present in the environment that no setting claims.

    Reported rather than refused. Other components own their own CHAOS_*
    variables - the database tooling defines several - so refusing unknown
    names would stop the platform booting as soon as those land. A misspelled
    optional variable otherwise takes its default in silence.
    """
    known = {f"{ENV_PREFIX}{name.upper()}" for name in Settings.model_fields}
    known.add(ENV_FILE_VARIABLE)
    return sorted(
        name
        for name in os.environ
        if name.upper().startswith(ENV_PREFIX) and name.upper() not in known
    )


def log_unknown_variables(logger: logging.Logger | None = None) -> None:
    """Warn about CHAOS_* variables nothing reads, so a typo is visible."""
    unknown = unknown_variables()
    if unknown:
        (logger or LOGGER).warning(
            "ignoring unrecognised environment variables: %s; "
            "check for a typo if one of these was meant to configure the platform",
            ", ".join(unknown),
        )


def configure_logging(settings: Settings) -> None:
    """Apply the configured level and attach a handler, once.

    Without this nothing configures logging, so the package logger inherits
    WARNING from the root and every INFO record - the startup summary included
    - is discarded. `CHAOS_LOG_LEVEL` would also have no effect.
    """
    logger = logging.getLogger(PACKAGE_LOGGER_NAME)
    logger.setLevel(settings.log_level)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        logger.addHandler(handler)


def log_settings(settings: Settings, logger: logging.Logger | None = None) -> None:
    """Log the active configuration. Secrets are redacted before they are logged."""
    (logger or LOGGER).info("settings loaded: %s", describe_settings(settings))


def _describe_value(value: Any) -> str:
    if isinstance(value, SecretStr):
        return REDACTED
    if value is None:
        return UNSET
    if isinstance(value, AnyUrl) and (value.username or value.password):
        # Defence in depth: validation already refuses these, so reaching here
        # means a URL field was added without that validator.
        return REDACTED
    return str(value)


def _explain(error: ValidationError) -> str:
    """Turn a pydantic failure into a message naming the variables at fault.

    Only the variable name and pydantic's own reason are used. The offending
    input is deliberately left out, because it may be a credential.
    """
    missing = sorted(
        _variable_name(item["loc"]) for item in error.errors() if item["type"] == "missing"
    )
    invalid = sorted(
        f"{_variable_name(item['loc'])} ({item['msg']})"
        for item in error.errors()
        if item["type"] != "missing"
    )

    parts: list[str] = []
    if missing:
        label = _noun("missing required environment variable", missing)
        parts.append(f"{label}: {', '.join(missing)}")
    if invalid:
        label = _noun("invalid environment variable", invalid)
        parts.append(f"{label}: {', '.join(invalid)}")
    return f"Chaos platform settings are unusable: {'; '.join(parts)}"


def _variable_name(location: tuple[int | str, ...]) -> str:
    return f"{ENV_PREFIX}{str(location[0]).upper()}"


def _noun(singular: str, items: list[str]) -> str:
    return singular if len(items) == 1 else f"{singular}s"
