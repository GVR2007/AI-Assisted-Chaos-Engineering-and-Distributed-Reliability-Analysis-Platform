#!/usr/bin/env python3
"""The mechanical half of the review gate: what a machine can decide alone.

    python3 scripts/review_gate.py 27
    python3 scripts/review_gate.py 27 --json

Exit 0 when nothing blocks a merge, 1 when something does, 2 on bad usage.

This runs before any agent does, because an agent's judgement is expensive
and most of what stops a merge is not a judgement at all: a red check, a
conflict, a task whose dependencies are not finished, a pull request that
closes no task. Those are facts, and facts should not be argued about by a
language model.

What it deliberately does **not** decide is whether the code does what the
task asked. That is the part the agents exist for, and a script that claimed
to answer it would be the most dangerous thing in this file -- a green gate
that checked nothing anyone cares about.

Severities follow the repository's code-review rule: CRITICAL blocks a merge,
HIGH warns, MEDIUM and LOW are reported and do not block.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass, asdict
from typing import Any

CRITICAL = "CRITICAL"
HIGH = "HIGH"
MEDIUM = "MEDIUM"
LOW = "LOW"
BLOCKING = (CRITICAL,)

TASK_LABEL = "task"
STATUS_PREFIX = "status:"
REQUIRED_TASK_STATUS = "in-review"
DONE_STATUS = "done"

# A test file by any of the conventions this repository actually uses.
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__)/|(^|/)test_[^/]+\.py$|\.(test|spec)\.[tj]sx?$")

# Added lines that look like a credential. Deliberately noisy: a false
# positive costs a glance, a missed key costs a rotation.
SECRET_PATTERNS = (
    re.compile(
        r"""(?i)[\w.-]*?(api[_-]?key|secret|passwd|password|token)\s*[:=]\s*['"][^'"]{8,}['"]"""
    ),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)\bAKIA[0-9A-Z]{16}\b"),
)

# Values that announce they are not real. A credential scanner that cannot
# tell a fixture from a key flags the security tests hardest -- this gate's
# first run raised a CRITICAL on `secret = "not-a-real-credential-0a1b2c"`,
# which lives inside a test proving credentials do *not* reach the graph.
# A gate that cries wolf on the tests written to prevent leaks is a gate
# people learn to wave through.
#
# Deliberately narrow: only a value that says so in its own text. A real key
# never reads "placeholder", and a leaked one will not be excused by this.
# The high-entropy patterns above (private keys, gh*_ tokens, AKIA) are NOT
# excused, whatever they are called, because those shapes are never a
# plausible fixture.
OBVIOUSLY_NOT_A_SECRET = re.compile(
    r"(?i)(not[-_]a[-_]real|placeholder|example|dummy|fake|redacted"
    r"|replace[-_]?me|change[-_]?me|your[-_]|xxx+|\bTODO\b)"
)
#: The keyword rule, which a self-describing placeholder may excuse.
KEYWORD_PATTERN = SECRET_PATTERNS[0]
#: The shapes it may not: these are never a plausible fixture.
UNEXCUSABLE_PATTERNS = SECRET_PATTERNS[1:]

EXIT_OK = 0
EXIT_BLOCKED = 1
EXIT_USAGE = 2


class GateError(RuntimeError):
    """Something that stops the gate from reaching a verdict at all."""


@dataclass(frozen=True)
class Finding:
    severity: str
    check: str
    detail: str

    def __str__(self) -> str:
        return f"{self.severity:<8} {self.check}: {self.detail}"


def gh_json(args: list[str]) -> Any:
    done = subprocess.run(["gh", *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise GateError(f"gh {' '.join(args[:3])} failed: {done.stderr.strip()}")
    return json.loads(done.stdout or "null")


def gh_text(args: list[str]) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise GateError(f"gh {' '.join(args[:3])} failed: {done.stderr.strip()}")
    return done.stdout


def status_of(issue: dict[str, Any]) -> str:
    for label in issue.get("labels") or []:
        if label["name"].startswith(STATUS_PREFIX):
            return label["name"][len(STATUS_PREFIX):]
    return "none"


def label_names(issue: dict[str, Any]) -> set[str]:
    return {label["name"] for label in issue.get("labels") or []}


# --------------------------------------------------------------------------
# The checks
# --------------------------------------------------------------------------


def check_pull_request(pr: dict[str, Any]) -> list[Finding]:
    findings: list[Finding] = []

    if pr.get("state") != "OPEN":
        findings.append(
            Finding(CRITICAL, "pr-open", f"pull request is {pr.get('state')}, not OPEN")
        )

    mergeable = pr.get("mergeable")
    if mergeable == "CONFLICTING":
        findings.append(Finding(CRITICAL, "mergeable", "the branch conflicts with its base"))
    elif mergeable != "MERGEABLE":
        findings.append(
            Finding(HIGH, "mergeable", f"GitHub reports mergeable={mergeable!r}")
        )

    if pr.get("isDraft"):
        findings.append(Finding(CRITICAL, "draft", "pull request is still a draft"))

    rollup = pr.get("statusCheckRollup") or []
    finished = [c for c in rollup if c.get("conclusion")]
    failed = [c for c in finished if c["conclusion"] not in ("SUCCESS", "NEUTRAL", "SKIPPED")]
    running = [c for c in rollup if not c.get("conclusion")]
    if failed:
        names = ", ".join(sorted({c.get("name", "?") for c in failed}))
        findings.append(Finding(CRITICAL, "checks", f"failing: {names}"))
    if running:
        names = ", ".join(sorted({c.get("name", "?") for c in running}))
        findings.append(Finding(HIGH, "checks", f"still running: {names}"))
    if not rollup:
        findings.append(Finding(HIGH, "checks", "no status checks ran at all"))

    return findings


def check_task(pr: dict[str, Any], issues: list[dict[str, Any]]) -> tuple[list[Finding], dict | None]:
    """The pull request must complete exactly one task, and that task must be
    in review with every dependency finished."""
    findings: list[Finding] = []
    references = pr.get("closingIssuesReferences") or []

    if not references:
        detail = "closes no issue, so merging it would finish no task"
        if pr.get("baseRefName") and pr.get("baseRefName") != "main":
            detail += (
                f"; its base is {pr['baseRefName']!r}, and GitHub only records a"
                " closing reference against the default branch"
            )
        findings.append(Finding(CRITICAL, "closes-a-task", detail))
        return findings, None

    by_number = {i["number"]: i for i in issues}
    tasks = [
        by_number[r["number"]]
        for r in references
        if r["number"] in by_number and TASK_LABEL in label_names(by_number[r["number"]])
    ]

    if not tasks:
        findings.append(
            Finding(
                CRITICAL,
                "closes-a-task",
                f"closes {[r['number'] for r in references]}, none labelled {TASK_LABEL!r}",
            )
        )
        return findings, None
    if len(tasks) > 1:
        findings.append(
            Finding(
                HIGH,
                "closes-a-task",
                f"closes {len(tasks)} tasks at once: {[t['number'] for t in tasks]}",
            )
        )

    task = tasks[0]
    status = status_of(task)
    if status != REQUIRED_TASK_STATUS:
        findings.append(
            Finding(
                HIGH,
                "task-status",
                f"#{task['number']} is status:{status}, expected status:{REQUIRED_TASK_STATUS}",
            )
        )

    for node in (task.get("blockedBy") or {}).get("nodes", []):
        dependency = by_number.get(node["number"])
        if dependency is None:
            continue
        if status_of(dependency) != DONE_STATUS:
            findings.append(
                Finding(
                    CRITICAL,
                    "dependencies",
                    f"#{task['number']} depends on #{dependency['number']}"
                    f" ({dependency['title']}), which is status:{status_of(dependency)}",
                )
            )

    if not (task.get("body") or "").strip():
        findings.append(Finding(HIGH, "acceptance", f"#{task['number']} has an empty body"))
    elif "## Acceptance" not in task["body"]:
        findings.append(
            Finding(
                MEDIUM,
                "acceptance",
                f"#{task['number']} has no '## Acceptance' section to check the code against",
            )
        )

    return findings, task


def check_diff(files: list[dict[str, Any]], diff: str) -> list[Finding]:
    findings: list[Finding] = []
    paths = [f["path"] for f in files]

    if not paths:
        findings.append(Finding(CRITICAL, "diff", "the pull request changes no file"))
        return findings

    if not any(TEST_PATH.search(path) for path in paths):
        findings.append(
            Finding(
                HIGH,
                "tests",
                "no test file is touched; new behaviour with no test is how a"
                " regression gets in unnoticed",
            )
        )

    added = [
        line[1:]
        for line in diff.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    for line in added:
        findings.extend(_secret_findings(line))

    return findings


def _secret_findings(line: str) -> list[Finding]:
    """What one added line says about itself.

    The unexcusable shapes are judged first and on their own. Checking the
    generic keyword rule first let `token = "ghp_..."  # placeholder` be
    waved through as a fixture before the gh-token rule was ever reached.
    """
    if any(pattern.search(line) for pattern in UNEXCUSABLE_PATTERNS):
        return [
            Finding(
                CRITICAL,
                "secrets",
                f"an added line looks like a credential: {line.strip()[:80]}",
            )
        ]
    if not KEYWORD_PATTERN.search(line):
        return []
    if OBVIOUSLY_NOT_A_SECRET.search(line):
        return [
            Finding(
                LOW,
                "secrets",
                "a line names a credential but its value says it is not one;"
                f" read it anyway: {line.strip()[:80]}",
            )
        ]
    return [
        Finding(
            CRITICAL,
            "secrets",
            f"an added line looks like a credential: {line.strip()[:80]}",
        )
    ]

    return findings


def check_description(pr: dict[str, Any]) -> list[Finding]:
    body = (pr.get("body") or "").lower()
    if len(body.strip()) < 80:
        return [Finding(MEDIUM, "description", "the pull request body is nearly empty")]
    if not any(word in body for word in ("test", "verified", "coverage")):
        return [
            Finding(MEDIUM, "description", "the body never says how the change was tested")
        ]
    return []


# --------------------------------------------------------------------------


def run(pr_number: int) -> tuple[list[Finding], dict | None, dict[str, Any]]:
    pr = gh_json(
        [
            "pr", "view", str(pr_number), "--json",
            "number,title,body,state,isDraft,mergeable,baseRefName,headRefName,"
            "statusCheckRollup,closingIssuesReferences,files",
        ]
    )
    if pr is None:
        raise GateError(f"no pull request #{pr_number}")

    issues = gh_json(
        [
            "issue", "list", "--state", "all", "--limit", "300",
            "--json", "number,title,body,labels,blockedBy",
        ]
    ) or []

    diff = gh_text(["pr", "diff", str(pr_number)])

    findings = (
        check_pull_request(pr)
        + check_diff(pr.get("files") or [], diff)
        + check_description(pr)
    )
    task_findings, task = check_task(pr, issues)
    findings += task_findings
    return findings, task, pr


def verdict(findings: list[Finding]) -> str:
    if any(f.severity in BLOCKING for f in findings):
        return "BLOCK"
    if any(f.severity == HIGH for f in findings):
        return "WARN"
    return "PASS"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", type=int, help="pull request number")
    parser.add_argument("--json", action="store_true", dest="as_json")
    arguments = parser.parse_args(argv)

    try:
        findings, task, pr = run(arguments.pr)
    except GateError as failure:
        print(f"review_gate: {failure}", file=sys.stderr)
        return EXIT_BLOCKED

    decision = verdict(findings)

    if arguments.as_json:
        print(
            json.dumps(
                {
                    "pr": arguments.pr,
                    "title": pr.get("title"),
                    "task": None if task is None else {
                        "number": task["number"],
                        "title": task["title"],
                        "acceptance": _acceptance(task.get("body") or ""),
                    },
                    "verdict": decision,
                    "findings": [asdict(f) for f in findings],
                    "files": [f["path"] for f in pr.get("files") or []],
                },
                indent=2,
            )
        )
    else:
        print(f"pull request #{arguments.pr}: {pr.get('title')}")
        if task:
            print(f"completes task #{task['number']}: {task['title']}")
        print()
        for finding in sorted(findings, key=lambda f: [CRITICAL, HIGH, MEDIUM, LOW].index(f.severity)):
            print(f"  {finding}")
        if not findings:
            print("  no mechanical finding")
        print()
        print(f"verdict: {decision}")

    return EXIT_BLOCKED if decision == "BLOCK" else EXIT_OK


def _acceptance(body: str) -> str:
    match = re.search(
        r"^##\s+Acceptance\s*$(?P<text>.*?)(?=^##\s|\Z)", body, re.MULTILINE | re.DOTALL
    )
    return match.group("text").strip() if match else ""


if __name__ == "__main__":
    raise SystemExit(main())
