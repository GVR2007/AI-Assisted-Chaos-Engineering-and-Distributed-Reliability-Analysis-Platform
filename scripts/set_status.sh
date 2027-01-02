#!/usr/bin/env bash
# set_status.sh <issue> <status> [note]
#
# Moves an issue to exactly one status:* label. The add and the removes go in
# a single `gh issue edit` call on purpose: done as two calls, the issue is
# briefly in two states or in none, and whatever reads it in that window --
# a person or the exporter -- sees a lie.
set -euo pipefail

STATUSES=(none in-progress in-review done blocked)

usage() {
  printf 'usage: %s <issue> <status> [note]\n  status: %s\n' \
    "$(basename "$0")" "${STATUSES[*]}" >&2
}

if [[ $# -lt 2 || $# -gt 3 ]]; then
  usage
  exit 2
fi

issue=$1
status=$2
note=${3-}

if [[ ! $issue =~ ^[0-9]+$ ]]; then
  printf 'not an issue number: %s\n' "$issue" >&2
  exit 2
fi

valid=false
for candidate in "${STATUSES[@]}"; do
  [[ $candidate == "$status" ]] && valid=true && break
done
if [[ $valid != true ]]; then
  printf 'unknown status: %s\n' "$status" >&2
  usage
  exit 2
fi

args=(--add-label "status:$status")
for candidate in "${STATUSES[@]}"; do
  [[ $candidate == "$status" ]] && continue
  args+=(--remove-label "status:$candidate")
done

# --remove-label on a label the issue does not carry is not an error, so one
# call can safely name all four of the others.
gh issue edit "$issue" "${args[@]}" >/dev/null

if [[ -n $note ]]; then
  gh issue comment "$issue" --body "note: $note" >/dev/null
fi

printf '#%s -> status:%s\n' "$issue" "$status"
