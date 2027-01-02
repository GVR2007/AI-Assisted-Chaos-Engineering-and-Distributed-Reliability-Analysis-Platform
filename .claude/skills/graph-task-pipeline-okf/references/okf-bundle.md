---
type: Reference
title: "The OKF bundle"
description: "What knowledge/ contains, how it is generated, and which OKF v0.3 fields it uses."
resource: https://github.com/open-knowledge-format/open-knowledge-format
tags:
  - okf
  - knowledge
sources:
  - id: okf-spec
    title: "Open Knowledge Format, version 0.3"
    resource: https://github.com/open-knowledge-format/open-knowledge-format/blob/main/SPEC.md
generated:
  by: claude-code/opus-5
  at: "2027-01-02"
---

# The OKF bundle

`knowledge/` is a generated, read-only mirror of the issue graph, written as an Open
Knowledge Format v0.3 bundle: Markdown files whose YAML frontmatter carries the
metadata, and whose links are the edges.[^okf-spec] The issues remain the source of
truth. Nothing reads the bundle back, so a stale bundle can never corrupt the graph.

## Layout

```
knowledge/
  index.md              the only file with okf_version; also the summary by status
  features/<number>-<slug>.md  type: Feature
  tasks/<number>.md            type: Task
  people/<login>.md            type: Person
  prs/<number>.md              type: Pull Request
  files/<slug>-<hash>.md       type: File
  <folder>/index.md            a plain bullet list of that folder's concepts
```

A concept's id is its path without `.md`, so task 12 is `/tasks/12`. `index.md` and
`log.md` are reserved names and are never concepts.

Every name carries something that cannot collide, because a slug alone can. Two features
titled `Data Ingestion` and `data ingestion` slug alike, and so do `src/__init__.py` and
`src/init.py`; a title of `Log` would take a reserved name. So a feature is prefixed with
its issue number, and a file concept is suffixed with a short digest of its exact path.
A slug is also capped at 60 characters, so a long title cannot exceed the filename
limit.

Only an issue labelled `task` becomes a Task, and only one labelled `feature` becomes a
Feature. An ordinary bug report or question in the same repository is left out, rather
than exported as a task with nothing in it.

## Fields

Every concept carries the spec's own keys:

- `type` — the only field OKF always requires. One of the five types above.
- `title`, `description`, `resource` — the human name, one sentence, and the issue URL.
- `tags` — a list; for a task, `task`, its `status:*` and any `feature:*` label.
- `generated` — `{by: process:okf_export, at: <ISO 8601>}`, since every file is machine
  written. No `verified` events, so the whole bundle sits in OKF's unverified tier.
- `status` — the OKF lifecycle field, not the task's status. It is `deprecated` only for
  a task whose issue was closed as not planned.

Task status needs a field of its own, because OKF's `status` means something else. It
goes in extension keys, which the spec reserves for producers:

- `x-gtp-status` — `none`, `in-progress`, `in-review`, `done` or `blocked`.
- `x-gtp-claimed-by` — the assignee's login.
- `x-gtp-note` — why a task is blocked or was released. It is the newest `note:`
  comment on the issue, which is what `set_status.sh` writes; a `## Note` section in
  the issue body is used when there is no such comment.

## Edges

Edges are ordinary Markdown links to another concept's file, written from the bundle
root, written as `[Task 2 — Project skeleton](/tasks/2.md)`. OKF links are untyped, so the
relationship is carried by the heading they sit under: `## Depends on`, `## Blocks`,
`## Sub-tasks`, `## Part of`, `## Pull requests`, `## Changed files`, `## Completes`,
`## Working on`, `## Changed by`. A broken link is tolerated by the spec and only
warned about by the validator.

## Generating and checking it

```bash
python3 scripts/okf_export.py --repo <owner>/<name> --out knowledge
python3 scripts/okf_validate.py knowledge --strict
```

The exporter also takes `--issues` and `--pr-files` JSON files instead of `--repo`, which
is how the unit tests run it offline. It writes only what changed and deletes the
Markdown of concepts that no longer exist. The validator checks structure, never truth:
errors for a missing `type`, unparseable frontmatter, a bad timestamp, a wrong lifecycle
value or a misordered `log.md`; warnings for a missing title or description and for links
that point at nothing.

[^okf-spec]: Open Knowledge Format, version 0.3.
