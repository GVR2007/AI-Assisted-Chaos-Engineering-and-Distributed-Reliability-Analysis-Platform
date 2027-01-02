# Task number to issue number

The project tracked its work as a task graph in Neo4j until January 2027,
when it moved to GitHub issues. The two numberings do not agree and never
will: issues #1-#18 were already bug reports by the time the tasks were
created, so task 1 is issue #42, not issue #1.

This matters when reading anything written before the move. The design
document sequences the work as "1, 3, 2, 44, 4, 43...", commit messages say
"task 44", and branches are named `task-6`. All of those are **task**
numbers. Anything written as `#47` is an **issue** number.

Every migrated issue also records its original task number in its body, so
this table is a convenience, not the only copy.

## Features

| Feature | Issue |
| --- | --- |
| Foundation | #28 |
| Target system and telemetry plane | #29 |
| Topology and dependency analysis | #30 |
| Hypotheses and experiment definition | #31 |
| Fault injection adapters | #32 |
| Safety policy engine | #33 |
| Orchestration engine | #34 |
| Observability integration | #35 |
| Reliability evaluation | #36 |
| AI assistance, bounded | #37 |
| Recovery verification | #38 |
| Reporting and reproducibility | #39 |
| Dashboard | #40 |
| Demo and documentation | #41 |

## Tasks

| Task | Issue | Title | Status at migration |
| --- | --- | --- | --- |
| 1 | #42 | Repo skeleton and test command | Done |
| 2 | #43 | Core schema and migrations | Done |
| 3 | #44 | Settings and secret validation | Done |
| 4 | #45 | Demo distributed app | Done |
| 5 | #46 | Observability stack: Collector and Prometheus | In review |
| 6 | #47 | Toxiproxy data path | In review |
| 7 | #48 | Static topology ingestion | None |
| 8 | #56 | Trace-derived edge discovery | None |
| 9 | #57 | Topology merge and API | None |
| 10 | #49 | Hypothesis schema and predicates | Done |
| 11 | #58 | Experiment spec schema | In review |
| 12 | #50 | Fault action allowlist registry | Done |
| 13 | #59 | Adapter interface and Docker adapter | In review |
| 14 | #60 | Network adapter via Toxiproxy | None |
| 15 | #73 | Resource contention adapter | None |
| 16 | #61 | Injection ledger and restore | None |
| 17 | #62 | Policy validator | None |
| 18 | #74 | Automatic abort conditions | None |
| 19 | #75 | Emergency stop and safety log | None |
| 20 | #63 | Experiment state machine | None |
| 21 | #64 | Crash recovery and orphan reconciliation | None |
| 22 | #65 | Run history API | None |
| 23 | #51 | Telemetry query clients: Prometheus | None |
| 24 | #66 | Stage collectors and live event stream | None |
| 25 | #67 | Telemetry snapshot persistence | None |
| 26 | #76 | Window comparator | None |
| 27 | #77 | Hypothesis evaluation engine | None |
| 28 | #83 | Impact and propagation analysis | None |
| 29 | #52 | AI client with hard boundary | None |
| 30 | #68 | AI experiment proposal generator | None |
| 31 | #84 | Evidence-grounded analysis | None |
| 32 | #85 | Boundary regression tests | None |
| 33 | #78 | Recovery verifier | None |
| 34 | #86 | Report builder | None |
| 35 | #87 | Reproduction and comparison | None |
| 36 | #69 | Frontend shell and API client | None |
| 37 | #88 | Topology view | None |
| 38 | #79 | Experiment builder UI | None |
| 39 | #89 | Live run view | None |
| 40 | #90 | Report and comparison view | None |
| 41 | #91 | End-to-end demo scenario | None |
| 42 | #92 | Documentation | None |
| 43 | #53 | Traffic driver | In review |
| 44 | #54 | Control-plane auth, authz and socket proxy | Done |
| 45 | #70 | Golden telemetry fixtures and offline harness | None |
| 46 | #80 | Active experiments console | None |
| 47 | #55 | Tempo and Loki depth | None |
| 48 | #71 | Demo reset command | None |
| 49 | #94 | Demo rehearsal script | None |
| 50 | #93 | Browser end-to-end suite | None |
| 51 | #81 | Async and queue-depth evidence | None |
| 52 | #72 | Frontend authentication and roles | None |
| 53 | #82 | Minimal run view | None |
