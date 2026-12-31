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
- CPU contention: quota remaining 1 = 75%, 2 = 50%, 3 = 25%, 4 = 10%, 5 = 5%.
- Memory contention: limit remaining 1 = 75%, 2 = 50%, 3 = 25%, 4 = 10%,
  5 = 5% of the original limit.

**Safety timing (F17).** Guard conditions evaluate every **5s**. An emergency
stop is acknowledged by the API within **1s** and every injected fault is
restored within **10s** of the request. Recovery verification polls every 10s
with a 300s timeout.

**Guard conditions.** Guards concern **collateral damage to non-target
services**, plus a duration watchdog. A breach on the target service itself is
the experiment working, not a failure, and must not abort. Defaults,
configurable per experiment, read from Prometheus:

- any non-target service error rate above **25%** over a 30s window
- any non-target service p95 latency above **10x** its baseline
- any non-target service unhealthy for more than **60s**
- gateway success rate below **50%** over a 30s window
- the experiment exceeding its configured duration by more than **30s**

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
- **Single ownership, to remove the duplication the task review found.** The
  safety-event model and its append API belong to task 2; tasks 19 and 44 are
  its only writers — 19 for run-scoped safety decisions, 44 for control-plane
  audit entries. The socket proxy and its method allowlist belong to task 44;
  task 13 consumes it and asserts only that the backend has no socket mounted.
- **No experiment queue.** A run whose target is already leased is **refused at
  submission** with the lease holder named, not queued. A queue would need
  scheduling, fairness and cancellation semantics that a single-operator
  platform does not justify, and the problem statement asks for a concurrency
  limit, which refusal satisfies.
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
- **Browser end-to-end suite (Playwright)** over the critical flows: build an
  experiment, submit it, follow the live run, emergency stop, open the report.
  Headless in CI, wired into the test command.
- `make test` runs both suites, the coverage gates and the E2E suite.

## 13. Task graph as applied

53 tasks, 132 dependencies, acyclic, all unclaimed. Neo4j is the source of
truth; this section records what changed and why, not a second copy of it.

**Tasks added beyond the original 42:**

- **43 Traffic driver** — load generator with steady/burst/idle profiles and a
  profile-control API. Depends on 2, 4. It does not drive stage boundaries;
  task 20 selects the profile per stage and records it in the run record. This
  split exists because wiring 43 to 20 directly created the cycle
  16 -> 14 -> 43 -> 20 -> 16.
- **44 Control-plane auth, authz and socket proxy** — section 9. Depends on
  2, 3, and is a dependency of 13, so no raw-socket version is ever the easy
  path.
- **45 Golden telemetry fixtures and offline harness** — depends on 23, 43, 47;
  gates 26, which is what makes the harness load-bearing rather than optional.
- **46 Active experiments console** — depends on 19, 22, 36, 52. Surfaces
  lease refusals; no queue.
- **47 Tempo and Loki depth** — split out of 5 and 23. Depended on by 8, 25
  and 45, so nothing that reads traces or logs can be claimed before it exists.
- **48 Demo reset command** — depends on 6, 13, 16. In the spine, so every
  manual test and every demo from the first one starts from a known state.
- **49 Demo rehearsal script** — depends on 41, 48, 50. The last task.
- **50 Browser end-to-end suite** — depends on 38, 39, 40, 46.
- **51 Async and queue-depth evidence** — Redis Streams queue depth, consumer
  lag and processing rate, so the async cascade case produces a verdict rather
  than silence. Depends on 4, 26; depended on by 28.
- **52 Frontend authentication and roles** — token handling and the
  operator/viewer split in the UI. Depends on 36, 44; depended on by 38, 39,
  46, 53.
- **53 Minimal run view** — the thin live view: timeline, stage markers,
  latency and error charts, emergency stop, no impact overlay. Depends on
  19, 24, 36, 52. **This is the spine's demoable deliverable.** Task 39 is now
  its depth pass, adding the affected-components overlay from task 28.

**Dependency corrections from the task review:**

- **16 no longer depends on 15; 15 now depends on 16.** The ledger must not sit
  behind the adapter the cut list sacrifices first, and 15 restores original
  limits *from* the ledger's pre-injection state, so the edge ran backwards.
- 41 and 42 now require 28 and 34 — the tasks their own acceptance asserts.
- 14 and 15 depend on 23 and 43: their acceptance measures latency and CPU
  throttling, neither observable without metrics and load.
- 18 depends on 23, since real guards read live signals.
- 36 and 37 depend on 24 (which owns the health endpoint); 37 and 39 on 28.
- 30 depends on 22, which it reads run history from.
- Task 6 now asserts that proxies leave span peer attribution unchanged.
  Without it, routing service-to-service hops through Toxiproxy would make
  task 8 discover proxy hops as services.
- Task 24's thin pass no longer claims log sampling; that moved to 47.

## 14. Sequence

Derived from the graph, not asserted over it.

- **Spine, 24 tasks** — 1, 3, 2, 44, 4, 43, 12, 13, 16, 17, 11, 10, 20, 19,
  22, 5, 23, 24, 6, 14, 36, 52, 53, 48. Ends with a demoable run: inject a
  fault, watch latency or error rate move, stop it, verify recovery, reset.
  No report and no impact overlay at this point — both legitimately require the
  evaluation engines.
- **Then, in dependency layers:** 7, 15, 18, 21, 29, 46, 47 — then 8, 25, 45 —
  then 9, 26 — then 27, 30, 33, 51 — then 28, 38 — then 31, 37, 39 — then
  32, 34 — then 35, 41 — then 40, 42 — then 50 — then 49.

**Honest arithmetic, which the earlier week-by-week sequence hid.** The spine
is 24 tasks, not the dozen the week-3 target implied. At four tasks a week the
first demo lands near **week 6**, and all 53 need about **five a week** to
finish inside twelve weeks. That is achievable but leaves little slack for the
rehearsal loop the success criterion depends on. Treat week 6 as the demoable
milestone and protect it.

## 15. What is left to the builder

Module layout within each package, the exact Prometheus queries, React
component structure, and the wire format of the SSE event stream. Everything
with a number attached in sections 7 to 12 is fixed and not the builder's to
choose.

## 16. Risks carried

- Rework is real but now owned: 5 and 23 deepen via 47, 53 deepens via 39,
  24's logs arrive with 47. No depth pass is left as an intention.
- For roughly the first month the system genuinely looks like a wrapper. The
  depth passes are tasks, which is what keeps that temporary.
- 53 tasks in twelve weeks solo is about five a week, and tasks 4, 13, 16, 20,
  26 and 34 are each multi-day. Task 4 is the oversized one the review
  flagged and is still a single task; split it if week 2 slips.
- **Revised cut list.** If the schedule slips, cut 15, 35 and 37 — all three
  are depended on by nothing. Cutting 40 also requires re-pointing or cutting
  50, which depends on it. Never cut 16, 21, 29 or 32.
- The longest dependency chain is 18 deep and front-loaded, so a slip in the
  spine propagates further than a slip after it.
