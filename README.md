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

`make test` runs the backend pytest suite with a `--cov-fail-under=80` gate and
the frontend Vitest suite with 80% statement, branch, function and line
thresholds. Database migrations and generated files are excluded from coverage.
CI runs the same commands, installing with `npm ci` so the committed lockfile is
authoritative.

The frontend thresholds are **per file** and apply both globally and to
`src/components/**` and `src/hooks/**`. Aggregate thresholds would let a wholly
untested file hide behind its covered neighbours, and globs alone would stop
gating any code moved out of those two directories.

### Database, schema and migrations

The platform stores its experiments, runs and evidence in Postgres. The
connection URL comes from `CHAOS_DATABASE_URL`, the same variable the settings
module reads. There is deliberately no default: nothing in the source tree
holds a credential, and a fallback here would mean an unset variable made the
API refuse to boot while the migration tooling quietly connected to localhost.

```bash
export CHAOS_DATABASE_URL=postgresql+psycopg://chaos@localhost:5432/chaos_platform
make migrate          # apply every migration
```

Alembic lives in `backend/src/chaos_platform/migrations`, configured by
`backend/alembic.ini`. Roll back with
`cd backend && .venv/bin/python -m alembic downgrade -1`; a downgrade to
`base` leaves an empty database, which the test suite asserts by rebuilding
the schema afterwards.

The schema tests run against a real Postgres, because the schema relies on
JSONB, a partial unique index and a plpgsql trigger. By default the suite
starts its own throwaway container on port 54329 and removes it afterwards;
set `CHAOS_TEST_DATABASE_URL` to use a server you already have, which is what
CI does.

Without either, those tests **fail** rather than skip. They are task 2's
acceptance criterion — migrations applying and rolling back, the round trip of
every model, and the safety-event actor rule — so a green run that quietly
omitted them would be a false pass. To accept that trade deliberately, set
`CHAOS_ALLOW_SKIPPING_SCHEMA_TESTS=1` and they skip with the reason.

### Running the two halves together

```bash
cd backend && .venv/bin/python -m uvicorn chaos_platform.app:app --app-dir src
cd frontend && npm run dev
```

The dashboard calls the backend under the `/api` prefix, which the Vite dev
server proxies to the backend and rewrites away. It must not call `/`, which in
development is the dashboard's own page.
