"""Task 5 acceptance: the 5s intervals and the 30 day retention.

Design section 8 fixes four numbers for this pipeline, and they are
deliberately equal so the worst case from a measurement being taken to it
being queryable is bounded and known -- a stage's 30s settle delay is chosen
against that bound, not against a guess.

  "Telemetry timing (F10). Prometheus scrape interval 5s; OTel SDK export
   interval 5s; Collector batch timeout 5s."

Retention is 30 days, per the task. It is a Prometheus *flag*, not a
configuration key, so it is read from the compose command line.

The expected values below are transcribed from the design, not read from the
files they check: a test that read the config would assert only that it
equals itself.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from compose_support import default_of as _default_of

DEMO_DIR = Path(__file__).resolve().parents[1]
COMPOSE_FILE = DEMO_DIR / "docker-compose.yml"
COLLECTOR_CONFIG = DEMO_DIR / "observability" / "collector.yaml"
PROMETHEUS_CONFIG = DEMO_DIR / "observability" / "prometheus.yml"

# Transcribed from design section 8 (F10) and the task.
SCRAPE_INTERVAL = "5s"
BATCH_TIMEOUT = "5s"
SDK_EXPORT_INTERVAL_MILLIS = "5000"
RETENTION = "30d"

COLLECTOR_SERVICE = "otel-collector"
PROMETHEUS_SERVICE = "prometheus"


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE_FILE.read_text())


@pytest.fixture(scope="module")
def collector() -> dict[str, Any]:
    return yaml.safe_load(COLLECTOR_CONFIG.read_text())


@pytest.fixture(scope="module")
def prometheus() -> dict[str, Any]:
    return yaml.safe_load(PROMETHEUS_CONFIG.read_text())


def _flags(service: dict[str, Any]) -> dict[str, str]:
    """The command-line flags of a compose service.

    Prometheus takes booleans in the ``--no-key`` form and rejects
    ``--key=false`` at startup, so both spellings are parsed here and a
    ``--no-key`` flag is recorded as ``key == "false"``.
    """
    parsed: dict[str, str] = {}
    for entry in service.get("command", []) or []:
        text = str(entry)
        if not text.startswith("--"):
            continue
        body = text.removeprefix("--")
        if body.startswith("no-"):
            parsed[body.removeprefix("no-")] = "false"
            continue
        key, _, value = body.partition("=")
        parsed[key] = value or "true"
    return parsed


# --------------------------------------------------------------------------
# The four fixed numbers.
# --------------------------------------------------------------------------


def test_the_prometheus_scrape_interval_is_five_seconds(
    prometheus: dict[str, Any],
) -> None:
    assert prometheus["global"]["scrape_interval"] == SCRAPE_INTERVAL


def test_the_collector_batch_timeout_is_five_seconds(
    collector: dict[str, Any],
) -> None:
    assert collector["processors"]["batch"]["timeout"] == BATCH_TIMEOUT


def test_the_sdk_export_interval_is_five_seconds(compose: dict[str, Any]) -> None:
    """Read from the variable the services are actually given.

    The default is compared, not searched for. ``"5000" in "${VAR:-15000}"``
    is true, so a substring check here passed for 15000, 50000 and 5000000
    and only ever caught 10000 -- an acceptance criterion that held for one
    wrong value out of every other.
    """
    for name in ("gateway", "orders", "inventory", "payments"):
        value = str(
            compose["services"][name]["environment"][
                "DEMO_OTEL_EXPORT_INTERVAL_MILLIS"
            ]
        )
        assert _default_of(value) == SDK_EXPORT_INTERVAL_MILLIS, name


def test_the_env_example_agrees_with_the_compose_default(compose: dict[str, Any]) -> None:
    """Otherwise a copied .env silently exports on a different interval."""
    # Arrange
    example = (Path(__file__).resolve().parents[1] / ".env.example").read_text()

    # Act
    declared = [
        line.split("=", 1)[1].strip()
        for line in example.splitlines()
        if line.startswith("DEMO_OTEL_EXPORT_INTERVAL_MILLIS=")
    ]

    # Assert
    assert declared == [SDK_EXPORT_INTERVAL_MILLIS], declared


def test_prometheus_retains_thirty_days(compose: dict[str, Any]) -> None:
    flags = _flags(compose["services"][PROMETHEUS_SERVICE])

    assert flags["storage.tsdb.retention.time"] == RETENTION


def test_the_three_intervals_are_equal(
    collector: dict[str, Any], prometheus: dict[str, Any]
) -> None:
    """The property the numbers exist for, not just their values.

    Equal intervals bound the worst case from emission to queryability. One
    of them drifting would change that bound silently.
    """
    assert (
        prometheus["global"]["scrape_interval"]
        == collector["processors"]["batch"]["timeout"]
        == SCRAPE_INTERVAL
    )


def test_the_scrape_timeout_does_not_exceed_the_interval(
    prometheus: dict[str, Any],
) -> None:
    """A timeout longer than the interval lets one slow scrape overlap the
    next and report gaps that are not real."""
    assert prometheus["global"]["scrape_timeout"] == SCRAPE_INTERVAL


# --------------------------------------------------------------------------
# The pipeline is actually wired, not merely present.
# --------------------------------------------------------------------------


def test_the_services_export_to_the_collector(compose: dict[str, Any]) -> None:
    for name in ("gateway", "orders", "inventory", "payments"):
        endpoint = str(
            compose["services"][name]["environment"]["OTEL_EXPORTER_OTLP_ENDPOINT"]
        )
        assert COLLECTOR_SERVICE in endpoint, name
        assert endpoint.startswith("${") or endpoint.startswith("http")


def test_the_default_endpoint_carries_an_http_scheme(
    compose: dict[str, Any],
) -> None:
    """An endpoint without a scheme is refused at startup (issue #8), so a
    default missing one would make every service fail to boot."""
    endpoint = str(
        compose["services"]["gateway"]["environment"]["OTEL_EXPORTER_OTLP_ENDPOINT"]
    )

    assert "http://" in endpoint


def test_prometheus_scrapes_the_collector(prometheus: dict[str, Any]) -> None:
    targets = {
        target
        for job in prometheus["scrape_configs"]
        for config in job["static_configs"]
        for target in config["targets"]
    }

    assert any(COLLECTOR_SERVICE in target for target in targets), targets


def test_the_collector_exports_metrics_to_prometheus(
    collector: dict[str, Any],
) -> None:
    metrics = collector["service"]["pipelines"]["metrics"]

    assert "prometheus" in metrics["exporters"]
    assert "otlp" in metrics["receivers"]
    assert "batch" in metrics["processors"]


def test_the_collector_receives_traces_and_logs_too(
    collector: dict[str, Any],
) -> None:
    """Task 47 adds Tempo and Loki. Until then they are received and dropped
    here rather than sent nowhere by the services: a service with no endpoint
    cannot be told apart from a Collector that is down (issue #8)."""
    pipelines = collector["service"]["pipelines"]

    assert "otlp" in pipelines["traces"]["receivers"]
    assert "otlp" in pipelines["logs"]["receivers"]


def test_the_collector_listens_for_otlp_over_http(
    collector: dict[str, Any],
) -> None:
    """The SDK in this repo speaks OTLP/HTTP; a gRPC-only receiver would
    accept nothing the demo sends."""
    protocols = collector["receivers"]["otlp"]["protocols"]

    assert "http" in protocols
    assert protocols["http"]["endpoint"].endswith(":4318")


# --------------------------------------------------------------------------
# The same safety properties as the rest of the demo stack.
# --------------------------------------------------------------------------


def test_both_new_services_publish_only_on_loopback(
    compose: dict[str, Any],
) -> None:
    """Docker publishes below ufw, so an unqualified port reaches the LAN."""
    from compose_support import published_ports

    for name in (COLLECTOR_SERVICE, PROMETHEUS_SERVICE):
        for host_ip, _port in published_ports(compose["services"][name]):
            assert "127.0.0.1" in host_ip, f"{name} publishes beyond loopback"


def test_both_new_services_are_only_on_the_demo_network(
    compose: dict[str, Any],
) -> None:
    for name in (COLLECTOR_SERVICE, PROMETHEUS_SERVICE):
        assert compose["services"][name]["networks"] == ["demo"], name


def test_both_images_are_pinned_rather_than_latest(
    compose: dict[str, Any],
) -> None:
    """A demo has to be reproducible; `latest` makes it a moving target."""
    for name in (COLLECTOR_SERVICE, PROMETHEUS_SERVICE):
        image = compose["services"][name]["image"]
        assert ":" in image and not image.endswith(":latest"), image


def test_prometheus_exposes_no_admin_api(compose: dict[str, Any]) -> None:
    """A reachable Prometheus must not be usable to delete series."""
    flags = _flags(compose["services"][PROMETHEUS_SERVICE])

    assert flags.get("web.enable-lifecycle") == "false"
    assert flags.get("web.enable-admin-api") == "false"


def test_no_prometheus_boolean_flag_uses_the_spelling_it_rejects(
    compose: dict[str, Any],
) -> None:
    """Prometheus exits on `--flag=false`, and a YAML-parsing test cannot see
    that: this one passed while the container restart-looped on startup.

    Asserted here so the spelling cannot regress without the fast suite
    saying so, rather than only the integration test noticing.
    """
    command = [str(one) for one in compose["services"][PROMETHEUS_SERVICE]["command"]]

    for entry in command:
        assert not entry.endswith("=false"), entry
        assert not entry.endswith("=true"), entry


def test_the_configuration_files_are_mounted_read_only(
    compose: dict[str, Any],
) -> None:
    for name, path in (
        (COLLECTOR_SERVICE, "collector.yaml"),
        (PROMETHEUS_SERVICE, "prometheus.yml"),
    ):
        mounts = compose["services"][name]["volumes"]
        assert any(path in str(m) and str(m).endswith(":ro") for m in mounts), name
