#!/usr/bin/env python3
"""Check a knowledge/ bundle against Open Knowledge Format v0.3.

    python3 scripts/okf_validate.py knowledge --strict
    python3 scripts/okf_validate.py knowledge --json

Exit 0 when the bundle passes, 1 when it has errors, 2 on bad arguments.
With ``--strict`` a warning is an error too.

It checks structure, never truth. That a task's description matches the
issue it came from is beyond anything a file can tell; that the file has a
``type``, parses, carries a real timestamp and links somewhere that exists
is exactly what a generated mirror can get wrong without anyone noticing.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover - environment problem, not logic
    print("okf_validate: PyYAML is required (pip install pyyaml)", file=sys.stderr)
    raise SystemExit(2) from None

OKF_VERSION = "0.3"
LIFECYCLES = frozenset({"active", "deprecated", "draft", "superseded"})
RESERVED_NAMES = frozenset({"index", "log"})

FRONTMATTER = re.compile(r"\A---\r?\n(?P<yaml>.*?)\r?\n---\s*(?:\r?\n|\Z)", re.DOTALL)
LINK = re.compile(r"\[[^\]]*\]\((?P<target>/[^)]+\.md)\)")

EXIT_OK = 0
EXIT_ERRORS = 1
EXIT_USAGE = 2


@dataclass(frozen=True)
class Finding:
    level: str
    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.level.upper():<7} {self.path}: {self.message}"


def _parse_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _frontmatter(text: str) -> tuple[dict[str, Any] | None, str]:
    match = FRONTMATTER.match(text)
    if match is None:
        return None, "no YAML frontmatter"
    try:
        loaded = yaml.safe_load(match.group("yaml"))
    except yaml.YAMLError as broken:
        return None, f"unparseable frontmatter: {broken}"
    if loaded is None:
        return {}, ""
    if not isinstance(loaded, dict):
        return None, "frontmatter is not a mapping"
    return loaded, ""


def _check_log(path: Path, findings: list[Finding]) -> None:
    """A log must read oldest to newest, or its order means nothing."""
    stamps = [
        match.group(1)
        for match in re.finditer(
            r"^[-*]\s*(\d{4}-\d{2}-\d{2}[T ][0-9:.+Z-]+)", path.read_text(
                encoding="utf-8"
            ), re.MULTILINE
        )
    ]
    if stamps != sorted(stamps):
        findings.append(Finding("error", str(path), "log entries are out of order"))


def validate(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    if not root.is_dir():
        return [Finding("error", str(root), "not a directory")]

    index = root / "index.md"
    if not index.exists():
        findings.append(Finding("error", "index.md", "the bundle has no index.md"))
    else:
        front, problem = _frontmatter(index.read_text(encoding="utf-8"))
        if front is None:
            findings.append(Finding("error", "index.md", problem))
        elif str(front.get("okf_version")) != OKF_VERSION:
            findings.append(
                Finding(
                    "error",
                    "index.md",
                    f"okf_version is {front.get('okf_version')!r}, expected {OKF_VERSION!r}",
                )
            )

    present = {
        str(path.relative_to(root)) for path in root.rglob("*.md")
    }

    for path in sorted(root.rglob("*.md")):
        relative = str(path.relative_to(root))
        text = path.read_text(encoding="utf-8")
        front, problem = _frontmatter(text)
        if front is None:
            findings.append(Finding("error", relative, problem))
            continue

        if path.stem == "log":
            _check_log(path, findings)
            continue

        if path.stem in RESERVED_NAMES:
            continue  # an index carries no concept fields

        if not front.get("type"):
            findings.append(Finding("error", relative, "no type"))
        if not front.get("title"):
            findings.append(Finding("warning", relative, "no title"))
        if not front.get("description"):
            findings.append(Finding("warning", relative, "no description"))

        lifecycle = front.get("status")
        if lifecycle is not None and lifecycle not in LIFECYCLES:
            findings.append(
                Finding("error", relative, f"status {lifecycle!r} is not an OKF lifecycle")
            )

        generated = front.get("generated")
        if isinstance(generated, dict):
            if not _parse_timestamp(generated.get("at")):
                findings.append(
                    Finding("error", relative, f"generated.at {generated.get('at')!r} is not a timestamp")
                )
            if not generated.get("by"):
                findings.append(Finding("warning", relative, "generated.by is empty"))

        for match in LINK.finditer(text):
            target = match.group("target").lstrip("/")
            if target not in present:
                findings.append(
                    Finding("warning", relative, f"link points at nothing: /{target}")
                )

    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--strict", action="store_true", help="warnings fail too")
    parser.add_argument("--json", action="store_true", dest="as_json")
    arguments = parser.parse_args(argv)

    findings = validate(arguments.bundle)
    errors = [f for f in findings if f.level == "error"]
    warnings = [f for f in findings if f.level == "warning"]

    if arguments.as_json:
        print(
            json.dumps(
                {
                    "bundle": str(arguments.bundle),
                    "errors": [f.message for f in errors],
                    "warnings": [f.message for f in warnings],
                    "findings": [
                        {"level": f.level, "path": f.path, "message": f.message}
                        for f in findings
                    ],
                },
                indent=2,
            )
        )
    else:
        for finding in findings:
            print(finding, file=sys.stderr if finding.level == "error" else sys.stdout)
        print(f"{len(errors)} error(s), {len(warnings)} warning(s)")

    if errors or (arguments.strict and warnings):
        return EXIT_ERRORS
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
