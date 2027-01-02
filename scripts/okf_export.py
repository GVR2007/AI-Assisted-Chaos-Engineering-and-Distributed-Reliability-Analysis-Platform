#!/usr/bin/env python3
"""Render the GitHub issue graph into knowledge/ as an OKF v0.3 bundle.

The issues are the source of truth. This is a one-way mirror: nothing here
writes to GitHub, and nothing reads the bundle back, so a stale or broken
bundle can never corrupt the graph it came from.

    python3 scripts/okf_export.py --repo owner/name --out knowledge
    python3 scripts/okf_export.py --issues issues.json --pr-files prs.json --out out

Three behaviours are load-bearing rather than incidental:

- Only issues labelled ``task`` or ``feature`` are exported. A repository's
  ordinary bug reports share the issue numbering, and exporting one would
  put a task concept in the graph with no description behind it.
- A concept's ``generated.at`` comes from the newest ``updatedAt`` behind it,
  never from the clock. Taking the clock would rewrite every file on every
  run, so the export workflow would commit noise on a schedule and the
  history would say nothing.
- ``--out`` is refused unless it is empty, absent, or already a bundle. The
  writer deletes Markdown it did not generate, so pointing it at the
  repository root would otherwise wipe the checkout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

OKF_VERSION = "0.3"
GENERATED_BY = "process:okf_export"

TASK_LABEL = "task"
FEATURE_LABEL = "feature"
STATUS_PREFIX = "status:"
FEATURE_TAG_PREFIX = "feature:"
DEFAULT_STATUS = "none"

# A slug long enough to read, short enough that the longest name the bundle
# can produce stays well inside the 255-byte filename limit.
SLUG_LIMIT = 60
# Enough of a digest to separate paths that slug alike; it disambiguates, it
# is not a checksum.
PATH_DIGEST_LENGTH = 8

# index.md and log.md mean something to OKF, so no concept may take either.
RESERVED_NAMES = frozenset({"index", "log"})

ISSUE_FIELDS = (
    "number,title,body,state,stateReason,labels,assignees,url,updatedAt,"
    "parent,blockedBy,blocking,closedByPullRequestsReferences,comments"
)
ISSUE_LIMIT = 1000

NOTE_COMMENT = re.compile(r"^note:\s*(?P<text>.+)$", re.DOTALL)
# The issue forms prefix a title with "Task: " or "Feature: ", and migrated
# issues carry "Task <n>: " as well. A concept adds its own prefix, so
# without stripping these the bundle reads "Task 47 - Task 6: ...".
TITLE_PREFIX = re.compile(r"^\s*(?:task|feature)\s*\d*\s*[:\u2014-]\s*", re.IGNORECASE)
SECTION = re.compile(r"^##\s+(?P<heading>.+?)\s*$", re.MULTILINE)


class ExportError(RuntimeError):
    """Something the operator has to fix, reported without a traceback."""


# --------------------------------------------------------------------------
# Reading GitHub
# --------------------------------------------------------------------------


def _gh(arguments: list[str]) -> Any:
    try:
        finished = subprocess.run(
            ["gh", *arguments], capture_output=True, text=True, check=False
        )
    except FileNotFoundError as missing:
        raise ExportError("gh is not on the path") from missing
    if finished.returncode != 0:
        raise ExportError(f"gh {' '.join(arguments)} failed: {finished.stderr.strip()}")
    return json.loads(finished.stdout or "[]")


def load_issues(repo: str) -> list[dict[str, Any]]:
    return _gh(
        [
            "issue", "list", "--repo", repo, "--state", "all",
            "--limit", str(ISSUE_LIMIT), "--json", ISSUE_FIELDS,
        ]
    )


def load_pr_files(repo: str, numbers: list[int]) -> dict[int, list[str]]:
    """The paths each pull request touched, for the CHANGES edges."""
    files: dict[int, list[str]] = {}
    for number in sorted(numbers):
        try:
            payload = _gh(
                ["pr", "view", str(number), "--repo", repo, "--json", "files"]
            )
        except ExportError:
            # A pull request in another repository, or one that has been
            # deleted, is not a reason to abandon the whole export.
            continue
        files[number] = [entry["path"] for entry in payload.get("files", [])]
    return files


# --------------------------------------------------------------------------
# Shaping
# --------------------------------------------------------------------------


def slugify(text: str, limit: int = SLUG_LIMIT) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug[:limit].rstrip("-") or "untitled")


def file_concept_name(path: str) -> str:
    """``src/app.py`` becomes ``src-app-py-1a2b3c4d``.

    The digest is what keeps ``src/__init__.py`` and ``src/init.py`` apart:
    they slug identically, and a bundle that merged them would report one
    file changed where two were.
    """
    digest = hashlib.sha256(path.encode()).hexdigest()[:PATH_DIGEST_LENGTH]
    return f"{slugify(path)}-{digest}"


def clean_title(title: str) -> str:
    """Drop a leading ``Task:``/``Task 6:``/``Feature:`` from an issue title.

    Returns the title untouched if stripping would leave nothing, because a
    task genuinely called "Feature" should keep its name rather than lose it.
    """
    stripped = TITLE_PREFIX.sub("", title or "", count=1).strip()
    return stripped or (title or "").strip()


def label_names(issue: dict[str, Any]) -> list[str]:
    return [label["name"] for label in issue.get("labels") or []]


def status_of(issue: dict[str, Any]) -> str:
    for name in label_names(issue):
        if name.startswith(STATUS_PREFIX):
            return name[len(STATUS_PREFIX):]
    return DEFAULT_STATUS


def first_paragraph(body: str | None) -> str:
    """One sentence of description, taken from the Description section.

    Falls back to the first prose paragraph, because an issue opened before
    the template existed still deserves a description in the bundle.
    """
    text = body or ""
    match = re.search(
        r"^##\s+Description\s*$(?P<text>.*?)(?=^##\s|\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    candidate = match.group("text") if match else text
    for block in candidate.strip().split("\n\n"):
        cleaned = " ".join(block.split())
        if cleaned and not cleaned.startswith(("#", "|", "-", "*", ">")):
            return cleaned
    return ""


def body_section(body: str | None, heading: str) -> str:
    match = re.search(
        rf"^##\s+{re.escape(heading)}\s*$(?P<text>.*?)(?=^##\s|\Z)",
        body or "",
        re.MULTILINE | re.DOTALL,
    )
    return match.group("text").strip() if match else ""


def note_of(issue: dict[str, Any]) -> str:
    """The newest ``note:`` comment, or a ``## Note`` section if there is none.

    ``set_status.sh`` writes the comments, so the newest one is the current
    reason. The body section is the fallback for a note written by hand.
    """
    notes = [
        (comment.get("createdAt", ""), match.group("text").strip())
        for comment in issue.get("comments") or []
        if (match := NOTE_COMMENT.match((comment.get("body") or "").strip()))
    ]
    if notes:
        return max(notes)[1]
    return body_section(issue.get("body"), "Note")


def lifecycle_of(issue: dict[str, Any]) -> str:
    """OKF's own ``status``, which is not the task's status.

    Only an issue closed as not planned is deprecated. A closed-as-completed
    task is finished work, not withdrawn knowledge.
    """
    if issue.get("state") == "CLOSED" and issue.get("stateReason") == "NOT_PLANNED":
        return "deprecated"
    return "active"


@dataclass
class Concept:
    """One Markdown file in the bundle."""

    path: str
    type: str
    title: str
    description: str = ""
    resource: str = ""
    tags: list[str] = field(default_factory=list)
    lifecycle: str = "active"
    extensions: dict[str, str] = field(default_factory=dict)
    sections: list[tuple[str, list[str]]] = field(default_factory=list)
    updated_at: str = ""

    def render(self, generated_at: str) -> str:
        front: dict[str, Any] = {"type": self.type, "title": self.title}
        if self.description:
            front["description"] = self.description
        if self.resource:
            front["resource"] = self.resource
        if self.tags:
            front["tags"] = self.tags
        front["status"] = self.lifecycle
        front.update(self.extensions)
        front["generated"] = {"by": GENERATED_BY, "at": generated_at or self.updated_at}

        lines = ["---", *_yaml(front), "---", "", f"# {self.title}", ""]
        if self.description:
            lines += [self.description, ""]
        for heading, links in self.sections:
            if not links:
                continue
            lines += [f"## {heading}", ""]
            lines += [f"- {link}" for link in links]
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"


def _yaml(value: Any, indent: int = 0) -> list[str]:
    """Just enough YAML for this frontmatter, so the script needs no PyYAML.

    The exporter runs in the export workflow and in the tests; keeping it to
    the standard library means one less thing to install before a mirror can
    be rebuilt.
    """
    pad = "  " * indent
    lines: list[str] = []
    for key, item in value.items():
        if isinstance(item, dict):
            lines.append(f"{pad}{key}:")
            lines += _yaml(item, indent + 1)
        elif isinstance(item, list):
            lines.append(f"{pad}{key}:")
            lines += [f"{pad}  - {_scalar(entry)}" for entry in item]
        else:
            lines.append(f"{pad}{key}: {_scalar(item)}")
    return lines


def _scalar(value: Any) -> str:
    text = str(value)
    if text == "":
        return '""'
    if re.search(r"[:#\[\]{}&*!|>'\"%@`]|^\s|\s$", text) or text.lower() in {
        "true", "false", "null", "yes", "no", "on", "off",
    }:
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return text


def link(title: str, path: str) -> str:
    return f"[{title}](/{path}.md)"


def build(
    issues: list[dict[str, Any]], pr_files: dict[int, list[str]]
) -> list[Concept]:
    """Turn the issue graph into concepts, edges and all."""
    tasks = {
        issue["number"]: issue
        for issue in issues
        if TASK_LABEL in label_names(issue)
    }
    features = {
        issue["number"]: issue
        for issue in issues
        if FEATURE_LABEL in label_names(issue)
    }

    def task_link(number: int) -> str | None:
        issue = tasks.get(number)
        if issue is None:
            return None
        return link(f"Task {number} — {clean_title(issue['title'])}", f"tasks/{number}")

    def feature_path(number: int) -> str:
        return f"features/{number}-{slugify(clean_title(features[number]['title']))}"

    concepts: list[Concept] = []
    children: dict[int, list[int]] = defaultdict(list)
    people: dict[str, list[int]] = defaultdict(list)
    prs: dict[int, list[int]] = defaultdict(list)
    files_changed: dict[str, list[int]] = defaultdict(list)

    for number, issue in tasks.items():
        parent = issue.get("parent")
        if parent and parent.get("number") in features:
            children[parent["number"]].append(number)
        for login in (a["login"] for a in issue.get("assignees") or []):
            people[login].append(number)
        for reference in issue.get("closedByPullRequestsReferences") or []:
            prs[reference["number"]].append(number)

    for pr_number, task_numbers in prs.items():
        for path in pr_files.get(pr_number, []):
            for task_number in task_numbers:
                if task_number not in files_changed[path]:
                    files_changed[path].append(task_number)

    # Tasks
    for number, issue in sorted(tasks.items()):
        status = status_of(issue)
        assignees = [a["login"] for a in issue.get("assignees") or []]
        extensions: dict[str, str] = {"x-gtp-status": status}
        if assignees:
            extensions["x-gtp-claimed-by"] = assignees[0]
        note = note_of(issue)
        if note:
            extensions["x-gtp-note"] = note

        parent = issue.get("parent")
        sections: list[tuple[str, list[str]]] = [
            (
                "Part of",
                [
                    link(
                        clean_title(features[parent["number"]]["title"]),
                        feature_path(parent["number"]),
                    )
                ]
                if parent and parent.get("number") in features
                else [],
            ),
            (
                "Depends on",
                [
                    text
                    for node in (issue.get("blockedBy") or {}).get("nodes") or []
                    if (text := task_link(node["number"]))
                ],
            ),
            (
                "Blocks",
                [
                    text
                    for node in (issue.get("blocking") or {}).get("nodes") or []
                    if (text := task_link(node["number"]))
                ],
            ),
            (
                "Pull requests",
                [
                    link(f"Pull request #{r['number']}", f"prs/{r['number']}")
                    for r in issue.get("closedByPullRequestsReferences") or []
                ],
            ),
            (
                "Working on",
                [link(login, f"people/{login}") for login in assignees],
            ),
            (
                "Changed files",
                sorted(
                    link(path, f"files/{file_concept_name(path)}")
                    for path, owners in files_changed.items()
                    if number in owners
                ),
            ),
        ]

        tags = [TASK_LABEL, f"{STATUS_PREFIX}{status}"]
        tags += [n for n in label_names(issue) if n.startswith(FEATURE_TAG_PREFIX)]
        concepts.append(
            Concept(
                path=f"tasks/{number}",
                type="Task",
                title=f"Task {number} — {clean_title(issue['title'])}",
                description=first_paragraph(issue.get("body")),
                resource=issue.get("url", ""),
                tags=tags,
                lifecycle=lifecycle_of(issue),
                extensions=extensions,
                sections=sections,
                updated_at=issue.get("updatedAt", ""),
            )
        )

    # Features
    for number, issue in sorted(features.items()):
        concepts.append(
            Concept(
                path=feature_path(number),
                type="Feature",
                title=clean_title(issue["title"]),
                description=first_paragraph(issue.get("body")),
                resource=issue.get("url", ""),
                tags=[FEATURE_LABEL],
                lifecycle=lifecycle_of(issue),
                sections=[
                    (
                        "Sub-tasks",
                        [t for n in sorted(children[number]) if (t := task_link(n))],
                    )
                ],
                updated_at=issue.get("updatedAt", ""),
            )
        )

    # People
    for login, owned in sorted(people.items()):
        concepts.append(
            Concept(
                path=f"people/{login}",
                type="Person",
                title=login,
                description=f"Assigned to {len(owned)} task(s).",
                resource=f"https://github.com/{login}",
                sections=[
                    ("Working on", [t for n in sorted(owned) if (t := task_link(n))])
                ],
                updated_at=max(
                    (tasks[n].get("updatedAt", "") for n in owned), default=""
                ),
            )
        )

    # Pull requests
    for pr_number, completed in sorted(prs.items()):
        paths = pr_files.get(pr_number, [])
        concepts.append(
            Concept(
                path=f"prs/{pr_number}",
                type="Pull Request",
                title=f"Pull request #{pr_number}",
                description=f"Completes {len(completed)} task(s), {len(paths)} file(s) changed.",
                sections=[
                    (
                        "Completes",
                        [t for n in sorted(completed) if (t := task_link(n))],
                    ),
                    (
                        "Changed files",
                        [
                            link(p, f"files/{file_concept_name(p)}")
                            for p in sorted(paths)
                        ],
                    ),
                ],
                updated_at=max(
                    (tasks[n].get("updatedAt", "") for n in completed), default=""
                ),
            )
        )

    # Files
    for path, owners in sorted(files_changed.items()):
        concepts.append(
            Concept(
                path=f"files/{file_concept_name(path)}",
                type="File",
                title=path,
                description=f"Changed by {len(owners)} task(s).",
                sections=[
                    ("Changed by", [t for n in sorted(owners) if (t := task_link(n))])
                ],
                updated_at=max(
                    (tasks[n].get("updatedAt", "") for n in owners), default=""
                ),
            )
        )

    return concepts


def render_index(concepts: list[Concept], generated_at: str) -> str:
    tasks = [c for c in concepts if c.type == "Task"]
    by_status: dict[str, list[Concept]] = defaultdict(list)
    for concept in tasks:
        by_status[concept.extensions.get("x-gtp-status", DEFAULT_STATUS)].append(concept)

    front = {
        "okf_version": OKF_VERSION,
        "type": "Index",
        "title": "Task graph",
        "description": "A generated mirror of the repository's task and feature issues.",
        "generated": {"by": GENERATED_BY, "at": generated_at},
    }
    lines = ["---", *_yaml(front), "---", "", "# Task graph", ""]
    lines += [
        "Generated from the issues by `scripts/okf_export.py`. The issues are the",
        "source of truth; nothing reads this bundle back, so editing it by hand",
        "changes nothing but this text.",
        "",
        "## Tasks by status",
        "",
    ]
    for status in ("none", "in-progress", "in-review", "blocked", "done"):
        owned = by_status.get(status, [])
        lines.append(f"### {status} ({len(owned)})")
        lines.append("")
        lines += [f"- {link(c.title, c.path)}" for c in owned] or ["- none"]
        lines.append("")
    lines += ["## Folders", ""]
    folders = sorted({c.path.split("/")[0] for c in concepts})
    lines += [f"- [{name}](/{name}/index.md)" for name in folders]
    return "\n".join(lines).rstrip() + "\n"


def render_folder_index(folder: str, concepts: list[Concept]) -> str:
    front = {
        "type": "Index",
        "title": folder,
        "description": f"Every concept in {folder}/.",
    }
    lines = ["---", *_yaml(front), "---", "", f"# {folder}", ""]
    lines += [f"- {link(c.title, c.path)}" for c in sorted(concepts, key=lambda c: c.path)]
    return "\n".join(lines).rstrip() + "\n"


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------


def check_out_directory(out: Path) -> None:
    """Refuse a directory that holds Markdown which is not a bundle.

    The writer deletes every ``.md`` it did not generate, so without this an
    ``--out .`` would delete the repository's documentation.
    """
    if not out.exists():
        return
    if not out.is_dir():
        raise ExportError(f"{out} is not a directory")
    markdown = list(out.rglob("*.md"))
    if not markdown:
        return
    index = out / "index.md"
    if index.exists() and "okf_version" in index.read_text(encoding="utf-8"):
        return
    raise ExportError(
        f"{out} holds Markdown but no okf_version in index.md;"
        " refusing to treat it as a bundle"
    )


def write_bundle(out: Path, concepts: list[Concept], generated_at: str | None) -> int:
    check_out_directory(out)

    rendered: dict[Path, str] = {}
    for concept in concepts:
        name = concept.path.split("/")[-1]
        if name in RESERVED_NAMES:
            raise ExportError(f"{concept.path} would take the reserved name {name}.md")
        stamp = generated_at or concept.updated_at
        rendered[out / f"{concept.path}.md"] = concept.render(stamp)

    newest = max((c.updated_at for c in concepts), default="")
    rendered[out / "index.md"] = render_index(concepts, generated_at or newest)

    by_folder: dict[str, list[Concept]] = defaultdict(list)
    for concept in concepts:
        by_folder[concept.path.split("/")[0]].append(concept)
    for folder, owned in by_folder.items():
        rendered[out / folder / "index.md"] = render_folder_index(folder, owned)

    changed = 0
    for path, text in rendered.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_text(encoding="utf-8") == text:
            continue
        path.write_text(text, encoding="utf-8")
        changed += 1

    for existing in out.rglob("*.md"):
        if existing not in rendered:
            existing.unlink()
            changed += 1
    for folder in sorted(out.rglob("*"), reverse=True):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    return changed


# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", help="owner/name; reads the live issues")
    parser.add_argument("--issues", type=Path, help="issue JSON, for offline runs")
    parser.add_argument("--pr-files", type=Path, help='{"<pr>": ["path", ...]}')
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--generated-at",
        help="fix every generated.at, for repeatable test output",
    )
    arguments = parser.parse_args(argv)

    if bool(arguments.repo) == bool(arguments.issues):
        parser.error("give exactly one of --repo and --issues")

    try:
        if arguments.issues:
            issues = json.loads(arguments.issues.read_text(encoding="utf-8"))
            raw = (
                json.loads(arguments.pr_files.read_text(encoding="utf-8"))
                if arguments.pr_files
                else {}
            )
            pr_files = {int(key): value for key, value in raw.items()}
        else:
            issues = load_issues(arguments.repo)
            numbers = {
                reference["number"]
                for issue in issues
                for reference in issue.get("closedByPullRequestsReferences") or []
                if TASK_LABEL in label_names(issue)
            }
            pr_files = load_pr_files(arguments.repo, sorted(numbers))

        concepts = build(issues, pr_files)
        changed = write_bundle(arguments.out, concepts, arguments.generated_at)
    except ExportError as failure:
        print(f"okf_export: {failure}", file=sys.stderr)
        return 1

    print(f"{len(concepts)} concepts, {changed} file(s) written or removed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
