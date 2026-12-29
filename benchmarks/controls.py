"""Bound Settings projections and the pause write with 10,000 local lessons."""

from concurrent.futures import ThreadPoolExecutor
import json
from math import ceil
from pathlib import Path
import sys
import tempfile
import time
from threading import Barrier, Event

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestration  # noqa: E402
from tests.connections import fixtures  # noqa: E402
from benchmarks.projects import fixture, measure  # noqa: E402
from console.server import ConsoleServer, clean  # noqa: E402
from deploy import threats  # noqa: E402


def benchmark(root):
    fixture(root)
    server = ConsoleServer.__new__(ConsoleServer)
    server.project = root
    server.started_at = server.loop_at = int(time.time())
    server.read_ms = None
    server.read_failures = 0
    server.threats = threats.Monitor(root, None)
    server.clock = time.time

    def read():
        value = server.workspace("settings")
        assert "lessons" not in value["control"] and "missions" not in value["control"]
        return json.dumps(clean(value), allow_nan=False).encode()

    def write():
        result = orchestration.act(
            root, dict(action="pause", actor="fixture", repository="*", role="*"), include_snapshot=False
        )
        assert result["ok"], result
        return json.dumps(result).encode()

    report = dict(lessons=10000, settings=measure(read), pause=measure(write))

    db = orchestration._connection(root, True)
    try:
        db.execute("BEGIN IMMEDIATE")
        state = orchestration.storage.read(db)
        for lesson in state["lessons"][:1000]:
            lesson.update(status="accepted", reviewed_by="operator", reviewed_at=1800000000)
        for i in range(100):
            orchestration._create(
                state,
                dict(repository=state["lessons"][0]["repository"], objective=f"Fixture {i}"),
                "fixture",
                1800000000,
            )
        orchestration.storage.save(db, state)
        db.commit()
    finally:
        db.close()

    start = Barrier(3, timeout=10)
    done = Event()

    def sustained_reader():
        start.wait()
        timings = []

        def request():
            begin = time.perf_counter()
            result = read()
            timings.append(1000 * (time.perf_counter() - begin))
            assert len(result) < 50000
            return result

        stats = measure(request)
        while not done.is_set():
            request()
        warm = sorted(timings[2:])
        return dict(
            stats, requests=len(timings), sustained_p95_ms=round(warm[ceil(0.95 * len(warm)) - 1], 3)
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        readers = [pool.submit(sustained_reader) for _ in range(2)]
        try:
            start.wait()
            pause = measure(write)
        finally:
            done.set()
        report["mixed"] = dict(
            accepted=1000, missions=100, pause=pause, readers=[job.result() for job in readers]
        )
    return report


if __name__ == "__main__":
    with fixtures(), tempfile.TemporaryDirectory() as work:
        root = Path(work).resolve() / "project"
        root.mkdir()
        result = benchmark(root)
    print(json.dumps(result, indent=2))
    if "--check" in sys.argv:
        assert result["settings"]["bytes"] < 50000
        assert result["settings"]["p95_ms"] < 25
        assert result["pause"]["p95_ms"] < 25
        for reader in result["mixed"]["readers"]:
            assert reader["bytes"] < 50000 and reader["p95_ms"] < 50
            assert reader["sustained_p95_ms"] < 50
        assert result["mixed"]["pause"]["p95_ms"] < 50
