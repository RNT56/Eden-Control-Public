"""Measure the Projects route and paginated memory against a disposable SQLite history."""

import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestration  # noqa: E402
from tests.connections import fixtures  # noqa: E402
from adapters import catalog  # noqa: E402
from console.server import ConsoleServer, Projects, clean  # noqa: E402
from tests.test_projects import seed  # noqa: E402


def measure(read):
    values = []
    for i in range(33):
        begin = time.perf_counter()
        raw = read()
        elapsed = 1000 * (time.perf_counter() - begin)
        if i == 0:
            first = elapsed
        if i >= 2:
            values.append(elapsed)
    return dict(
        bytes=len(raw),
        cold_ms=round(first, 3),
        median_ms=round(statistics.median(values), 3),
        p95_ms=round(sorted(values)[29], 3),
    )


def fixture(root):
    seed(root, tuple(catalog.PROJECTS))
    state = orchestration._empty()
    for i in range(10000):
        state["lessons"].append(
            dict(
                id=f"{i:032x}",
                kind="memory",
                repository=catalog.PROJECTS["sample"][0],
                text=f"After rehearsal {i}, retain a clean build and a checked receipt.",
                status="pending",
                proposed_by="fixture",
                proposed_at=1700000000 + i,
                reviewed_by=None,
                reviewed_at=None,
            )
        )
    db = orchestration._connection(root, True)
    try:
        db.execute("BEGIN IMMEDIATE")
        orchestration.storage.migrate(db)
        orchestration.storage.save(db, state)
        db.commit()
    finally:
        db.close()


def benchmark(root):
    server = ConsoleServer.__new__(ConsoleServer)
    server.project = root
    server.projects = Projects(root, clean)
    from console.hosting import SITES

    server.projects.hosting.enabled = True
    now = int(time.time())
    server.projects.hosting.results = {
        key: ("offline", "HTTP 404 · Homepage unavailable", now)
        if key == "shop"
        else ("online", "HTTP 200 · Project title verified", now)
        for key in SITES
    }

    def overview():
        return server.projects.encode(lambda: server.workspace("projects"))

    def query():
        page = server.projects.memory({"project": ["sample"], "q": ["rehearsal 999"]})
        assert page["total"] == 19, page["total"]
        return json.dumps(clean(page)).encode()

    report = {
        "projects": 10,
        "lessons": 10000,
        "warm_trials": 31,
        "overview": measure(overview),
        "search": measure(query),
        "status": measure(lambda: json.dumps(clean(server.projects.site_status())).encode()),
    }
    view = json.loads(overview())
    assert view["catalog"]["projects"]["sample"]["memory"]["pending"] == 10000
    assert "lessons" not in view["control"]
    assert view["hosting"]["sites"]["shop"]["status"] == "offline"
    assert view["hosting"]["sites"]["sample-lib"]["status"] == "github"
    page = server.projects.memory({"project": ["sample"], "offset": ["9980"]})
    assert len(page["items"]) == 20 and page["total"] == 10000
    if "--check" in sys.argv:
        assert report["overview"]["p95_ms"] < 10 and report["overview"]["bytes"] < 50000
        assert report["status"]["p95_ms"] < 10 and report["status"]["bytes"] < 5000
        assert report["search"]["p95_ms"] < 30 and report["search"]["bytes"] < 20000
    return report


if __name__ == "__main__":
    with fixtures(), tempfile.TemporaryDirectory() as work:
        directory = Path(work).resolve() / "eden"
        directory.mkdir()
        fixture(directory)
        print(json.dumps(benchmark(directory), indent=2))
