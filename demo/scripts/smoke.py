#!/usr/bin/env python3
"""Drive one checkout through the running demo stack and report the trace.

Standard library only, so it runs against a started stack without installing
anything. It proves the acceptance criterion: one request traverses gateway,
orders and inventory plus the demo-app Postgres and Redis, under one trace id.

    make demo-up && make demo-smoke
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

GATEWAY = os.environ.get("DEMO_GATEWAY_URL", "http://localhost:18080")
INVENTORY = os.environ.get("DEMO_INVENTORY_URL_HOST", "http://localhost:18082")
PAYMENTS = os.environ.get("DEMO_PAYMENTS_URL_HOST", "http://localhost:18083")
ORDERS = os.environ.get("DEMO_ORDERS_URL_HOST", "http://localhost:18081")
SETTLEMENT_TIMEOUT_SECONDS = 15.0
REQUEST_TIMEOUT_SECONDS = 10.0
SETTLEMENT_POLL_SECONDS = 0.5
# The payments service answers 404 until the consumer has settled the row.
NOT_FOUND = 404


def _request(url: str, payload: dict[str, object] | None = None) -> dict[str, object]:
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(  # noqa: S310 - fixed localhost endpoints
        url, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(  # noqa: S310
        request, timeout=REQUEST_TIMEOUT_SECONDS
    ) as response:
        return json.loads(response.read())


def _wait_for_payment(order_id: str) -> dict[str, object] | None:
    deadline = time.monotonic() + SETTLEMENT_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            return _request(f"{PAYMENTS}/payments/{order_id}")
        except urllib.error.HTTPError as exc:
            if exc.code != NOT_FOUND:
                raise
            time.sleep(SETTLEMENT_POLL_SECONDS)
    return None


def collected_trace_ids(
    checkout: dict[str, object],
    order: dict[str, object],
    stock: dict[str, object],
    stored: dict[str, object],
    payment: dict[str, object],
) -> set[str]:
    """Every trace id the run observed, the settled payment's included.

    The payment id was printed but left out of the comparison, so a broken
    async link -- the one hop with no HTTP headers to carry the context --
    could not be detected here either. Reproduced: a fake payments service
    returning a different trace id still printed ONE TRACE and exited 0.
    """
    return {
        str(checkout["trace_id"]),
        str(order["trace_id"]),
        str(stock["trace_id"]),
        str(stored["trace_id"]),
        str(payment["trace_id"]),
    }


def main() -> int:
    checkout = _request(
        f"{GATEWAY}/checkout",
        {"sku": "demo-widget", "quantity": 2, "amount_cents": 1999},
    )
    order = checkout["order"]
    assert isinstance(order, dict)
    order_id = str(order["order_id"])

    print(f"gateway   trace_id={checkout['trace_id']}")
    print(f"orders    trace_id={order['trace_id']} order_id={order_id}")
    stock = order["stock"]
    assert isinstance(stock, dict)
    print(f"inventory trace_id={stock['trace_id']} source={stock['source']}")
    print(f"payments  queued={order['payment_queued']}")

    stored = _request(f"{ORDERS}/orders/{order_id}")
    print(f"postgres  orders.trace_id={stored['trace_id']}")

    payment = _wait_for_payment(order_id)
    if payment is None:
        print("payments  NOT settled within the timeout", file=sys.stderr)
        return 1
    print(f"postgres  payments.trace_id={payment['trace_id']}")

    trace_ids = collected_trace_ids(checkout, order, stock, stored, payment)
    if len(trace_ids) != 1 or "" in trace_ids:
        print(f"trace ids disagree: {sorted(trace_ids)}", file=sys.stderr)
        return 1
    print(
        "\nONE TRACE across gateway, orders, inventory and the settled payment:"
        f" {trace_ids.pop()}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
