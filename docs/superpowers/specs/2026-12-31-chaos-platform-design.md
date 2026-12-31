# Design — AI-Assisted Chaos Engineering and Distributed Reliability Analysis Platform

Status: awaiting approval. Authority: `docs/problem-statement.md`.
Nothing in the task graph has been changed on the strength of this document.

## 1. Intent and why

Build the platform described in the problem statement. On top of that statement
there is one additional hard requirement that shapes every decision below: the
system must survive a **live demo driven by the author in front of a company's
engineers, within 2 to 3 months**. The audience is evaluating the author's
engineering ability, so the system must do something real while they watch.

**Success criterion.** A run the author can trigger that injects a fault into a
genuinely distributed application, shows measurable impact spreading past the
injected service, terminates the fault, verifies recovery, and produces a
report — repeatably, not once in five attempts.

## 2. Goals

- Satisfy every Engineering Core item and MVP item in the problem statement.
- Keep the AI execution boundary absolute: AI proposes structured experiments
  only; a deterministic controller validates and executes.
- Produce reproducible, evidence-grounded experiment reports.
- Be demonstrable at every point from week 3 onward.

## 3. Non-goals (from the problem statement)

- Custom kernel-level fault injection.
- Comprehensive network partition simulation.
- Support for every cloud provider.
- A new Kubernetes orchestration system.

## 4. Anti-goals

- A plan where the demo only exists at the end, leaving nothing showable if the
  schedule slips.
- A system that reads as a chaos-testing framework wrapped in an AI chatbot and
  a dashboard. The problem statement calls this insufficient.

## 5. Approaches considered

**A — Demo spine first, then depth.** Thin end-to-end run by week 3, then
deepen in passes. Costs rework; the system looks scrappy for a month.

**B — Keep the stored task order, cut scope.** Build 1→42 as stored, dropping
Loki, Tempo, resource contention, run comparison and the comparison view.
**Struck.** Dropping Tempo and Loki deletes distributed traces and logs from
MVP item 5, removes the evidence base for trace-derived discovery and
propagation analysis, and contradicts "collect and correlate logs, metrics,
traces" in Engineering Core. It is a requirements failure, not a scope cut.

**C — Evidence core first, live injection last.** Build the analysis engine
against recorded fixtures, wire live injection at the end. Rejected as a
backbone: it puts the impressive, risky part last, and a demo only becomes
reliable through repetition.

**Chosen: A with C's fixtures folded in.** Thin spine demoable by week 3;
telemetry fixtures captured in weeks 4–6 so the analysis engine has
deterministic tests that never need a live stack.

**Hard rule on thinning.** Thin the *breadth* — one fault adapter, one
telemetry backend, plain views. Never thin the *invariant-bearing* work:
the injection ledger and restore, orphan reconciliation, the AI boundary
validator, and the boundary regression suite. Silent bugs there kill the demo
and are the most expensive to retrofit.

## 6. Architecture decisions

- Local Docker Compose. No Kubernetes: less to fail live, no cluster state to
  explain.
- Single operator, though the Neo4j task graph supports collaborators.
- Backend: Python 3.12, FastAPI, SQLAlchemy + Alembic on Postgres, pytest.
- Frontend: React + TypeScript + Vite, React Flow for topology, Recharts for
  timelines, Vitest + Playwright.
- Fault injection: Docker Engine API (terminate, pause, resource limits) plus
  Toxiproxy (latency, connection interruption), behind an adapter interface.
- Observability: OpenTelemetry Collector into Prometheus, Tempo and Loki.
- AI: Claude API, structured output only, constrained by the fault action
  allowlist registry. Never code, never shell.

## 7. Demo application and its resilience behaviour (resolves F3)

Four services plus two dependencies, all OTel-instrumented. Propagation
behaviour is a **design parameter of the demo**, specified here so one fault
causes visible but bounded impact:

- `gateway` → `orders`: 2s timeout, 1 retry at 200ms backoff, **no fallback**.
  Errors surface to the caller, so impact is visible. Concurrency limit 50, so
  queueing is bounded rather than unbounded.
