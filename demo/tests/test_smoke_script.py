"""Issue #9: the smoke run must be able to detect a broken async link.

`scripts/smoke.py` printed the settled payment's trace id and then left it
out of the set it compared, so the one hop with no HTTP headers -- the only
one whose propagation is hand-written -- was the one the script could not
check. Reproduced by the reviewer: a fake payments service returning a
different trace id still printed ONE TRACE and exited 0.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

SMOKE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "smoke.py"
ONE = "0af7651916cd43dd8448eb211c80319c"
OTHER = "4bf92f3577b34da6a3ce929d0e0e4736"


def _smoke() -> Any:
    """Import the script by path; scripts/ is deliberately not a package."""
    spec = importlib.util.spec_from_file_location("demo_smoke", SMOKE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _hop(trace_id: str) -> dict[str, object]:
    return {"trace_id": trace_id}


def test_a_consistent_run_reports_a_single_trace_id() -> None:
    # Act
    collected = _smoke().collected_trace_ids(*(_hop(ONE) for _ in range(5)))

    # Assert
    assert collected == {ONE}


def test_a_payment_on_a_different_trace_is_detected() -> None:
    """The finding: this is what used to pass."""
    # Arrange: gateway, orders, inventory and the order row all agree; only
    # the settled payment -- the async hop -- disagrees.
    smoke = _smoke()

    # Act
    collected = smoke.collected_trace_ids(
        _hop(ONE), _hop(ONE), _hop(ONE), _hop(ONE), _hop(OTHER)
    )

    # Assert: two ids, so main() reports disagreement and exits non-zero.
    assert collected == {ONE, OTHER}
    assert len(collected) != 1


@pytest.mark.parametrize("position", range(5))
def test_any_hop_disagreeing_is_detected(position: int) -> None:
    # Arrange
    hops = [_hop(ONE) for _ in range(5)]
    hops[position] = _hop(OTHER)

    # Act / Assert
    assert len(_smoke().collected_trace_ids(*hops)) == 2


def test_an_empty_trace_id_is_not_treated_as_agreement() -> None:
    """An unconfigured service returns "", which must not read as a match."""
    collected = _smoke().collected_trace_ids(*(_hop("") for _ in range(5)))

    assert "" in collected
