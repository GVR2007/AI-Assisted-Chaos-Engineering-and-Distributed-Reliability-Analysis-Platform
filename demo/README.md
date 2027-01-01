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

Fixed by section 7 of `docs/superpowers/specs/2026-12-31-chaos-platform-design.md`
and declared once, as data, in `src/demo_app/policies.py`:

| Hop | Timeout | Retries | Backoff | Fallback | Other |
| --- | --- | --- | --- | --- | --- |
| `gateway -> orders` | 2s | 1 | 200ms | none (errors surface) | concurrency limit 50 |
| `orders -> postgres` | 5s | 0 | — | none | 503 on failure |
| `orders -> payments` | 1s publish | 0 | — | none | asynchronous over Redis Streams; failure shows as consumer lag |
| `inventory -> redis` | 500ms | 0 | — | Postgres read | degrades without breaking |

Three further hops the demo needs are not in section 7 and are declared
separately rather than bending one of the fixed four: `orders -> inventory`
(section 7 names no caller for inventory), and `inventory -> postgres` and
`payments -> postgres`, which follow the same 5s / no-retry contract section 7
fixes for `orders -> postgres`.

## Running it

```bash
make demo-up      # docker compose -f demo/docker-compose.yml up --build -d --wait
make demo-smoke   # one checkout through three services, printing the trace id
make demo-logs
make demo-down    # removes the volumes too
```

Host ports are in the 18080+ range: gateway 18080, orders 18081, inventory
18082, payments 18083, Postgres 18432, Redis 18379. Override them with the
variables in `.env.example`.

## The two databases

The demo-app Postgres is a **separate container with separate credentials**
from the platform's own Postgres, which design section 9 requires and
`tests/test_compose.py` enforces:

- container `chaos-demo-postgres`, volume `chaos-demo-postgres-data`, network
  `chaos-demo-net`, compose project `chaos-demo`, host port 18432;
- every credential comes from a `DEMO_POSTGRES_*` variable, so a platform
  setting cannot be picked up by accident — `load_settings` fails with the name
  of the missing variable rather than falling back to anything;
- the local defaults (`demo_app_user` / `demo_app_local_placeholder` /
  `demo_app`) are placeholders, not secrets, and are asserted to be
  demo-scoped;
- if a platform compose file appears elsewhere in the repository, the test
  fails should it reuse the demo's container, volume, port or credentials.

## Telemetry

Export is OTLP over HTTP to `OTEL_EXPORTER_OTLP_ENDPOINT`, which compose fills
from `DEMO_OTLP_ENDPOINT`. Task 5 builds the Collector; until then the variable
is empty, which turns the exporters off rather than leaving the services
retrying. Trace-context propagation is installed either way, so one request is
one trace with or without a Collector listening.

## Tests

`make test-demo` — part of `make test` — runs the suite with its own 80%
coverage gate. Nothing in it needs Docker: each hop's timeout, retry count,
backoff, concurrency limit and fallback is asserted against stubs, and the
container/credential separation is asserted by parsing the compose file.