- `orders` → `platform-independent Postgres`: 5s timeout, no retry, no
  fallback. Returns 503 on failure.
- `orders` → `payments`: **asynchronous via Redis Streams**. Failure shows as
  consumer lag and backpressure rather than request errors.
- `inventory` → `Redis`: 500ms timeout, **falls back to a Postgres read**.
  Degrades without breaking the user path — the deliberate contrast case that
  shows the analysis engine distinguishing a failed dependency from a failed
  service.

**My call, for the message-broker Partial:** the async path uses Redis Streams
rather than adding Kafka or RabbitMQ. Redis is already in the topology, so this
adds a message-broker component class — consumer lag, backpressure, async
cascade — with no new infrastructure and no new live-demo failure mode.

## 8. Exact values (resolves F10, F11, F12, F17)

**Telemetry timing (F10).** Prometheus scrape interval 5s; OTel SDK export
interval 5s; Collector batch timeout 5s. Every stage waits a **30s settle
delay** after its boundary before its queries run. Minimum stage durations:
baseline 120s, fault 120s, recovery 180s. No stage may be shorter than 60s.

**Significance rule (F11).** A window needs **at least 100 requests** or the
verdict is `inconclusive`, never `satisfied`. Above that floor a change counts
as significant at: p95 latency delta ≥ 20%, error-rate delta ≥ 2 percentage
points absolute, throughput delta ≥ 15%.

**Severity scale, 1–5, per adapter (F12).** Policy caps severity at 3 by
default.

- Network latency: 1 = 50ms, 2 = 150ms, 3 = 300ms, 4 = 1000ms, 5 = 3000ms.
- Connection interruption: 1 = 1% of connections aborted, 2 = 5%, 3 = 20%,
  4 = 50%, 5 = 100%.
- Temporary unavailability (pause): 1 = 25% duty cycle, 2 = 50%,
  3 = continuous pause.
- Service termination: 3 = SIGTERM with restart policy intact, 5 = SIGKILL with
  restart suspended for the fault duration. Not available below 3.
- Resource contention: CPU quota remaining 1 = 75%, 2 = 50%, 3 = 25%,
  4 = 10%, 5 = 5%.

**Safety timing (F17).** Guard conditions evaluate every **5s**. An emergency
stop is acknowledged by the API within **1s** and every injected fault is
restored within **10s** of the request. Recovery verification polls every 10s
with a 300s timeout.

## 9. Safety and the control plane (resolves F1, F5, F8, F14)

- The API **binds to localhost by default** and requires a **token on every
  state-changing endpoint, emergency stop included**.
- The backend **never mounts the Docker socket**. All Docker access goes
  through a socket proxy exposing only the operations the faults need;
  **container create and exec are blocked**.
- The fault adapter accepts **only targets on the demo-app allowlist**.
- Platform Postgres and demo-app Postgres are **separate containers with
  separate credentials**. The platform's own containers can never be a fault
  target — enforced both in the policy validator and in the adapter allowlist,
  so a policy misconfiguration alone cannot reach them.
- **Per-target lease: one active experiment per target** (F14), held for the
  run's duration, so concurrent runs cannot interleave their restores.
- Operator/viewer role split; per-endpoint rate limits, tightest on injection
  and emergency stop; every control action written to the safety-event log with
  its actor.
- **Emergency stop is built early and independently of the orchestrator**
  (F6). Its only true prerequisites are the injection ledger and the state
  machine; it must work when the state machine is wrong.

## 10. Durability and reproducibility (resolves MVP 10 and Engineering Core 9)

- **Ledger stores pre-injection state before every fault** (F9). Each row
  records the inverse operation, not only the forward one — original resource
  limits, original restart policy, original proxy configuration. Crash recovery
  depends entirely on this.
- **Evidence is materialised, not just referenced.** Every stage stores the
  sampled series and trace/log excerpts alongside the query references, so a
  report stays readable after backend retention lapses. Retention: Prometheus
  30 days, Tempo 14 days, Loki 14 days.
