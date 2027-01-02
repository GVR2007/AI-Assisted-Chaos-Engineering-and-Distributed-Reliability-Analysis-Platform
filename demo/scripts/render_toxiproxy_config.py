"""Render Toxiproxy's seed configuration from the declared edges.

    python scripts/render_toxiproxy_config.py          # write the file
    python scripts/render_toxiproxy_config.py --check  # fail if it is stale

The file is committed rather than generated at container start, so what the
proxy container is handed is reviewable in a diff. ``tests/test_toxiproxy.py``
runs the same rendering and compares, so the two cannot drift.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from demo_app.topology import ALL_EDGES  # noqa: E402

CONFIG_FILE = Path(__file__).resolve().parents[1] / "toxiproxy" / "proxies.json"


def render() -> str:
    """The seed config: every edge, enabled, and carrying no toxic.

    Toxics are deliberately absent. A proxy is a transparent pipe until an
    experiment adds one through the API, so starting the stack never changes
    how the demo behaves.
    """
    proxies = [
        {
            "name": edge.name,
            "listen": edge.listen_address(),
            "upstream": edge.upstream_address(),
            "enabled": True,
        }
        for edge in ALL_EDGES
    ]
    return json.dumps(proxies, indent=2) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if stale")
    arguments = parser.parse_args()

    rendered = render()
    if arguments.check:
        current = CONFIG_FILE.read_text() if CONFIG_FILE.exists() else ""
        if current != rendered:
            print(f"{CONFIG_FILE} is stale; re-run without --check", file=sys.stderr)
            return 1
        return 0
    CONFIG_FILE.write_text(rendered)
    print(f"wrote {len(ALL_EDGES)} proxies to {CONFIG_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
