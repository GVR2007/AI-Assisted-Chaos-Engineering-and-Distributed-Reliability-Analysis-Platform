# AI-Assisted Chaos Engineering and Distributed Reliability Analysis Platform

A platform for defining reliability hypotheses, running controlled fault
experiments against a distributed application, and analysing the result from
logs, metrics and distributed traces.

Deterministic fault orchestration and safety enforcement are the core of the
system. AI assists with experiment proposals and evidence-grounded analysis
only, and never generates code or executes commands against infrastructure.

Work is tracked as a task graph in Neo4j. See
`.claude/skills/graph-task-pipeline/SKILL.md` once the setup PR is merged.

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
make help      # list all commands
```

`make test` runs the backend pytest suite with a `--cov-fail-under=80` gate and
the frontend Vitest suite with 80% statement, branch, function and line
thresholds on `src/components/**` and `src/hooks/**`. Database migrations and
generated files are excluded from coverage. CI runs the same command.
