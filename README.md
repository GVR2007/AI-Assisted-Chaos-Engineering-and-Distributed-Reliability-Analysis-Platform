# AI-Assisted Chaos Engineering and Distributed Reliability Analysis Platform

A platform for defining reliability hypotheses, running controlled fault
experiments against a distributed application, and analysing the result from
logs, metrics and distributed traces.

Deterministic fault orchestration and safety enforcement are the core of the
system. AI assists with experiment proposals and evidence-grounded analysis
only, and never generates code or executes commands against infrastructure.

Work is tracked as a task graph in **GitHub issues**: an issue labelled
`task` carries exactly one `status:*` label, its dependencies are issue
relationships, and a pull request saying `Closes #<id>` is what finishes it.
See `.claude/skills/graph-task-pipeline-okf/SKILL.md`.

`knowledge/` is a generated, read-only mirror of that graph as an Open
Knowledge Format v0.3 bundle. Start at [knowledge/index.md](knowledge/index.md).
Never edit it by hand: `scripts/okf_export.py` rewrites it from the issues on
every issue event, so a hand edit is overwritten and the issues are always the
source of truth.

Nothing merges without the **review gate**: `scripts/review_gate.py` settles
what a machine can settle, review agents judge whether the change is the one
the task asked for, and the merge happens only on a clean report. See
`.claude/skills/review-gate/SKILL.md`.

Work was tracked in Neo4j until January 2027, and **task numbers are not issue
numbers** — task 1 is issue #42, because issues #1–#18 were already bug reports.
Older commit messages, branch names and the design document all use task
numbers. See [docs/task-issue-mapping.md](docs/task-issue-mapping.md).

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

### Configuration

The backend reads typed settings from the environment under the `CHAOS_`
prefix. `backend/.env.example` lists every variable with placeholder values;
copy it to `backend/.env`, which is git-ignored, and fill it in. Set
`CHAOS_ENV_FILE` to read a different file.

`CHAOS_DATABASE_URL` and `CHAOS_API_AUTH_TOKEN` are required and have no
defaults, because any default would be either a hardcoded secret or a silent
connection to the wrong system. The application refuses to start without them
and names each variable it could not find. Every other variable has a safe,
non-secret default: the API binds to `127.0.0.1` and AI analysis stays off
until a Claude API key is configured.

Secrets are held as `SecretStr`, so they are masked in reprs, JSON dumps,
logs and error messages. Fields declared as secrets, and backend URLs that
carry credentials, are masked or refused rather than logged.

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
cd backend && .venv/bin/python -m chaos_platform
cd frontend && npm run dev
```

The backend entry point reads `CHAOS_API_HOST`, `CHAOS_API_PORT` and
`CHAOS_LOG_LEVEL`, so the localhost bind is deliberate rather than a default.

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
