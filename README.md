# AI-Assisted Chaos Engineering and Distributed Reliability Analysis Platform

A platform for defining reliability hypotheses, running controlled fault
experiments against a distributed application, and analysing the result from
logs, metrics and distributed traces.

Deterministic fault orchestration and safety enforcement are the core of the
system. AI assists with experiment proposals and evidence-grounded analysis
only, and never generates code or executes commands against infrastructure.

Work is tracked as a task graph in Neo4j. See
`.claude/skills/graph-task-pipeline/SKILL.md`.

## Repository layout

```
backend/    FastAPI control plane (Python 3.12, pytest)
frontend/   Dashboard (React + TypeScript, Vite, Vitest)
demo/       Demo distributed application the experiments run against
scripts/    Task-graph helper for the Neo4j pipeline
docs/       Problem statement and platform design
```

## Development

Requires Python 3.12+, Node 22+ and GNU Make.

```bash
make install   # create backend/.venv and install frontend packages
make test      # run every suite and its coverage gate
make build     # build the frontend for production
make help      # list all commands
```

`make test` runs the backend pytest suite with a `--cov-fail-under=80` gate, the
demo-app pytest suite with a gate of its own at the same 80% floor, and the
frontend Vitest suite with 80% statement, branch, function and line thresholds.
Database migrations and generated files are excluded from coverage. CI runs the
same commands, installing with `npm ci` so the committed lockfile is
authoritative.

The demo application has its own virtualenv so the control plane stays free of
the demo's OpenTelemetry and driver dependencies, and its suite needs no Docker.

The frontend thresholds are **per file** and apply both globally and to
`src/components/**` and `src/hooks/**`. Aggregate thresholds would let a wholly
untested file hide behind its covered neighbours, and globs alone would stop
gating any code moved out of those two directories.

### Running the two halves together

```bash
cd backend && .venv/bin/python -m uvicorn chaos_platform.app:app --app-dir src
cd frontend && npm run dev
```

The dashboard calls the backend under the `/api` prefix, which the Vite dev
server proxies to the backend and rewrites away. It must not call `/`, which in
development is the dashboard's own page.

### The demo application

```bash
make demo-up      # build and start gateway, orders, inventory, payments + deps
make demo-smoke   # one checkout across three services, printing the trace id
make demo-down    # stop it and remove its volumes
```

See [demo/README.md](demo/README.md) for the topology, the fixed per-hop
resilience behaviour and why the demo-app Postgres is a separate container with
separate credentials from the platform's own.
