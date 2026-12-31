# AI-Assisted Chaos Engineering and Distributed Reliability Analysis Platform

A platform for defining reliability hypotheses, running controlled fault
experiments against a distributed application, and analysing the result from
logs, metrics and distributed traces.

Deterministic fault orchestration and safety enforcement are the core of the
system. AI assists with experiment proposals and evidence-grounded analysis
only, and never generates code or executes commands against infrastructure.

Work is tracked as a task graph in Neo4j. See
`.claude/skills/graph-task-pipeline/SKILL.md` once the setup PR is merged.
