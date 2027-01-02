---
type: Reference
title: "Project files"
description: "What each script, workflow and issue template in the pipeline must do, for a repository that does not have them yet."
tags:
  - setup
generated:
  by: claude-code/opus-5
  at: "2027-01-02"
---

# Project files

Copy these from a repository that already runs the pipeline. If you have to write them
again, this is the contract each one has to meet. Nothing here needs a secret: the
workflows run on the automatic `GITHUB_TOKEN`.

## `scripts/set_status.sh`

`scripts/set_status.sh <issue> <status> [note]`. Rejects anything but `none`,
`in-progress`, `in-review`, `done` and `blocked` with exit 2. Adds `status:<status>` and
removes every other `status:*` label the issue carries, in one `gh issue edit` call, so
the issue is never briefly in two states. With a note, adds a comment `note: <text>`.

## `scripts/bootstrap_labels.sh`

Creates `task`, `feature` and the five `status:*` labels with `gh label create --force`,
so running it again updates rather than fails.

## `scripts/okf_export.py`

Reads `gh issue list --state all --json ...` plus `gh pr view --json files`, and writes
`knowledge/` as OKF v0.3. Pure rendering: it never writes to GitHub. Takes `--repo`, or
`--issues`/`--pr-files` JSON files for offline runs, `--out` and `--generated-at`.
See [the bundle reference](okf-bundle.md).

Three things it must keep doing:

- Export only the issues labelled `task` or `feature`, so an unrelated issue cannot
  turn into a task concept with no description.
- Take each concept's `generated.at` from the newest `updatedAt` behind it, not from
  the clock, so an export that changes nothing writes nothing and commits nothing.
  `--generated-at` overrides it for repeatable test output.
- Refuse an `--out` directory that holds Markdown but no `okf_version` in its
  `index.md`. It deletes every `.md` it did not generate, so pointing it at the
  repository root would otherwise wipe the checkout.

## `scripts/okf_validate.py`

Checks a bundle against OKF v0.3 and exits 0 pass, 1 errors, 2 bad arguments, with
`--strict` and `--json`. Needs PyYAML.

## `.github/workflows/task-status.yml`

On `pull_request: [closed]`, reads `closingIssuesReferences` and calls `set_status.sh`
for each linked task: `done` when the pull request merged, `blocked` with a note when it
did not. Permissions: `issues: write`, `pull-requests: read`, `contents: read`.

## `.github/workflows/okf-export.yml`

On issue events, pull request close, a daily schedule and `workflow_dispatch`:
regenerates the bundle, validates it with `--strict`, and commits `knowledge/` to the
default branch when it changed. Needs `contents: write` and a `concurrency` group, so two
events cannot race each other's commit.

## `.github/workflows/tests.yml`

Runs the unit tests for both Python scripts on every pull request and fails under 80%
coverage.

## `.github/ISSUE_TEMPLATE/task.yml` and `feature.yml`

Issue forms. The task form applies `task` and `status:none` and asks for Description,
Acceptance and Depends on — those headings are what the exporter reads, so they must not
be renamed. The feature form applies `feature`.
