"""Environment-driven configuration.

Every credential is read from the environment. There is no default for a
secret anywhere in this package: the compose file supplies obviously-local
placeholder values, and a service that is started without them fails at once
with the name of the variable it wanted.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import quote

#: The services one image can be started as. "traffic" is the load
#: generator: it calls the gateway and needs no database or cache.
SERVICE_NAMES: tuple[str, ...] = (
    "gateway",
    "orders",
    "inventory",
    "payments",
    "traffic",
)

PAYMENTS_STREAM = "demo.payments.requests"
PAYMENTS_GROUP = "payments-workers"

# A sku reaches inventory as a path segment (``/stock/{sku}``). Anything that
# can reshape a URL -- ``#``, ``?``, ``/``, ``%``, a dot segment, whitespace --
# would make the stock that is checked differ from the sku that is persisted,
# so the alphabet is restricted at both edges rather than escaped downstream.
SKU_PATTERN = r"^[A-Za-z0-9_-]+$"
SKU_MAX_LENGTH = 64

# The same bounds on both request models. The gateway must not accept an
# order that orders would refuse, nor refuse one it would take, so the
# numbers live here once rather than twice.
MAX_QUANTITY = 1000
MAX_AMOUNT_CENTS = 10_000_000


class ConfigError(RuntimeError):
    """A required environment variable is missing or unusable."""


def required(name: str, environ: dict[str, str] | None = None) -> str:
    """Read ``name`` from the environment or fail with a pointed message."""
    source = os.environ if environ is None else environ
    value = source.get(name, "").strip()
    if not value:
        raise ConfigError(f"environment variable {name} is required but unset")
    return value


def optional(name: str, default: str, environ: dict[str, str] | None = None) -> str:
    source = os.environ if environ is None else environ
    value = source.get(name, "").strip()
    return value or default


# This package exports OTLP over **HTTP**. An endpoint with no scheme, or the
# gRPC port, silently exports into nothing, so both are refused at load.
OTLP_ENDPOINT_ENV = "OTEL_EXPORTER_OTLP_ENDPOINT"
OTLP_REQUIRED_SCHEMES: tuple[str, ...] = ("http://", "https://")

# The demo uses one logical Redis database and never selects another.
REDIS_DATABASE_INDEX = 0

LOG_LEVEL_ENV = "DEMO_LOG_LEVEL"
DEFAULT_LOG_LEVEL = "INFO"
LOG_LEVEL_NAMES: tuple[str, ...] = (
    "DEBUG",
    "INFO",
    "WARNING",
    "ERROR",
    "CRITICAL",
)


@dataclass(frozen=True, slots=True)
class TelemetrySettings:
    """Where telemetry goes. An unset endpoint disables export entirely."""

    service_name: str
    otlp_endpoint: str | None
    export_interval_millis: int
    log_level: str = DEFAULT_LOG_LEVEL

    @classmethod
    def from_env(
        cls, service_name: str, environ: dict[str, str] | None = None
    ) -> TelemetrySettings:
        endpoint = optional(OTLP_ENDPOINT_ENV, "", environ).rstrip("/")
        if endpoint and not endpoint.startswith(OTLP_REQUIRED_SCHEMES):
            raise ConfigError(
                f"environment variable {OTLP_ENDPOINT_ENV} must start with one of"
                f" {', '.join(OTLP_REQUIRED_SCHEMES)};"
                " this exporter speaks OTLP over HTTP"
            )
        interval = optional("DEMO_OTEL_EXPORT_INTERVAL_MILLIS", "5000", environ)
        level = optional(LOG_LEVEL_ENV, DEFAULT_LOG_LEVEL, environ).upper()
        if level not in LOG_LEVEL_NAMES:
            raise ConfigError(
                f"environment variable {LOG_LEVEL_ENV} must be one of"
                f" {', '.join(LOG_LEVEL_NAMES)}, not {level!r}"
            )
        return cls(
            service_name=service_name,
            otlp_endpoint=endpoint or None,
            # Section 8 fixes the SDK export interval at 5s.
            export_interval_millis=int(interval),
            log_level=level,
        )


@dataclass(frozen=True, slots=True)
class ServiceSettings:
    """Everything one demo service needs to reach its peers."""

    service_name: str
    telemetry: TelemetrySettings
    postgres_dsn: str | None = None
    redis_url: str | None = None
    orders_base_url: str | None = None
    inventory_base_url: str | None = None
    gateway_base_url: str | None = None


def _credential(value: str) -> str:
    """Percent-encode a credential for the userinfo part of a URL.

    A password holding ``@``, ``/``, ``:`` or ``#`` would otherwise move the
    host, the database or the port, so the client would connect somewhere
    other than where the operator meant.
    """
    return quote(value, safe="")


def _postgres_dsn(environ: dict[str, str] | None) -> str:
    """Build the demo-app DSN from the demo-app variables only.

    The variables are namespaced ``DEMO_POSTGRES_*`` precisely so the
    platform's own Postgres settings cannot be picked up by accident.
    """
    user = required("DEMO_POSTGRES_USER", environ)
    password = required("DEMO_POSTGRES_PASSWORD", environ)
    host = required("DEMO_POSTGRES_HOST", environ)
    port = optional("DEMO_POSTGRES_PORT", "5432", environ)
    database = required("DEMO_POSTGRES_DB", environ)
    return (
        f"postgresql://{_credential(user)}:{_credential(password)}"
        f"@{host}:{port}/{database}"
    )


def _redis_url(environ: dict[str, str] | None) -> str:
    """Build the cache URL, authenticating when a password is configured.

    The compose file always sets one: an unauthenticated cache can be emptied,
    or have payment messages injected into it (issue #7). The variable stays
    optional so a bare local Redis still works for development.
    """
    host = required("DEMO_REDIS_HOST", environ)
    port = optional("DEMO_REDIS_PORT", "6379", environ)
    password = optional("DEMO_REDIS_PASSWORD", "", environ)
    userinfo = f":{_credential(password)}@" if password else ""
    return f"redis://{userinfo}{host}:{port}/{REDIS_DATABASE_INDEX}"


def load_settings(
    service_name: str, environ: dict[str, str] | None = None
) -> ServiceSettings:
    """Load the settings the named service needs, and nothing else."""
    if service_name not in SERVICE_NAMES:
        raise ConfigError(
            f"unknown service {service_name!r}; expected one of {SERVICE_NAMES}"
        )
    telemetry = TelemetrySettings.from_env(service_name, environ)
    if service_name == "gateway":
        return ServiceSettings(
            service_name=service_name,
            telemetry=telemetry,
            orders_base_url=required("DEMO_ORDERS_URL", environ),
        )
    if service_name == "orders":
        return ServiceSettings(
            service_name=service_name,
            telemetry=telemetry,
            postgres_dsn=_postgres_dsn(environ),
            redis_url=_redis_url(environ),
            inventory_base_url=required("DEMO_INVENTORY_URL", environ),
        )
    if service_name == "inventory":
        return ServiceSettings(
            service_name=service_name,
            telemetry=telemetry,
            postgres_dsn=_postgres_dsn(environ),
            redis_url=_redis_url(environ),
        )
    if service_name == "traffic":
        # No database and no cache: it drives the gateway and nothing else,
        # so asking it for credentials it cannot use would be one more thing
        # to misconfigure.
        return ServiceSettings(
            service_name=service_name,
            telemetry=telemetry,
            gateway_base_url=required("DEMO_GATEWAY_URL", environ),
        )
    return ServiceSettings(
        service_name=service_name,
        telemetry=telemetry,
        postgres_dsn=_postgres_dsn(environ),
        redis_url=_redis_url(environ),
    )
