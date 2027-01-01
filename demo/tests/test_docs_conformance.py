"""Issue #15: the README's section 7 table must not invent values.

The table headed "Fixed by section 7" listed a **1s publish** for
`orders -> payments`. Section 7 (spec line 93) says only that the hop is
asynchronous via Redis Streams; it gives no timeout. `failure_status=504` on
the gateway is likewise the demo's own choice and was not disclosed either.

The table is what a reviewer checks conformance against, so it is checked
here: every number in the "Fixed by section 7" table must match policies.py,
and the two values section 7 does not give must not appear in it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from demo_app.policies import (
    GATEWAY_TO_ORDERS,
    INVENTORY_TO_REDIS,
    ORDERS_TO_PAYMENTS,
    ORDERS_TO_POSTGRES,
    HopPolicy,
)

README = Path(__file__).resolve().parents[1] / "README.md"
SPEC = (
    Path(__file__).resolve().parents[2]
    / "docs/superpowers/specs/2026-12-31-chaos-platform-design.md"
)

FIXED_HEADING = "**Fixed by section 7**"
CHOSEN_HEADING = "**Chosen by this demo**"

POLICIES_IN_THE_FIXED_TABLE = {
    "`gateway -> orders`": GATEWAY_TO_ORDERS,
    "`orders -> postgres`": ORDERS_TO_POSTGRES,
    "`orders -> payments`": ORDERS_TO_PAYMENTS,
    "`inventory -> redis`": INVENTORY_TO_REDIS,
}


def _section(heading: str) -> str:
    """The text from one heading up to the next bold heading or the next ##."""
    text = README.read_text()
    start = text.index(heading)
    rest = text[start + len(heading) :]
    ends = [
        position
        for position in (rest.find("\n**"), rest.find("\n##"))
        if position != -1
    ]
    return rest[: min(ends)] if ends else rest


def _row_for(table: str, hop: str) -> list[str]:
    for line in table.splitlines():
        if line.strip().startswith(f"| {hop}"):
            return [cell.strip() for cell in line.strip().strip("|").split("|")]
    raise AssertionError(f"{hop} is not in the table")


def test_both_tables_are_present() -> None:
    """The split itself: fixed values and chosen values must be separable."""
    assert FIXED_HEADING in README.read_text()
    assert CHOSEN_HEADING in README.read_text()


@pytest.mark.parametrize(("hop", "policy"), POLICIES_IN_THE_FIXED_TABLE.items())
def test_every_hop_section_7_fixes_is_listed(hop: str, policy: HopPolicy) -> None:
    _row_for(_section(FIXED_HEADING), hop)


@pytest.mark.parametrize(
    ("hop", "policy"),
    [
        ("`gateway -> orders`", GATEWAY_TO_ORDERS),
        ("`orders -> postgres`", ORDERS_TO_POSTGRES),
        ("`inventory -> redis`", INVENTORY_TO_REDIS),
    ],
)
def test_the_listed_timeout_matches_the_policy(hop: str, policy: HopPolicy) -> None:
    """A number in the table that policies.py does not hold is an invention."""
    # Arrange
    timeout = _row_for(_section(FIXED_HEADING), hop)[1]

    # Act: "2s" -> 2.0, "500ms" -> 0.5
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s)", timeout)
    assert match is not None, f"{hop}: {timeout!r} is not a duration"
    value = float(match.group(1)) / (1000 if match.group(2) == "ms" else 1)

    # Assert
    assert value == policy.timeout_seconds


@pytest.mark.parametrize(
    ("hop", "policy"),
    [
        ("`gateway -> orders`", GATEWAY_TO_ORDERS),
        ("`orders -> postgres`", ORDERS_TO_POSTGRES),
        ("`inventory -> redis`", INVENTORY_TO_REDIS),
    ],
)
def test_the_listed_retry_count_matches_the_policy(
    hop: str, policy: HopPolicy
) -> None:
    retries = _row_for(_section(FIXED_HEADING), hop)[2]

    assert int(retries) == policy.retries


def test_the_publish_timeout_is_not_claimed_as_a_section_7_value() -> None:
    """The finding itself. Section 7 gives this hop no timeout at all."""
    # Arrange
    row = _row_for(_section(FIXED_HEADING), "`orders -> payments`")

    # Assert: the timeout, retries and backoff cells are blank, not invented.
    assert row[1] in {"—", "-", ""}, row
    assert row[2] in {"—", "-", ""}, row


def test_the_publish_timeout_is_disclosed_as_the_demo_s_own_choice() -> None:
    """Not silently dropped either: it is real and has to be stated."""
    chosen = _section(CHOSEN_HEADING)

    assert "publish timeout" in chosen
    assert str(int(ORDERS_TO_PAYMENTS.timeout_seconds)) in chosen


def test_the_gateway_failure_status_is_disclosed_as_the_demo_s_own_choice() -> None:
    """504 is not in section 7 and was not disclosed before."""
    chosen = _section(CHOSEN_HEADING)

    assert str(GATEWAY_TO_ORDERS.failure_status) in chosen


def test_section_7_really_does_not_give_the_publish_a_timeout() -> None:
    """Checked against the spec, so the premise cannot rot either."""
    # Arrange: the spec's own line about this hop.
    spec = SPEC.read_text()
    start = spec.index("`orders` → `payments`")
    line = spec[start : spec.index("\n-", start)]

    # Assert: asynchronous, with no duration named.
    assert "asynchronous" in line
    assert not re.search(r"\d+\s*(ms|s)\b", line), line
