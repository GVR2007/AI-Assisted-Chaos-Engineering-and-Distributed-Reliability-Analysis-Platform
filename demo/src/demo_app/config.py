"""Environment-driven configuration.

Every credential is read from the environment. There is no default for a
secret anywhere in this package: the compose file supplies obviously-local
placeholder values, and a service that is started without them fails at once
with the name of the variable it wanted.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

SERVICE_NAMES: tuple[str, ...] = ("gateway", "orders", "inventory", "payments")

PAYMENTS_STREAM = "demo.payments.requests"
PAYMENTS_GROUP = "payments-workers"

# A sku reaches inventory as a path segment (``/stock/{sku}``). Anything that
# can reshape a URL -- ``#``, ``?``, ``/``, ``%``, a dot segment, whitespace --
# would make the stock that is checked differ from the sku that is persisted,
# so the alphabet is restricted at both edges rather than escaped downstream.
SKU_PATTERN = r"^[A-Za-z0-9_-]+$"
SKU_MAX_LENGTH = 64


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


@dataclass(frozen=True, slots=True)
class TelemetrySettings:
    """Where telemetry goes. An unset endpoint disables export entirely."""

    service_name: str
    otlp_endpoint: str | None
    export_interval_millis: int

    @classmethod
    def from_env(
        cls, service_name: str, environ: dict[str, str] | None = None
    ) -> TelemetrySettings:
        endpoint = optional("OTEL_EXPORTER_OTLP_ENDPOINT", "", environ).rstrip("/")
        interval = optional("DEMO_OTEL_EXPORT_INTERVAL_MILLIS", "5000", environ)
        return cls(
            service_name=service_name,
            otlp_endpoint=endpoint or None,
            # Section 8 fixes the SDK export interval at 5s.
            export_interval_millis=int(interval),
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
    return f"postgresql://{user}:{password}@{host}:{port}/{database}"


def _redis_url(environ: dict[str, str] | None) -> str:
    host = required("DEMO_REDIS_HOST", environ)
    port = optional("DEMO_REDIS_PORT", "6379", environ)
    return f"redis://{host}:{port}/0"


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
    return ServiceSettings(
        service_name=service_name,
        telemetry=telemetry,
        postgres_dsn=_postgres_dsn(environ),
        redis_url=_redis_url(environ),
    )
