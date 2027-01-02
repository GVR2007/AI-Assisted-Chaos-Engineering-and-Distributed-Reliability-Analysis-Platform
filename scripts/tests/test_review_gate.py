"""The gate decides what merges, so its mistakes are expensive both ways.

A gate that blocks a good change is noticed immediately and fixed. A gate
that passes a bad one is not noticed at all -- it reports safety, which is
the same failure mode the gate exists to catch in the code it reviews. So
most of these tests are about what must still block.
"""

from __future__ import annotations

import json

import pytest

import review_gate
from review_gate import CRITICAL, HIGH, MEDIUM, Finding


def severities(findings: list[Finding]) -> set[str]:
    return {f.severity for f in findings}


def checks(findings: list[Finding]) -> set[str]:
    return {f.check for f in findings}


def pull_request(**overrides) -> dict:
    base = {
        "number": 1,
        "title": "[Task 6] Something",
        "body": "A thorough description of the change and how it was tested, "
                "with enough words in it to clear the length check comfortably.",
        "state": "OPEN",
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "baseRefName": "main",
        "statusCheckRollup": [{"name": "tests", "conclusion": "SUCCESS"}],
        "closingIssuesReferences": [{"number": 47}],
        "files": [{"path": "src/thing.py"}, {"path": "tests/test_thing.py"}],
    }
    base.update(overrides)
    return base


