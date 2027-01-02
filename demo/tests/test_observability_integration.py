"""Task 5 acceptance: a metric from one demo request, read back from Prometheus.

The whole point of this task is a pipeline, and a pipeline is the one thing
a unit test cannot establish: SDK -> OTLP/HTTP -> Collector -> Prometheus
exposition -> scrape -> query API. Every hop has its own way of silently
dropping data, and issue #8 was precisely a broken hop that looked healthy.

So this runs the real Collector and the real Prometheus from the compose
file, drives a real checkout through the real demo services in-process, and
then asks Prometheus's query API for the metric that request produced.

Only those two containers are started. The demo services run in-process
rather than as containers because the metric is emitted by the same SDK code
either way, and building four images would add minutes without adding
coverage of the pipeline under test.

Refused rather than skipped unless the opt-out is set: a suite that quietly
skips its only end-to-end test reports green while proving nothing.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from opentelemetry import metrics as metrics_api
from opentelemetry import trace as trace_api
from opentelemetry.util._once import Once

from demo_app import metrics as demo_metrics
from demo_app.clients.http import ResilientHttpClient
from demo_app.clients.postgres import OrderRepository, StockRepository
from demo_app.clients.redis_cache import StockCache
from demo_app.clients.redis_stream import PaymentsPublisher
from demo_app.config import TelemetrySettings
from demo_app.policies import (
    GATEWAY_TO_ORDERS,
    INVENTORY_TO_POSTGRES,
    INVENTORY_TO_REDIS,
    ORDERS_TO_INVENTORY,
    ORDERS_TO_PAYMENTS,
    ORDERS_TO_POSTGRES,
)
from demo_app.services import gateway, inventory, orders
from demo_app.telemetry import configure_telemetry, reset_for_tests
from fakes import FakePool, FakeRedis

DEMO_DIR = Path(__file__).resolve().parents[1]
COMPOSE_FILE = DEMO_DIR / "docker-compose.yml"
SERVICES = ("otel-collector", "prometheus")
SKIP_OPT_OUT_ENV = "CHAOS_ALLOW_SKIPPING_DOCKER_TESTS"

OTLP_PORT = 18318
PROMETHEUS_PORT = 19090
OTLP_ENDPOINT = f"http://127.0.0.1:{OTLP_PORT}"
PROMETHEUS_URL = f"http://127.0.0.1:{PROMETHEUS_PORT}"

READY_TIMEOUT_SECONDS = 90.0
#: Export (5s) + scrape (5s) + slack. Generous on purpose: the test asserts
#: the data arrives, not how fast, and a tight bound here would be a flaky
#: assertion about timing rather than about the pipeline.
PIPELINE_TIMEOUT_SECONDS = 60.0
POLL_SECONDS = 1.0

CHECKOUT = {"sku": "demo-widget", "quantity": 2, "amount_cents": 1999}
STOCK = {"sku": "demo-widget", "quantity": 10, "source": "redis"}


def _compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), *args],
        capture_output=True,
        text=True,
        check=check,
        timeout=300,
    )


def _unavailable_reason() -> str | None:
    try:
        subprocess.run(
            ["docker", "version"], capture_output=True, check=True, timeout=60
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        return f"the Docker daemon is not reachable ({type(e).__name__})"
    return None


def _already_running() -> list[str]:
    """Which of SERVICES have a container up right now.

    The fixture refuses to touch a stack it did not start. `docker compose
    down` takes no service list, so the obvious teardown removes the whole
    `chaos-demo` project, and `-v` takes its named volumes with it -- which
    means `make demo-up` followed by `make test` used to delete the demo's
    Postgres data. Refusing is better than a narrower teardown, because it
    also keeps this test off a Prometheus that is already holding somebody
    else's series.
    """
    finished = _compose("ps", "--status", "running", "--format", "{{.Service}}",
                        check=False)
    if finished.returncode != 0:
        return []
    running = {line.strip() for line in finished.stdout.splitlines() if line.strip()}
    return sorted(running.intersection(SERVICES))


def _refuse_or_skip(message: str) -> None:
    if os.environ.get(SKIP_OPT_OUT_ENV, "").strip():
        pytest.skip(message)
    pytest.fail(
        f"{message}. Set {SKIP_OPT_OUT_ENV}=1 to skip these deliberately.",
        pytrace=False,
    )


def _force_global_providers_resettable() -> None:
    """Let this module install providers even though others already did.

    Each global is set once per process, so an earlier test owns it. The
    metrics and logs globals live in ``opentelemetry.<signal>._internal``,
    not in the package that re-exports ``set_*_provider`` -- resetting the
    re-exporting module changes an attribute nobody reads, and the setter
    logs "Overriding of current MeterProvider is not allowed" and keeps the
    old provider. That is exactly what made this test pass alone and fail in
    the full suite: the request was instrumented against a provider that
    exported nowhere.

    Only ``opentelemetry.trace`` holds its globals directly, which is why
    the trace tests got away with the simpler form.
    """
    import opentelemetry.logs._internal as logs_internal
    import opentelemetry.metrics._internal as metrics_internal

    metrics_internal._METER_PROVIDER_SET_ONCE = Once()
    metrics_internal._METER_PROVIDER = None
    logs_internal._LOGGER_PROVIDER_SET_ONCE = Once()
    logs_internal._LOGGER_PROVIDER = None
    trace_api._TRACER_PROVIDER_SET_ONCE = Once()
    trace_api._TRACER_PROVIDER = None


def _clear_instrument_caches() -> None:
    """Drop every cached instrument in demo_app.metrics.

    Generic rather than a hand-written list: an instrument added later would
    otherwise keep a stale meter and this test would quietly stop covering
    it.
    """
    for name in dir(demo_metrics):
        candidate = getattr(demo_metrics, name)
        if hasattr(candidate, "cache_clear"):
            candidate.cache_clear()


def _get(url: str, timeout: float = 5.0) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
            return json.loads(response.read())
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return None


def _ready(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as response:  # noqa: S310
            return response.status == 200
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def _wait_until(predicate, timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return
        time.sleep(POLL_SECONDS)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


def query(expression: str) -> list[dict]:
    """Ask the Prometheus HTTP query API, as the acceptance criterion says."""
    url = f"{PROMETHEUS_URL}/api/v1/query?{urllib.parse.urlencode({'query': expression})}"
    answer = _get(url)
    if not answer or answer.get("status") != "success":
        return []
    return answer["data"]["result"]


@pytest.fixture(scope="module")
def observability_stack() -> Iterator[None]:
    """The real Collector and the real Prometheus, from the compose file."""
    reason = _unavailable_reason()
    if reason is not None:
        _refuse_or_skip(reason)

    running = _already_running()
    if running:
        _refuse_or_skip(
            f"the demo stack is already running ({', '.join(running)});"
            " this test will not start or stop a stack it does not own."
            " Run `make demo-down` first"
        )

    _compose("up", "-d", *SERVICES)
    try:
        _wait_until(
            lambda: _ready(f"{PROMETHEUS_URL}/-/ready"),
            READY_TIMEOUT_SECONDS,
            "Prometheus to become ready",
        )
        yield
    finally:
        # Only the two containers this fixture started. Never a bare `down`,
        # which ends the whole project, and never a project-level `-v`, which
        # deletes the demo's Postgres volume along with it.
        _compose("rm", "--force", "--stop", "--volumes", *SERVICES, check=False)


def _attempts_total() -> float:
    """The sum of every ``demo_hop_attempts_total`` series, or 0."""
    return sum(float(one["value"][1]) for one in query("demo_hop_attempts_total"))


@pytest.fixture(scope="module")
def attempts_before_the_request(observability_stack: None) -> float:
    """What Prometheus already held before this run drove anything.

    The Prometheus volume outlives a run, so asserting that the metric
    merely *exists* would pass on a series an earlier run left behind --
    with this run's export completely broken. Reproduced: pointing the OTLP
    endpoint at a dead port against a stack holding old data gave 4 passed.
    The tests below assert an increase over this number instead.
    """
    return _attempts_total()


@pytest.fixture(scope="module")
def one_demo_request(
    observability_stack: None, attempts_before_the_request: float
) -> Iterator[str]:
    """Drive one checkout through gateway, orders and inventory, exporting."""
    # Force the providers: set_meter_provider and set_tracer_provider take
    # effect once per process, and other tests in this suite have already
    # configured them.
    reset_for_tests()
    _force_global_providers_resettable()

    configure_telemetry(
        TelemetrySettings(
            service_name="gateway",
            otlp_endpoint=OTLP_ENDPOINT,
            export_interval_millis=5000,
            log_level="INFO",
        )
    )

    # After the provider is installed, not before. demo_app.metrics caches
    # every instrument, and anything cached against an earlier test's
    # provider would go on recording into it -- so the request would look
    # instrumented while exporting nowhere. Clearing before installing left
    # that window open, which is why this test passed alone and failed in
    # the full suite.
    _clear_instrument_caches()

    inventory_app = inventory.create_app(
        inventory.InventoryDeps(
            cache=StockCache(
                FakeRedis(values={"stock:demo-widget": "10"}), INVENTORY_TO_REDIS
            ),
            repository=StockRepository(FakePool(value=10), INVENTORY_TO_POSTGRES),
        )
    )
    orders_app = orders.create_app(
        orders.OrdersDeps(
            inventory=ResilientHttpClient(
                ORDERS_TO_INVENTORY,
                client=httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=inventory_app),
                    base_url="http://inventory.test",
                ),
            ),
            repository=OrderRepository(FakePool(), ORDERS_TO_POSTGRES),
            payments=PaymentsPublisher(FakeRedis(), ORDERS_TO_PAYMENTS),
        ),
        run_outbox=False,
    )
    gateway_app = gateway.create_app(
        gateway.GatewayDeps(
            orders=ResilientHttpClient(
                GATEWAY_TO_ORDERS,
                client=httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=orders_app),
                    base_url="http://orders.test",
                ),
            )
        )
    )

    import anyio

    async def drive() -> str:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=gateway_app),
            base_url="http://demo.test",
        ) as client:
            response = await client.post("/checkout", json=CHECKOUT)
            assert response.status_code == 201, response.text
            return str(response.json()["trace_id"])

    trace_id = anyio.run(drive)

    # Push what the SDK is holding, rather than waiting out the interval.
    provider = metrics_api.get_meter_provider()
    if hasattr(provider, "force_flush"):
        provider.force_flush(timeout_millis=10_000)

    yield trace_id
    reset_for_tests()


# --------------------------------------------------------------------------
# The acceptance criterion.
# --------------------------------------------------------------------------


def test_a_metric_from_one_demo_request_is_retrievable_from_prometheus(
    one_demo_request: str, attempts_before_the_request: float
) -> None:
    """The criterion, end to end through every hop of the pipeline."""
    # Act: wait for this run's attempts to arrive, not for any at all.
    _wait_until(
        lambda: _attempts_total() > attempts_before_the_request,
        PIPELINE_TIMEOUT_SECONDS,
        "demo_hop_attempts from this run to reach Prometheus",
    )

    # Assert
    series = query("demo_hop_attempts_total")
    assert series, "no demo_hop_attempts series in Prometheus"
    assert _attempts_total() > attempts_before_the_request, (
        "the series in Prometheus did not grow, so nothing this run exported"
        " reached it"
    )


def test_the_metric_carries_the_hop_it_came_from(one_demo_request: str) -> None:
    """A counter with no hop label cannot tell a gateway failure from a
    database one, which is the whole use the analysis engine makes of it."""
    _wait_until(
        lambda: query("demo_hop_attempts_total"),
        PIPELINE_TIMEOUT_SECONDS,
        "the metric to arrive",
    )

    hops = {
        one["metric"].get("hop")
        for one in query("demo_hop_attempts_total")
        if one["metric"].get("hop")
    }

    assert hops, "no hop label survived the pipeline"
    assert any("orders" in hop for hop in hops), hops


def test_the_collector_is_the_source_prometheus_scraped(
    one_demo_request: str,
) -> None:
    """Proves the scrape path, not just that a series exists: a metric that
    reached Prometheus some other way would not carry this job."""
    _wait_until(
        lambda: query('up{job="chaos-demo-collector"}'),
        PIPELINE_TIMEOUT_SECONDS,
        "the collector scrape target to report up",
    )

    target = query('up{job="chaos-demo-collector"}')
    assert target
    assert float(target[0]["value"][1]) == 1.0, "Prometheus cannot scrape the Collector"


def test_the_query_api_answers_before_any_metric_exists(
    observability_stack: None,
) -> None:
    """The control: the assertions above must be able to fail.

    If the query API answered "success" with an empty result for everything,
    every test here would pass whatever the pipeline did.
    """
    assert query("a_metric_that_was_never_emitted_total") == []