- **The run record pins the conditions:** load profile name and generator
  version, demo-app image digests, the policy snapshot in force, and the AI
  model id. `demo-reset` guarantees an identical starting state, so two runs of
  one spec differ because the system differed.

## 11. AI integration (resolves F16)

- AI analysis is **optional and stored per run**. If the Claude API is slow or
  errors, **the run still completes** — the report renders with its analysis
  section marked unavailable. Nothing in the critical path waits on it.
- Model version is pinned in settings; prompt and response are persisted with
  each run for audit.
- **AI narrative text is excluded from run diffs**, so non-deterministic
  wording never reads as behavioural change.
- The boundary is unchanged and absolute: structured output only, validated
  against the allowlist registry before anything is stored or executed.

## 12. Test and quality gates (resolves the coverage-gate gap)

- Backend: pytest with `--cov-fail-under=80`, enforced in CI from task 1.
  Migrations and generated files excluded.
- Frontend: Vitest coverage threshold 80% on components and hooks.
- The AI boundary regression suite runs in CI on every push.
- `make test` runs both suites and the coverage gates.

## 13. Intended task-graph changes (NOT YET APPLIED)

New tasks:

- **43. Traffic driver** — load generator with steady/burst/idle profiles,
  pinned to experiment stages, recorded in the run record. Depends on 4.
  **Must precede 8, 26, 27 and 28**, which cannot produce verdicts without it.
- **44. Control-plane auth, authz and socket proxy** — section 9. Depends on 3.
  Must precede 13, so no raw-socket version is ever written.
- **45. Golden telemetry fixtures and offline harness** — recorded backend
  responses for a known fault, replayable through the same query clients, with
  expected comparator/hypothesis/impact outputs committed as goldens.
- **46. Active and queued experiments console** — in-flight, queued and recent
  runs with status, target, stage, elapsed time and per-row emergency stop.
  Closes MVP item 6. Depends on 22 and 36.
- **47. Tempo and Loki depth** — split out of tasks 5 and 23, which cover
  Collector + Prometheus in the spine.
- **48. Demo reset and rehearsal** — **the last task**, limited as instructed
  to a reset command and a script that runs the demo N times and prints the
  pass rate. Nothing else.

Edits to existing tasks: coverage threshold on 1; two Postgres instances and
per-service timeout/fallback behaviour on 4; split 5 and 23; severity mapping
on 12; socket-proxy access model on 13; inverse-operation acceptance on 16;
platform-container exclusion and per-target lease on 17; 5s guard interval on
18; re-point 19 to depend on 16 and 20, with the 1s/10s bounds; health
endpoint and model assigned to 24; significance rule on 26; AI optionality and
diff exclusion on 29, 30, 31 and 35; service-to-service proxying on 6 and 14
(F13), so network faults are not limited to dependency edges.

## 14. Sequence

- **Weeks 1–3, spine:** 1, 3, 44, 2, 4, 43, 12, 13, 16, 17, 20, 19, 22, 36,
  thin 5/23/24, plain 39, plain 34. Ends demoable.
- **Weeks 4–6, evidence:** 45, 6, 14, 7, 8, 9, 47, 25, 26, 37.
- **Weeks 7–9, judgement:** 10, 11, 27, 28, 33, 29, 30, 31, 32, 38, 46.
- **Weeks 10–12, hardening:** 15, 18, 21, 35, 40, 41, 48, 42, then rehearsal
  until the pass rate holds.

## 15. What is left to the builder

Module layout within each package, the exact Prometheus queries, React
component structure, and the wire format of the SSE event stream. Everything
with a number attached in sections 7 to 12 is fixed and not the builder's to
choose.

## 16. Risks carried

- Rework: the thin 5/23/24/34/39 get rewritten once. Accepted as the price of a
  demo at week 3.
- For roughly a month the system genuinely looks like a wrapper. The depth
  passes are real tasks, which is what keeps that temporary.
- 48 tasks in 12 weeks solo is about four a week. If week 6 slips, cut 15, 35
  and 40 — never 16, 21, 29 or 32.
