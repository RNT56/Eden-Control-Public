"""Measure Eden's dashboard on synthetic data from the repository root.

    python3 benchmarks/dashboard.py [--check]

Only the test fixtures, trusted Python modules, checked-in policy and patch are
needed. This never launches the console or runs a collector. Synthetic files
are created under a temporary project and removed on exit. Measured stages
follow ConsoleServer.snapshot and Handler.response, excluding HTTP and display.
"""

import json
import math
import os
from pathlib import Path
import platform
import shutil
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
os.environ["EDEN_SYNC_ENABLED"] = "0"

from console.server import ConsoleServer, Evidence, Overview, clean  # noqa: E402
from console.setup import Setup  # noqa: E402
from deploy import servers, sync  # noqa: E402
from orchestration import rehearsal  # noqa: E402
from tests.test_servers import discovery  # noqa: E402
from tests.test_sync import dashboard  # noqa: E402
from verifier.evidence import Bundle, context  # noqa: E402

REPEATS = 31


def new_console(project):
    (project / ".local").mkdir(mode=0o700)
    for name in ("policies/example.json", "pilot/example.patch"):
        (project / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / name, project / name)
    server = ConsoleServer.__new__(ConsoleServer)
    server.project = project
    server.clock = time.time
    server.setup = Setup(project)
    server.evidence = Evidence(project)
    server.overview = Overview(server, clean)
    return server


def coordinator(project):
    at = int(time.time())
    host = dashboard(at)
    host["started_at"] = at - 576 * 300
    host["samples"] = [dict(host["samples"][-1], at=at - n * 300) for n in range(576, -1, -1)]
    host["canary"].update(count=577, elapsed=576 * 300)
    servers.write_record(project / ".local/coordinator/live.json", sync.validate(host, at))


