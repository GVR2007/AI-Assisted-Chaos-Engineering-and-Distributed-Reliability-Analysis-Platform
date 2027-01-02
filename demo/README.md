# Demo distributed application

The system the chaos platform runs experiments against. Four services over two
dependencies, all instrumented with the OpenTelemetry SDK for traces, metrics
and logs.

```
client ──► gateway ──► orders ──► inventory ──► demo-redis
                          │                 └─► demo-postgres (fallback)
                          ├──► demo-postgres
                          └──► demo-redis (payments stream) ──► payments ──► demo-postgres
```

One `POST /checkout` traverses **gateway, orders and inventory** plus the
demo-app Redis and Postgres, and is emitted as a **single trace**: HTTP hops
carry W3C `traceparent` headers via the OpenTelemetry httpx and FastAPI
instrumentation, and the Redis Streams hop carries the same context as a field
of the message, so the payments consumer continues the producing trace.

## Resilience behaviour

All of it is declared in `src/demo_app/policies.py`. The table separates what
section 7 of `docs/superpowers/specs/2026-12-31-chaos-platform-design.md`
actually fixes from what this demo chose, because the table is what a reviewer
checks conformance against.

**Fixed by section 7**, quoted as written there:

| Hop | Timeout | Retries | Backoff | Fallback | Other |
| --- | --- | --- | --- | --- | --- |
| `gateway -> orders` | 2s | 1 | 200ms | none (errors surface) | concurrency limit 50 |
| `orders -> postgres` | 5s | 0 | — | none | 503 on failure |
| `orders -> payments` | — | — | — | none | asynchronous over Redis Streams; failure shows as consumer lag and backpressure |
| `inventory -> redis` | 500ms | 0 | — | Postgres read | degrades without breaking |

**Chosen by this demo**, because section 7 does not give them:

| Value | Chosen | Why |
| --- | --- | --- |
| `gateway -> orders` failure status | 504 | The hop's failure is a timeout; section 7 says errors surface, not with which code. |
| `orders -> payments` publish timeout | 1s | Section 7 fixes only that the hop is asynchronous. A publish still needs a bound, or a slow broker stalls the request it is meant not to touch. |
| `orders -> inventory` | 1s, 0 retries, 503 | Section 7 names no caller for inventory, and the demo needs it on the request path so one request traverses three services. |
| `inventory -> postgres`, `payments -> postgres` | 5s, 0 retries, 503 | The fallback read and the consumer's write follow the contract section 7 fixes for `orders -> postgres`. |

None of the fixed four is bent to cover a hop section 7 does not name.

## Correctness under a fault

A fault must not cost an order or charge one twice, so three things hold
independently of the numbers above:

- **One checkout is one order.** The gateway mints an `Idempotency-Key` per
  checkout and sends it with both attempts of its retry; `orders` stores it
  `UNIQUE` and answers a replay with the order the first attempt wrote.
  Without it a 2.5s database delay produced two orders and two payments for a
  checkout the client was told had failed.
- **A payment that misses the broker is recovered.** Each order records a
  `payment_status` of `pending`, `queued`, `unqueued` or `unknown`, and
  `orders` sweeps the unsettled ones back onto the stream. A publish that
  times out is `unknown`, not `unqueued`: a *paused* cache times the call out
  and still has the message afterwards, while a *stopped* one never took it.
- **A payment the consumer could not write is redelivered.** Unacknowledged
  entries stay in the pending list and are reclaimed, on startup and
  periodically, so a fault that clears settles without a restart. The depth is
  published as `demo_payments_pending`, which is the consumer lag section 7
  names as this hop's symptom.

## Running it

```bash
make demo-up      # docker compose -f demo/docker-compose.yml up --build -d --wait
make demo-smoke   # one checkout through three services, printing the trace id
make demo-logs
make demo-down    # removes the volumes too
```

