"""Put the scripts on the path and give the tests a fixture graph."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

FIXED_TIME = "2027-01-02T12:00:00Z"


def issue(number: int, title: str, labels: list[str], **overrides) -> dict:
    base = {
        "number": number,
        "title": title,
        "body": f"## Description\n\n{title} does a thing.\n",
        "state": "OPEN",
        "stateReason": None,
        "labels": [{"name": name} for name in labels],
        "assignees": [],
        "url": f"https://example.test/{number}",
        "updatedAt": "2027-01-01T10:00:00Z",
        "parent": None,
        "blockedBy": {"nodes": []},
        "blocking": {"nodes": []},
        "closedByPullRequestsReferences": [],
        "comments": [],
    }
    base.update(overrides)
    return base


@pytest.fixture
def graph() -> list[dict]:
    """A feature, two tasks, and a bug report that must stay out."""
    return [
        issue(100, "Foundation", ["feature"]),
        issue(
            101,
            "Project skeleton",
            ["task", "status:done"],
            state="CLOSED",
            stateReason="COMPLETED",
            assignees=[{"login": "alice"}],
            parent={"number": 100},
            blocking={"nodes": [{"number": 102}]},
            closedByPullRequestsReferences=[
                {"number": 500, "url": "https://example.test/pull/500"}
            ],
        ),
        issue(
            102,
            "Second task",
            ["task", "status:blocked"],
            parent={"number": 100},
            blockedBy={"nodes": [{"number": 101}]},
            comments=[
                {"body": "note: older reason", "createdAt": "2027-01-02T08:00:00Z"},
                {"body": "chatter", "createdAt": "2027-01-02T08:15:00Z"},
                {"body": "note: waiting on the skeleton", "createdAt": "2027-01-02T08:30:00Z"},
            ],
        ),
        issue(103, "An ordinary bug report", ["bug"]),
    ]


@pytest.fixture
def pr_files() -> dict[int, list[str]]:
    return {500: ["src/__init__.py", "src/init.py", "README.md"]}


@pytest.fixture
def bundle(tmp_path: Path, graph, pr_files) -> Path:
    import okf_export

    out = tmp_path / "knowledge"
    okf_export.write_bundle(out, okf_export.build(graph, pr_files), FIXED_TIME)
    return out


@pytest.fixture
def issues_file(tmp_path: Path, graph) -> Path:
    path = tmp_path / "issues.json"
    path.write_text(json.dumps(graph), encoding="utf-8")
    return path
