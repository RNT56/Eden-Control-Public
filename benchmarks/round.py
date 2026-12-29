"""Measure the connection deadline under timeouts. Run from the Eden-Control root.

The only observers are local Python stubs. The production ThreadPoolExecutor,
report aggregation and freshness check are left intact. No sockets are opened.
"""

import json
from pathlib import Path
import sys
import time
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path.cwd()))
from deploy import links, servers  # noqa: E402


def fictional_read(profile, *args):
    if profile["id"] in {"left", "right"}:
        side = 0 if profile["id"] == "left" else 1
        return "observed", {("1" * 32, side, "")}, []
    time.sleep(12)
    raise ValueError("Synthetic observation timeout")


def main():
    names = ["left", "right"] + [f"slow{i}" for i in range(14)]
    profiles = [{"kind": "ssh", "id": name} for name in names]
    hosts = [{"id": "server-" + name} for name in names]
    monitor = links.Monitor(None, None)
    start = time.monotonic()
    with (
        patch.object(servers, "list_profiles", return_value=profiles),
        patch.object(links, "_read", new=fictional_read),
        patch.object(servers, "_remote", side_effect=AssertionError("Unexpected transport")),
    ):
        monitor.latest = links.collect(None, hosts)
    result = monitor.view()
    assert time.monotonic() - start < 20 and len(result["links"]) == 1
    assert sum(row["state"] == "unavailable" for row in result["coverage"]) == 14
    print(
        json.dumps(
            {
                "method": "Production aggregation with two fast stubs and fourteen 12-second timeout stubs",
                "collection_seconds": round(time.monotonic() - start, 3),
                "ttl_seconds": links.TTL,
                "matched_links_before_expiry_check": len(monitor.latest["links"]),
                "first_view_state": result["state"],
                "first_view_links": len(result["links"]),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