Host ports are in the 18080+ range: gateway 18080, orders 18081, inventory
18082, payments 18083, Postgres 18432, Redis 18379, the Collector's OTLP
intake 18318 and its Prometheus exposition 18889, and Prometheus 19090. Every one of them binds
`DEMO_BIND_ADDRESS`, which defaults to `127.0.0.1` — Docker publishes below
ufw, so an unqualified port reaches the LAN and any tailnet whatever the host
firewall says. Override these and the rest with the variables in
`.env.example`.

The gateway is the service a client is meant to call. The other three publish
a port as well, for `make demo-smoke` and for inspecting a fault by hand;
nothing in the demo calls them that way.

## The two databases

The demo-app Postgres is a **separate container with separate credentials**
from the platform's own Postgres, which design section 9 requires and
`tests/test_compose.py` enforces:

- container `chaos-demo-postgres`, volume `chaos-demo-postgres-data`, network
  `chaos-demo-net`, compose project `chaos-demo`, host port 18432;
- every credential comes from a `DEMO_*` variable, so a platform setting
  cannot be picked up by accident — `load_settings` fails with the name of the
  missing variable rather than falling back to anything;
- the services log in as `demo_app_user`, a role `db/01-app-role.sh` creates
  with row access to three tables and nothing else. It is **not** the image's
  bootstrap superuser, which is a separate identity
  (`DEMO_POSTGRES_SUPERUSER`) that no service is given;
- the local defaults are placeholders, not secrets, and are asserted to be
  demo-scoped;
- the cache requires `DEMO_REDIS_PASSWORD`; an unauthenticated one can be
  emptied or have payment messages injected into it;
- if a compose file appears elsewhere in the repository, the test fails should
  it reuse the demo's container, volume, network, port or credentials —
  `tests/test_compose_separation.py` proves each of those checks against a
  crafted violation, so the check holds before any platform stack exists.

## Telemetry

Export is OTLP over HTTP to `OTEL_EXPORTER_OTLP_ENDPOINT`, which compose fills
from `DEMO_OTLP_ENDPOINT`, which now defaults to the Collector at
`http://otel-collector:4318`. Emptying it turns the exporters off rather than
leaving the services retrying, which is what it did before the Collector
existed. An endpoint without an `http(s)://` scheme is refused at startup,
because this package exports OTLP over HTTP and the gRPC port would export
into nothing. Trace-context propagation is installed either way, so one
request is one trace with or without a Collector listening.

A console handler is always attached to the root logger at `DEMO_LOG_LEVEL`,
so `make demo-logs` carries the fallback, publish-failure and consumer
warnings — and the exporter's own failures — whether or not a Collector
exists. Startup states either the endpoint it will use or that export is off.

## Tests

`make test-demo` — part of `make test` — runs the suite with its own 80%
coverage gate. **`tests/test_observability_integration.py` needs Docker** —
it starts the real Collector and Prometheus and queries them, because a
configuration file asserted as text proves nothing about a pipeline. It
*fails* rather than skips when Docker is missing, on the same reasoning as
the schema tests; set `CHAOS_ALLOW_SKIPPING_DOCKER_TESTS=1` to accept that
trade deliberately. It also refuses to run when the demo stack is already up,
rather than tearing down a stack it does not own.

Everything else needs nothing: each hop's timeout, retry count,
backoff, concurrency limit and fallback is asserted against stubs, and the
container, credential and network separation is asserted by parsing the
compose file.

Two consequences of having no database or broker in the suite are worth
knowing:

- The SQL is exercised against stubs that model the `UNIQUE` constraint and
  `INSERT ... RETURNING`, not against a server. The upsert, the outbox query,
  the `CHECK` constraint and the least-privilege role were verified by hand
  against `postgres:16-alpine`; a task that adds a database harness here
  should fold that in.
- Trace propagation cannot be checked by counting spans in-process:
  `httpx.ASGITransport` runs the callee in the caller's own task, so its span
  inherits the right parent even when no `traceparent` is sent.
  `tests/test_trace_propagation.py` asserts the header on a real loopback
  socket and replays the callee with the ambient context cleared instead.
