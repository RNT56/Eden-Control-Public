"""Measure the pending count portion of Coordinator.status on a synthetic SQLite database.

Run from the Eden-Control repository. The workload only exists in a disposable
database. No real ledger or task is opened.
"""

import json
from pathlib import Path
import sqlite3
import statistics
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path.cwd()))
from coordinator.runtime import Coordinator  # noqa: E402

COUNT = """
SELECT count(*) FROM outbox o
JOIN events e ON e.op=o.op
WHERE o.status != 'done'
"""


def measure(read):
    values = []
    for i in range(33):
        begin = time.perf_counter_ns()
        count = read()
        elapsed = (time.perf_counter_ns() - begin) / 1e6
        assert count == 3, count
        if i >= 2:
            values.append(elapsed)
    return round(statistics.median(values), 4)


def run(directory):
    coordinator = Coordinator(directory / "bench.sqlite3")
    db = coordinator.db
    try:
        # Keep the number of pending and reconcile operations fixed as audit history grows.
        with db:
            db.execute("BEGIN")
            db.executemany(
                "INSERT INTO events(op, action, actor, at) VALUES (?, 'fixture','test',?)",
                ((f"{i:064x}", i) for i in range(100003)),
            )
            db.execute("""INSERT INTO outbox(op, effect, status, at)
                          SELECT op, 'notify', CASE WHEN at < 100000 THEN 'done'
                          WHEN at = 100000 THEN 'reconcile' ELSE 'pending' END, at FROM events""")

        def aggregate():
            return db.execute(COUNT).fetchone()[0]

        indexed_count = measure(coordinator.pending_count)
        if "--check" in sys.argv:
            assert indexed_count < 1, "Pending count exceeded the one millisecond budget"
        plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + COUNT)]
        assert any("pending_outbox_op" in row for row in plan)
        db.execute("DROP INDEX pending_outbox_op")
        results = {
            "sqlite": sqlite3.sqlite_version,
            "method": "Median ms for a warm pending count, 31 reads, 100000 done, 2 pending, 1 reconcile",
            "existing_list_ms": measure(lambda: len(coordinator.outbox())),
            "count_ms": measure(aggregate),
            "indexed_count_ms": indexed_count,
            "indexed_query_plan": plan,
        }
        return results
    finally:
        coordinator.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        print(json.dumps(run(Path(work).resolve()), indent=2))
