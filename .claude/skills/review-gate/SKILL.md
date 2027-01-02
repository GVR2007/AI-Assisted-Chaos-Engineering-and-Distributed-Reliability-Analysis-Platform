---
name: review-gate
description: Use before merging any pull request that completes a task. Runs the mechanical checks, dispatches review agents in parallel, writes a single report to the pull request, and merges only when that report is clean.
---

# Review gate

Nothing merges into the default branch until this has run and passed.

A green CI run says the tests that exist still pass. It does not say the
change does what the task asked, and that is the failure this repository has
already had twice: issues #6-#15 were defects in task 4 that its own green
suite did not see, and #18 was a divergence that appeared only when two
independently-green branches were put together. So the gate asks a different
question from CI -- **is this the change the task called for** -- and it asks
agents, because that question is a judgement.

## Rules

1. Never merge without a report. The report is the artefact; the merge is a
   consequence of it.
2. Never merge on a `BLOCK`. Report it and stop.
3. On `WARN`, say what the warnings are and ask before merging. Do not decide
   for the person.
4. Never edit a test, a gate threshold or an acceptance criterion to make the
   gate pass. If the gate is wrong, fix the gate in its own pull request.
5. The agents' findings are advice. A finding you judge wrong is still
   reported, with your reason, not deleted.
6. One pull request at a time. Merging moves the base under every other open
   one, and a batch merge hides which merge broke what.

## 1. Mechanical checks

```bash
python3 scripts/review_gate.py <pr> --json
```

Facts, not judgement: the pull request is open, not a draft and not
conflicting; every check has finished and passed; it closes exactly one issue
labelled `task`; that task is `status:in-review`; every dependency is
`status:done`; the diff is non-empty, touches a test, and adds nothing that
looks like a credential.

A `CRITICAL` here ends the run. Do not dispatch agents to review a pull
request that cannot merge anyway -- it wastes their time and buries the real
problem under style notes.

## 2. Agents, in parallel

Dispatch these in **one** message so they run together, each with a fresh
context. Give every one of them the pull request number, the task's
`## Description` and `## Acceptance` text, and the diff.

| Agent | The question it answers |
| --- | --- |
| `code-reviewer` | Is it correct, readable and maintainable? |
| `security-reviewer` | Does it introduce a vulnerability? |
| `silent-failure-hunter` | Does it swallow an error or fail quietly? |
| `pr-test-analyzer` | Do the tests prove the behaviour, or only run it? |
| language reviewer | `python-reviewer`, `typescript-reviewer`, `react-reviewer`, chosen by what the diff touches |

And one more, which is the point of the gate and has no ECC equivalent --
dispatch `general-purpose` with this brief:

> You are the **acceptance reviewer**. Here is a task's Description and
> Acceptance text, and the full diff of the pull request claiming to satisfy
> it. Decide one thing: does the diff actually do what the task asked?
>
> Report, with file and line evidence:
>
> 1. Each acceptance clause, and whether the diff satisfies it, partly
>    satisfies it, or does not.
> 2. Anything the diff does that the task did not ask for.
> 3. Anything the task asked for that the diff does not do.
> 4. Any place the implementation looks like it satisfies a clause but does
>    not -- a test that cannot fail, a check that is always true, a constant
>    that makes an assertion vacuous.
>
> Quote the code you are judging. Do not accept a claim in the pull request
> body as evidence; read the diff.

Point 4 is the one that matters most. A test that passes whatever the code
does is worse than no test, because it reports safety.

## 3. The report

Collect every finding and write **one** report. Severities are the
repository's own: `CRITICAL` blocks, `HIGH` warns, `MEDIUM` and `LOW` are
noted.

```markdown
## Review gate -- PR #<n>, task #<id>

**Verdict: PASS | WARN | BLOCK**

### Acceptance

| Clause | Met | Evidence |
| --- | --- | --- |

### Findings

| Severity | Area | Finding | Where |
| --- | --- | --- | --- |

### Mechanical checks

<the script's output>

### Not blocking, worth knowing
```

Post it with `gh pr comment <pr> --body-file <file>`, so the reasoning sits
with the pull request and not only in a chat nobody can find later.

Drop a finding only when it is **wrong**, and say in the report that you
dropped it and why. An agent that reports six real problems and one mistake
is working correctly; quietly deleting the mistake teaches nobody.

## 4. Merge

Only on `PASS`, or on a `WARN` the person has explicitly accepted.

```bash
gh pr merge <pr> --squash --delete-branch
```

The `Task status` workflow sets `status:done` from the merge. Never set that
label by hand -- a task is done when its code is on the default branch, not
when the gate liked it.

## 5. After the merge

```bash
gh pr checks <pr>                     # the merge commit's own run
gh issue view <task> --json labels    # the workflow really did move it
```

Then, because the base has moved under every other open pull request:

```bash
gh pr list --state open --json number,mergeable
```

Anything now `CONFLICTING` is this merge's doing. Say so, and name it, before
going on to the next one. The run is not finished until this is checked: a
merge that silently breaks three other branches is a worse outcome than the
one it fixed.
