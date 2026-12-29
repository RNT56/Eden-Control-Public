"""Local comparison of threat projection and JSON cost, without accounts or I/O."""

import json
from pathlib import Path
from statistics import median
import tempfile
from time import perf_counter
from unittest.mock import patch

from console.server import clean
from deploy import threats


def measure(monitor, **options):
    def project():
        return json.dumps(clean(monitor.view(**options)), allow_nan=False).encode()

    size = len(project())
    timings = []
    for _ in range(31):
        start = perf_counter()
        project()
        timings.append((perf_counter() - start) * 1000)
    print(f"{size:,} bytes, median of 31 projections {median(timings):.3f} ms")


def main():
    now = 1800000000
    with tempfile.TemporaryDirectory() as root, patch.object(threats.time, "time", return_value=now):
        monitor = threats.Monitor(Path(root), None)
        servers = {f"server-{chr(97 + i)}0": ("sample", "test.invalid") for i in range(16)}
        monitor.candidates = lambda: servers
        monitor.allowed = True
        for key, spec in servers.items():
            monitor.choices[key] = spec[0]
            series = monitor.histories[(key, spec)] = threats.History()
            for at in range(now - threats.TTL + 60, now + 1, 60):
                series.accept(
                    {
                        "at": at,
                        "coverage": [2, 2, 2, 3],
                        "limited": False,
                        "buckets": [[t, 1, 4, 0, 0, 0, 1, 0] for t in range(at - 60, at, 5)],
                    },
                    at,
                )
        print("16 fictional hosts × 3 hours, projection + redaction + JSON")
        print("Overview")
        measure(monitor)
        print("One selected history")
        measure(monitor, history="server-a0")


if __name__ == "__main__":
    main()