def task(**overrides) -> dict:
    base = {
        "number": 47,
        "title": "Task 6: Toxiproxy data path",
        "body": "## Description\n\nDo the thing.\n\n## Acceptance\n\nThe thing is done.\n",
        "labels": [{"name": "task"}, {"name": "status:in-review"}],
        "blockedBy": {"nodes": []},
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------
# The pull request itself
# --------------------------------------------------------------------------


def test_a_clean_pull_request_has_nothing_to_say() -> None:
    assert review_gate.check_pull_request(pull_request()) == []


def test_a_conflicting_branch_blocks() -> None:
    findings = review_gate.check_pull_request(pull_request(mergeable="CONFLICTING"))

    assert CRITICAL in severities(findings)
    assert "mergeable" in checks(findings)


def test_a_draft_blocks() -> None:
    assert CRITICAL in severities(review_gate.check_pull_request(pull_request(isDraft=True)))


def test_a_closed_pull_request_blocks() -> None:
    assert CRITICAL in severities(review_gate.check_pull_request(pull_request(state="MERGED")))


def test_a_failing_check_blocks() -> None:
    findings = review_gate.check_pull_request(
        pull_request(statusCheckRollup=[{"name": "tests", "conclusion": "FAILURE"}])
    )

    assert CRITICAL in severities(findings)
    assert any("tests" in f.detail for f in findings)


def test_a_check_still_running_warns_rather_than_passing() -> None:
    """Merging on a check that has not finished is merging on no check."""
    findings = review_gate.check_pull_request(
        pull_request(statusCheckRollup=[{"name": "tests", "conclusion": None}])
    )

    assert HIGH in severities(findings)


def test_no_checks_at_all_warns() -> None:
    assert HIGH in severities(
        review_gate.check_pull_request(pull_request(statusCheckRollup=[]))
    )


def test_a_skipped_check_is_not_a_failure() -> None:
    findings = review_gate.check_pull_request(
        pull_request(statusCheckRollup=[{"name": "optional", "conclusion": "SKIPPED"}])
    )

    assert findings == []


# --------------------------------------------------------------------------
# The task behind it
# --------------------------------------------------------------------------


def test_a_pull_request_closing_no_issue_blocks() -> None:
    findings, found = review_gate.check_task(
        pull_request(closingIssuesReferences=[]), [task()]
    )

    assert CRITICAL in severities(findings)
    assert found is None


def test_a_stacked_pull_request_is_told_why_it_closes_nothing() -> None:
    """The real case: PR #24 was based on task-11, not main.

    GitHub records a closing reference only against the default branch, so
    the body said `Closes #59` and the link was empty. Without naming the
    base, that reads as a missing line someone would try to add again.
    """
    findings, _ = review_gate.check_task(
        pull_request(closingIssuesReferences=[], baseRefName="task-11"), [task()]
    )

    assert any("task-11" in f.detail for f in findings)
    assert any("default branch" in f.detail for f in findings)


def test_closing_an_issue_that_is_not_a_task_blocks() -> None:
    """Issue #6 here is a bug report, not task 6.

    A pull request whose body says `Closes #6` because someone read a task
    number as an issue number would close an unrelated bug and finish no task.
    """
    bug = {"number": 6, "title": "A bug", "body": "", "labels": [{"name": "bug"}],
           "blockedBy": {"nodes": []}}
    findings, found = review_gate.check_task(
        pull_request(closingIssuesReferences=[{"number": 6}]), [bug]
    )

    assert CRITICAL in severities(findings)
    assert found is None


def test_an_unfinished_dependency_blocks() -> None:
    blocked = task(blockedBy={"nodes": [{"number": 48}]})
    dependency = {
        "number": 48, "title": "Task 7: Static topology ingestion", "body": "",
        "labels": [{"name": "task"}, {"name": "status:none"}], "blockedBy": {"nodes": []},
    }

    findings, _ = review_gate.check_task(pull_request(), [blocked, dependency])

    assert CRITICAL in severities(findings)
    assert any("#48" in f.detail for f in findings)


def test_a_finished_dependency_does_not_block() -> None:
    blocked = task(blockedBy={"nodes": [{"number": 48}]})
    dependency = {
        "number": 48, "title": "done one", "body": "",
        "labels": [{"name": "task"}, {"name": "status:done"}], "blockedBy": {"nodes": []},
    }

    findings, _ = review_gate.check_task(pull_request(), [blocked, dependency])

    assert findings == []


def test_a_task_not_in_review_warns() -> None:
    findings, _ = review_gate.check_task(
        pull_request(), [task(labels=[{"name": "task"}, {"name": "status:none"}])]
    )

    assert HIGH in severities(findings)


def test_closing_several_tasks_at_once_warns() -> None:
    second = task(number=48, title="another")
    findings, _ = review_gate.check_task(
        pull_request(closingIssuesReferences=[{"number": 47}, {"number": 48}]),
        [task(), second],
    )

    assert HIGH in severities(findings)


def test_a_task_with_no_acceptance_section_is_noted() -> None:
    """There is then nothing for the acceptance reviewer to check against."""
    findings, _ = review_gate.check_task(
        pull_request(), [task(body="## Description\n\nJust this.\n")]
    )

    assert MEDIUM in severities(findings)


# --------------------------------------------------------------------------
# The diff
# --------------------------------------------------------------------------


def test_an_empty_diff_blocks() -> None:
    assert CRITICAL in severities(review_gate.check_diff([], ""))


def test_a_change_with_no_test_warns() -> None:
    findings = review_gate.check_diff([{"path": "src/thing.py"}], "+x = 1")

    assert HIGH in severities(findings)
    assert "tests" in checks(findings)


@pytest.mark.parametrize(
    "path",
    [
        "demo/tests/test_toxiproxy.py",
        "backend/tests/test_api.py",
        "frontend/src/hooks/useThing.test.ts",
        "frontend/src/__tests__/thing.spec.tsx",
    ],
)
def test_every_test_convention_in_this_repository_counts(path: str) -> None:
    findings = review_gate.check_diff([{"path": "src/a.py"}, {"path": path}], "")

    assert "tests" not in checks(findings)


@pytest.mark.parametrize(
    "line",
    [
        '+api_key = "sk-abcdefghijklmnop"',
        "+-----BEGIN RSA PRIVATE KEY-----",
        "+token = 'ghp_abcdefghijklmnopqrstuvwxyz0123'",
        '+password: "hunter2hunter2"',
    ],
)
def test_a_credential_in_an_added_line_blocks(line: str) -> None:
    findings = review_gate.check_diff([{"path": "src/a.py"}, {"path": "tests/t.py"}], line)

    assert CRITICAL in severities(findings)
    assert "secrets" in checks(findings)


def test_a_credential_only_on_a_removed_line_does_not_block() -> None:
    """Deleting a secret is the fix, not the offence."""
    findings = review_gate.check_diff(
        [{"path": "src/a.py"}, {"path": "tests/t.py"}], '-api_key = "sk-abcdefghijklmnop"'
    )

    assert "secrets" not in checks(findings)


def test_the_diff_header_is_not_read_as_an_added_line() -> None:
    findings = review_gate.check_diff(
        [{"path": "src/a.py"}, {"path": "tests/t.py"}],
        '+++ b/src/a.py\n+clean = 1',
    )

    assert "secrets" not in checks(findings)


# --------------------------------------------------------------------------
# The verdict
# --------------------------------------------------------------------------


def test_only_critical_blocks() -> None:
    assert review_gate.verdict([Finding(CRITICAL, "c", "d")]) == "BLOCK"
    assert review_gate.verdict([Finding(HIGH, "c", "d")]) == "WARN"
    assert review_gate.verdict([Finding(MEDIUM, "c", "d")]) == "PASS"
    assert review_gate.verdict([]) == "PASS"


def test_a_thin_description_is_noted() -> None:
    assert MEDIUM in severities(review_gate.check_description(pull_request(body="fix")))


def test_a_description_that_never_mentions_testing_is_noted() -> None:
    body = "This changes the widget so that it does the other thing instead. " * 3
    assert MEDIUM in severities(review_gate.check_description(pull_request(body=body)))


def test_a_finding_reads_as_one_line() -> None:
    assert str(Finding(CRITICAL, "checks", "failing: tests")) == "CRITICAL checks: failing: tests"


# --------------------------------------------------------------------------
# The whole run, with GitHub faked out
# --------------------------------------------------------------------------


def _fake_github(monkeypatch, pr: dict, issues: list[dict], diff: str = "") -> None:
    def gh_json(args: list[str]):
        return pr if args[0] == "pr" else issues

    monkeypatch.setattr(review_gate, "gh_json", gh_json)
    monkeypatch.setattr(review_gate, "gh_text", lambda args: diff)


def test_a_good_pull_request_passes_end_to_end(monkeypatch, capsys) -> None:
    # Arrange
    _fake_github(monkeypatch, pull_request(), [task()])

    # Act
    code = review_gate.main(["1"])
    printed = capsys.readouterr().out

    # Assert
    assert code == review_gate.EXIT_OK
    assert "verdict: PASS" in printed
    assert "completes task #47" in printed


def test_a_blocked_pull_request_exits_one(monkeypatch, capsys) -> None:
    # Arrange
    _fake_github(monkeypatch, pull_request(mergeable="CONFLICTING"), [task()])

    # Act
    code = review_gate.main(["1"])

    # Assert
    assert code == review_gate.EXIT_BLOCKED
    assert "verdict: BLOCK" in capsys.readouterr().out


def test_the_json_report_carries_the_acceptance_text(monkeypatch, capsys) -> None:
    """The agents are briefed from this, so an empty acceptance is a silent
    review of nothing."""
    # Arrange
    _fake_github(monkeypatch, pull_request(), [task()])

    # Act
    review_gate.main(["1", "--json"])
    report = json.loads(capsys.readouterr().out)

    # Assert
    assert report["verdict"] == "PASS"
    assert report["task"]["acceptance"] == "The thing is done."
    assert report["files"] == ["src/thing.py", "tests/test_thing.py"]


def test_a_missing_pull_request_is_reported_not_crashed(monkeypatch, capsys) -> None:
    monkeypatch.setattr(review_gate, "gh_json", lambda args: None)
    monkeypatch.setattr(review_gate, "gh_text", lambda args: "")

    assert review_gate.main(["404"]) == review_gate.EXIT_BLOCKED
    assert "no pull request" in capsys.readouterr().err


def test_a_gh_failure_is_reported_not_crashed(monkeypatch, capsys) -> None:
    def explode(args):
        raise review_gate.GateError("gh pr view failed: not authenticated")

    monkeypatch.setattr(review_gate, "gh_json", explode)

    assert review_gate.main(["1"]) == review_gate.EXIT_BLOCKED
    assert "not authenticated" in capsys.readouterr().err


def test_acceptance_text_is_extracted_or_empty() -> None:
    assert review_gate._acceptance("## Acceptance\n\nIt works.\n") == "It works."
    assert review_gate._acceptance("## Description\n\nNothing else.\n") == ""


# --------------------------------------------------------------------------
# Telling a fixture from a key. The gate's own first false positive: it
# raised a CRITICAL on a test that exists to prove credentials do not leak.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        '+secret = "not-a-real-credential-0a1b2c"',
        '+api_key = "placeholder-value-here"',
        '+password: "replace-me-with-a-real-one"',
        '+token = "example-token-do-not-use"',
        '+DEMO_REDIS_PASSWORD = "demo_redis_local_placeholder"',
    ],
)
def test_a_value_that_says_it_is_not_a_secret_does_not_block(line: str) -> None:
    """Reported, so a person still reads it -- but it does not stop a merge.

    A gate that flags the security tests hardest is one people wave through.
    """
    findings = review_gate.check_diff(
        [{"path": "src/a.py"}, {"path": "tests/t.py"}], line
    )

    assert CRITICAL not in severities(findings), findings
    assert any(f.check == "secrets" and f.severity == "LOW" for f in findings), findings


