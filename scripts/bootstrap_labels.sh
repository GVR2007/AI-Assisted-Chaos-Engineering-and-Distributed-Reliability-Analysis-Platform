#!/usr/bin/env bash
# Create the labels the task pipeline needs. Safe to run again: --force
# updates an existing label instead of failing, so this is idempotent.
set -euo pipefail

create() {
  gh label create "$1" --color "$2" --description "$3" --force >/dev/null
  printf '  %s\n' "$1"
}

echo "labels:"
create task          "1d76db" "A unit of work tracked by the task pipeline"
create feature       "5319e7" "A group of tasks"
create "status:none"        "ededed" "Not started and unclaimed"
create "status:in-progress" "fbca04" "Claimed and being worked on"
create "status:in-review"   "0e8a16" "A pull request is open for it"
create "status:done"        "6f42c1" "Its pull request merged"
create "status:blocked"     "b60205" "Stopped, with a note saying why"
