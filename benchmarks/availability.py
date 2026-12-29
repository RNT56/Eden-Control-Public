"""Local review and confirmation overhead. All external reads, signing and changes are simulated."""

import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import catalog  # noqa: E402
from console import site_control  # noqa: E402
from console.projects import Projects  # noqa: E402
from console.server import clean  # noqa: E402
from tests.connections import fixtures  # noqa: E402
from tests.test_projects import seed  # noqa: E402


def measure(root):
    data = seed(root, ("shop",))
    data["projects"]["shop"]["repository_id"] = site_control.REPOSITORIES["shop"]
    catalog.write_catalog(data, root=root)
    projects = Projects(root, clean)
    projects.hosting.enabled = True
    projects.hosting.record("shop", "offline", "fixture")
    controller = site_control.SiteControl(projects)
    record = dict(status="offline", id="fixture", deployment="a" * 24)
    calls = []

    def change(path, key, target, binding):
        assert path == root and key == "shop" and binding == record
        record["status"] = target
        calls.append(target)

    def call(payload):
        start = time.perf_counter()
        response = controller.request(session, payload, lambda: True)
        encoded = json.dumps(clean(response)).encode()
        return response, (time.perf_counter() - start) * 1000, len(encoded)

    def summary(times, size):
        return dict(
            median_ms=round(statistics.median(times), 3), p95_ms=round(sorted(times)[29], 3), bytes=size
        )

    reviews, confirms = [], []
    session = {}
    with (
        patch("console.touch.status", return_value="paired"),
        patch("console.touch.authorize"),
        patch("console.site_provider.inspect", side_effect=lambda *_: record.copy()),
        patch("console.site_provider.change", side_effect=change),
        patch("console.hosting.check", side_effect=lambda _: (record["status"], "fixture")),
    ):
        for index in range(34):
            target = "online" if index % 2 == 0 else "offline"
            plan, review_ms, review_size = call(dict(action="review", project="shop", target=target))
            receipt, confirm_ms, confirm_size = call(
                dict(action="confirm", ticket=plan["ticket"], phrase=plan["phrase"])
            )
            assert receipt["result"] == "verified" and receipt["site"]["status"] == target
            if index >= 3:
                reviews.append(review_ms)
                confirms.append(confirm_ms)
        assert len(calls) == len(controller._history()) == 34
    return dict(
        method="31 warm simulated changes with durable receipts. Excludes HTTP, network and Touch ID.",
        review=summary(reviews, review_size),
        confirmation=summary(confirms, confirm_size),
    )


if __name__ == "__main__":
    with fixtures(), tempfile.TemporaryDirectory() as work:
        root = Path(work) / "fixture"
        root.mkdir()
        report = measure(root)
    print(json.dumps(report, indent=2))
    if "--check" in sys.argv:
        assert report["review"]["p95_ms"] < 25 and report["confirmation"]["p95_ms"] < 100