def fleet(project, count, workload_count, points):
    at = int(time.time())
    sample = discovery(containers=True, services=True)
    sample["at"] = at
    prototype = sample["engines"][0]["containers"][0]
    prototype["started_at"] = at - prototype["age_seconds"]
    sample["engines"][0]["containers"] = [
        dict(prototype, id=f"docker-{i:012x}", instance=f"{i:012x}") for i in range(workload_count // 2)
    ]
    sample["services"] = [
        dict(sample["services"][0], id=f"service-{i:012x}") for i in range(workload_count // 2)
    ]
    point = servers._point(sample)
    series = [dict(point, at=at - i * 300) for i in range(points - 1, -1, -1)]
    for i in range(count):
        profile = servers.add(project, f"test{i}", f"Test {i}", kind="offline", first_observation=sample)
        directory = servers._records(servers._root(project), profile)
        path = directory / "snapshot.json"
        record = servers.read_record(path)
        record["history"] = series
        servers.write_record(path, record)


def trials(project, count):
    now = int(time.time())
    policy = dict(
        repository="test/bench",
        version="test-v1",
        base_sha="b" * 40,
        required_checks={"browser": ["signal"]},
        release_checks={},
    )
    for i in range(count):
        directory = project / ".local/trials" / f"{i:032x}"
        directory.mkdir(mode=0o700, parents=True)
        summary = {
            "schema": "eden.pilot-summary/v1",
            "mode": "fixture-only",
            "supervised_promotion_credit": False,
            "candidate": "a" * 40,
        }
        for label in ("positive", "negative"):
            binding = context(policy, "bench", summary["candidate"], "c" * 64, started=now - 20)
            bundle = Bundle(directory, binding, policy)
            ok = label == "positive"
            bundle.observe(
                "browser",
                runner="fixture",
                exit_code=0 if ok else 1,
                assertions={"signal": ok},
                log=b"x" * (1 << 20),
                at=now - 10,
            )
            verdict, proof = bundle.seal("confirmed", now=now)
            summary[label] = {k: verdict[k] for k in ("task", "attempt", "decision", "cleanup")}
            summary[label]["proof"] = proof
        servers.write_record(directory / "summary.json", summary)


def wire_bytes(value):
    return json.dumps(value, allow_nan=False).encode()


def timed(serve):
    start = time.perf_counter_ns()
    body = serve()
    return body, (time.perf_counter_ns() - start) / 1e6


def measure(name, server, profiles, workloads, points, proof_pairs):
    initial, cold = timed(server.overview.encode)
    overview = json.loads(initial)
    assert len(overview["hosts"]) == profiles
    assert sum(len(h["fleet"]["rows"]) for h in overview["hosts"]) == workloads
    known = {h["revision"] for h in overview["hosts"]}
    warm, incremental = [], []
    details = []
    first = overview["hosts"][0]["revision"] if profiles else None
    if first:
        detail = server.overview.detail(first)
        assert len(detail["host"]["samples"]) == points
    samples = {k: [] for k in ("snapshot", "redaction", "encoding", "total")}
    for iteration in range(REPEATS + 2):
        overview_full, latency = timed(server.overview.encode)
        changes, delta = timed(lambda: server.overview.encode(known))
        assert all(h.get("unchanged") for h in json.loads(changes)["hosts"])
        if first:
            detail, detail_ms = timed(lambda: wire_bytes(clean(server.overview.detail(first))))
            if iteration >= 2:
                details.append(detail_ms)
        if iteration >= 2:
            warm.append(latency)
            incremental.append(delta)
        a = time.perf_counter_ns()
        state = server.snapshot()
        b = time.perf_counter_ns()
        safe = clean(state)
        c = time.perf_counter_ns()
        encoded = wire_bytes(safe)
        d = time.perf_counter_ns()
        if iteration >= 2:
            for k, ns in zip(samples, (b - a, c - b, d - c, d - a)):
                samples[k].append(ns / 1e6)
    assert len(state["hosts"]) == profiles
    assert sum(len(h.get("fleet", {}).get("containers", [])) for h in state["hosts"]) == workloads
    assert all(len(h["samples"]) == points for h in state["hosts"])
    assert state["reliability"]["pilot"]["valid_proof_trials"] == proof_pairs

    def stats(values):
        return {
            "median_ms": round(statistics.median(values), 3),
            "p95_ms": round(sorted(values)[math.ceil(len(values) * 0.95) - 1], 3),
        }

    changed = None
    if profiles == 16:
        root = servers._root(server.project)
        profile = servers.list_profiles(server.project)[0]
        record = servers._records(root, profile)
        times = []
        for iteration in range(REPEATS + 2):
            servers._failure(record, "synthetic-timeout", time.time_ns())
            body, duration = timed(lambda: server.overview.encode(known))
            rows = json.loads(body)["hosts"]
            assert rows[0]["refresh_failed"] and all(h.get("unchanged") for h in rows[1:])
            if iteration >= 2:
                times.append(duration)
        changed = dict(bytes=len(body), **stats(times))
    if "--check" in sys.argv and profiles == 16:
        assert len(overview_full) <= 500000 and stats(warm)["p95_ms"] <= 75
        assert len(changes) <= 10000 and stats(incremental)["p95_ms"] <= 25
        assert changed["bytes"] <= 50000 and changed["p95_ms"] <= 50
    return {
        "scenario": name,
        "bytes": len(encoded),
        "overview": dict(bytes=len(overview_full), cold_ms=round(cold, 3), **stats(warm)),
        "unchanged": dict(bytes=len(changes), **stats(incremental)),
        "one_source_failed": changed,
        "selected_history": dict(bytes=len(detail), **stats(details)) if first else None,
        **{key: stats(value) for key, value in samples.items()},
    }


def run(name, hosts=0, rows=0, points=0, pairs=0, legacy=False):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work).resolve()
        with patch.object(rehearsal, "PACKAGE_ROOT", root):
            server = new_console(root)
            if legacy:
                coordinator(root)
            elif hosts:
                fleet(root, hosts, rows, points)
            if pairs:
                trials(root, pairs)
            return measure(name, server, hosts, hosts * rows, points, pairs)


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "method": "Warm local reads, state construction + clean() + JSON bytes, no HTTP or rendering",
                "python": platform.python_version(),
                "platform": platform.system() + " " + platform.machine(),
                "iterations": REPEATS,
                "warmups": 2,
                "p95": "nearest rank",
                "scenarios": [
                    run("Empty console"),
                    run("One coordinator, 577 samples, no fleet", hosts=1, points=577, legacy=True),
                    run("16 profiles, 128 workloads each, one sample", 16, 128, 1),
                    run("16 profiles, 128 workloads each, 577 samples each", 16, 128, 577),
                    run("16 trial pairs, one 1 MiB log per attempt, no hosts", pairs=16),
                ],
            },
            indent=2,
        )
    )
