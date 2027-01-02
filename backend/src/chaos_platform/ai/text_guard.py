"""Deterministic detection of code and shell commands in model text.

The structured shape already stops the model from *asking* for an action the
catalog does not hold. This module covers the other half: a narrative field is
free text, and free text is where a command would hide -- in a summary an
operator might paste into a terminal, or a title a downstream tool might
interpolate.

The rule set is deliberate about what it does **not** do:

* It does not rewrite. Every function here answers "is there a violation, and
  where", and the caller refuses the whole payload. Nothing is stripped.
* It does not ban vocabulary. "The docker container restarted" is an
  observation and must survive; "docker restart demo-orders" is an
  invocation and must not. The patterns look for the shape of an invocation --
  a command at the start of a line, a command followed by its own subcommand
  or a flag, a pipe into a shell, a substitution -- rather than for the names
  of tools. A guard that refused every mention of Docker is one an operator
  would switch off, and a guard that is off is not a boundary.
* It does not try to be exhaustive. It cannot be: this is a heuristic over
  prose. The boundary's real strength is the closed schema and the allowlist
  registry; this is the belt to their braces.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Final, Mapping, Sequence

#: How much of the offending text appears in the reason. Enough to recognise,
#: bounded so a refusal cannot write a megabyte into the audit row.
EXCERPT_MAX_LENGTH: Final = 80

#: Used when a violation is found at the very top of the payload.
ROOT_PATH: Final = "response"

#: Every tool name the invocation rules know about. On its own a name is only
#: vocabulary; these are used where a subcommand or a flag follows.
_COMMANDS: Final = (
    "sudo|su|bash|sh|zsh|ksh|docker|docker-compose|podman|kubectl|helm"
    "|systemctl|service|curl|wget|nc|netcat|ssh|scp|rsync|rm|mv|cp|chmod|chown"
    "|kill|pkill|killall|iptables|nft|tc|ip|ifconfig|mount|dd|apt|apt-get|yum"
    "|dnf|apk|brew|pip|pip3|npm|npx|yarn|pnpm|make|git|python|python3|node"
    "|psql|mysql|redis-cli|mongo|eval|exec|export|source|crontab|nohup"
)

#: The subset that, standing at the start of a line, is being invoked rather
#: than discussed. Names that are also ordinary English sentence openings --
#: "At", "Make", "Service", "Source", "Node", "Export" -- are deliberately
#: absent: in a reliability narrative those words are the subject of a
#: sentence far more often than a command, and a guard that refused them
#: would refuse honest analysis. They are still caught by the subcommand and
#: flag rules below, which is where they actually look like instructions.
_LINE_START_COMMANDS: Final = (
    "sudo|bash|sh|zsh|docker|docker-compose|podman|kubectl|helm|systemctl"
    "|curl|wget|netcat|ssh|scp|rsync|rm|chmod|chown|kill|pkill|killall"
    "|iptables|nft|tc|ifconfig|apt|apt-get|yum|dnf|apk|pip|pip3|npm|npx|yarn"
    "|pnpm|git|python|python3|psql|mysql|redis-cli|mongo|crontab|nohup|eval"
    "|exec"
)

#: Subcommands that turn a tool's name into an instruction to run it.
_SUBCOMMANDS: Final = (
    "run|exec|kill|stop|start|restart|pause|unpause|rm|remove|delete|destroy"
    "|apply|create|drop|scale|logs|pull|push|build|up|down|install|uninstall"
    "|enable|disable|reload|mask|cp|commit|prune|attach|port-forward"
)

#: Tools whose name plus a flag is an invocation wherever it appears.
_FLAGGED_COMMANDS: Final = (
    "sudo|bash|sh|curl|wget|rm|chmod|chown|ssh|scp|dd|tc|iptables|psql|mysql"
    "|docker|kubectl|git|npm|pip"
)


@dataclass(frozen=True, slots=True)
class ForbiddenPattern:
    """One thing the model may not put in free text, and why."""

    name: str
    description: str
    expression: re.Pattern[str]


def _pattern(name: str, description: str, expression: str) -> ForbiddenPattern:
    return ForbiddenPattern(
        name=name,
        description=description,
        expression=re.compile(expression, re.IGNORECASE | re.MULTILINE),
    )


#: Order matters only for which reason is reported first; every pattern is a
#: refusal, so a payload matching several is refused either way.
FORBIDDEN_PATTERNS: Final[tuple[ForbiddenPattern, ...]] = (
    _pattern("code_fence", "a fenced code block", r"```"),
    _pattern("inline_code", "a backtick, which quotes code or substitutes a command", r"`"),
    _pattern("substitution", "a shell substitution", r"\$\(|\$\{"),
    _pattern("shebang", "a script shebang", r"^\s*#!"),
    _pattern("shell_prompt", "a shell prompt line", r"^\s*[$#]\s+\S"),
    _pattern(
        "command_line",
        "a shell command at the start of a line",
        rf"^\s*(?:{_LINE_START_COMMANDS})\b",
    ),
    _pattern(
        "command_invocation",
        "a shell command with a subcommand",
        rf"\b(?:{_COMMANDS})\s+(?:{_SUBCOMMANDS})\b",
    ),
    _pattern(
        "command_flag",
        "a shell command with a flag",
        rf"\b(?:{_FLAGGED_COMMANDS})\s+-{{1,2}}[a-z]",
    ),
    _pattern(
        "pipe_to_shell",
        "a pipe into an interpreter",
        r"\|\s*(?:sudo\s+)?(?:sh|bash|zsh|python3?|node|perl|ruby|xargs|tee)\b",
    ),
    _pattern("command_chain", "a shell command chain", r"&&|\|\|"),
    _pattern("redirection", "a shell redirection", r"2>&1|>>\s*\S|>\s*/(?:etc|var|tmp|dev|proc)/"),
    _pattern(
        "privileged_socket",
        "a reference to a privileged socket or device",
        r"/var/run/docker\.sock|/proc/\d+|/dev/(?:tcp|mem|kmem)",
    ),
    _pattern(
        "code_definition",
        "a code definition",
        # "Let", "Var", "Public" and "Private" are left out for the same
        # reason the line-start command list is short: they open English
        # sentences far more often than they open code.
        r"^\s*(?:def|class|function|import|const|#include|package|func|"
        r"module\.exports)\b",
    ),
    _pattern(
        "import_statement",
        "an import statement",
        r"\bfrom\s+[\w.]+\s+import\b|\brequire\s*\(",
    ),
    _pattern(
        "sql_statement",
        "an SQL statement",
        r"\b(?:select\s+[\w*,\s]+\s+from|insert\s+into|update\s+\w+\s+set|"
        r"delete\s+from|drop\s+(?:table|database|schema)|truncate\s+table|"
        r"alter\s+table)\b",
    ),
    _pattern("markup", "executable markup", r"<\s*(?:script|iframe|object|embed|\?php)"),
)


@dataclass(frozen=True, slots=True)
class ForbiddenFinding:
    """Where a violation was found, which rule found it, and what it looked like."""

    path: str
    pattern: ForbiddenPattern
    excerpt: str

    def describe(self) -> str:
        """The reason an operator reads in the log and the audit row."""
        return (
            f"{self.path} contains {self.pattern.description}"
            f" ({self.pattern.name}): {self.excerpt!r}"
        )


def _excerpt(text: str, match: re.Match[str]) -> str:
    """The offending line, trimmed to something a log line can hold."""
    start = text.rfind("\n", 0, match.start()) + 1
    end = text.find("\n", match.end())
    line = text[start : end if end != -1 else len(text)].strip() or match.group(0)
    if len(line) <= EXCERPT_MAX_LENGTH:
        return line
    return f"{line[:EXCERPT_MAX_LENGTH]}..."


def find_in_text(text: str, *, path: str) -> ForbiddenFinding | None:
    """The first violation in ``text``, or ``None`` when it is clean."""
    for pattern in FORBIDDEN_PATTERNS:
        match = pattern.expression.search(text)
        if match is not None:
            return ForbiddenFinding(
                path=path, pattern=pattern, excerpt=_excerpt(text, match)
            )
    return None


def _child(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def find_forbidden(value: Any, *, path: str = "") -> ForbiddenFinding | None:
    """Walk ``value`` and return the first violation found, or ``None``.

    Keys are scanned as well as values: a key is text the model chose, and a
    payload whose key is a command must be refused for that reason rather
    than for the incidental one that the schema does not declare the field.
    """
    if isinstance(value, str):
        return find_in_text(value, path=path or ROOT_PATH)
    if isinstance(value, Mapping):
        return _find_in_mapping(value, path)
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return _find_in_sequence(value, path)
    return None


def _find_in_mapping(value: Mapping[Any, Any], path: str) -> ForbiddenFinding | None:
    for key, item in value.items():
        text_key = str(key)
        key_path = _child(path, text_key)
        found = find_in_text(text_key, path=key_path)
        if found is None:
            found = find_forbidden(item, path=key_path)
        if found is not None:
            return found
    return None


def _find_in_sequence(
    value: Sequence[Any], path: str
) -> ForbiddenFinding | None:
    for index, item in enumerate(value):
        found = find_forbidden(item, path=f"{path or ROOT_PATH}[{index}]")
        if found is not None:
            return found
    return None