@pytest.mark.parametrize(
    "line",
    [
        '+api_key = "sk-liveKeyMaterial9876"',
        '+password = "hunter2hunter2hunter2"',
        '+DATABASE_TOKEN: "aVeryRealLookingValue123"',
    ],
)
def test_a_credential_that_does_not_excuse_itself_still_blocks(line: str) -> None:
    """The narrowing must not have opened the door it was guarding."""
    findings = review_gate.check_diff(
        [{"path": "src/a.py"}, {"path": "tests/t.py"}], line
    )

    assert CRITICAL in severities(findings), findings


@pytest.mark.parametrize(
    "line",
    [
        "+-----BEGIN RSA PRIVATE KEY-----  # example",
        '+token = "ghp_abcdefghijklmnopqrstuvwxyz0123"  # placeholder',
        '+aws = "AKIAIOSFODNN7EXAMPLE"',
    ],
)
def test_a_high_entropy_shape_is_never_excused(line: str) -> None:
    """Calling a private key an example does not make it one.

    These shapes are never a plausible fixture, so the placeholder
    allowance deliberately does not reach them -- note the last case
    contains the literal word EXAMPLE and still blocks.
    """
    findings = review_gate.check_diff(
        [{"path": "src/a.py"}, {"path": "tests/t.py"}], line
    )

    assert CRITICAL in severities(findings), findings
