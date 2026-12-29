"""Loss-of-worker, expiry, outbox reconciliation, pause and recovery rehearsals."""

import json
from pathlib import Path
import tempfile
import unittest

from adapters.github import scope_digest, validate_snapshot
from coordinator.runtime import Coordinator
from deploy.ops import GIB, snapshot_sqlite
from tests.test_runtime import policy, BASE, HEAD


class OperationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.at = 1800000000
        self.policy = policy()
        self.policy["issues"] = list(range(1, 8))
        self.capacity = {
            "system": "Linux",
            "state_bytes": 0,
            "disk_total": 100 * GIB,
            "disk_available": 70 * GIB,
        }
        self.c = Coordinator(
            self.root / "live/eden.sqlite3",
            policy=self.policy,
            clock=lambda: self.at,
            capacity=lambda path: self.capacity,
        )
        self.addCleanup(self.c.close)

    def queue(self, issue=1):
        snapshot = {
            "repository": {"id": 123, "full_name": "example/project"},
            "base_sha": BASE,
            "issue": {"number": issue, "state": "open", "title": "A", "body": "B"},
        }
        admitted = validate_snapshot(
            snapshot,
            self.policy,
            approved_scope_digest=scope_digest(snapshot, self.policy),
            actor="operator",
        )
        row = self.c.admit(admitted, "operator")
        return self.c.authorize(row["id"], row["version"], "operator", row["scope"])

    def claim(self, row):
        return self.c.claim(row["id"], row["version"], "trusted-runner")

    def test_expired_worker_quarantines_all_compute_until_cleanup_then_single_retry(self):
        row, token = self.claim(self.queue())
        next_job = self.queue(2)
        self.at += 30
        row = self.c.worker(row["id"], row["version"], token, "heartbeat")
        self.at += 89
        self.assertEqual(self.c.tick(), [])
        self.at += 1
        with self.assertRaises(ValueError):
            self.c.worker(row["id"], row["version"], token, "begin")
        (blocked,) = self.c.tick()
        self.assertEqual(blocked["reason"], "worker-lost")
        self.assertEqual(self.c.status()["orphaned_previews"], 1)
        with self.assertRaises(ValueError):
            self.claim(next_job)
        queued = self.c.cleanup(blocked["id"], blocked["version"], "operator", "c" * 64)
        self.assertEqual(queued["state"], "queued")
        retried, new_token = self.claim(queued)
        self.assertNotEqual(token, new_token)
        self.assertNotEqual(retried["attempt"], row["attempt"])
        with self.assertRaises(ValueError):
            self.c.worker(row["id"], retried["version"], token, "begin")
        self.at += 91
        (blocked,) = self.c.tick()
        stopped = self.c.cleanup(blocked["id"], blocked["version"], "operator", "a" * 64)
        self.assertEqual(stopped["state"], "blocked")
        self.assertEqual(self.c.status()["orphaned_previews"], 0)
        self.claim(next_job)

    def test_heartbeat_cannot_extend_budget(self):
        row, token = self.claim(self.queue())
        for _ in range(89):
            self.at += 30
            row = self.c.worker(row["id"], row["version"], token, "heartbeat")
        self.at += 30
        (blocked,) = self.c.tick()
        self.assertEqual(blocked["reason"], "timeout")
        self.assertEqual(
            self.c.cleanup(row["id"], blocked["version"], "operator", "b" * 64)["state"], "blocked"
        )

    def test_kill_switch_revokes_lease_prevents_readmission_and_preserves_audit(self):
        row, token = self.claim(self.queue())
        self.c.switch("operator", publication=False)
        self.assertEqual(self.c.status()["admission"], "enabled")
        self.c.switch("operator", admission=False, publication=False, cancel=True)
        self.assertEqual(self.c.task(row["id"])["state"], "cancelled")
        with self.assertRaises(ValueError):
            self.c.worker(row["id"], row["version"], token, "submit", HEAD)
        with self.assertRaises(ValueError):
            self.queue(2)
        (op,) = self.c.outbox()
        self.assertEqual(op["effect"], "cancel-cleanup")
        self.assertEqual(self.c.delivery(op["op"], "operator", "uncertain")["status"], "reconcile")
        with self.assertRaises(ValueError):
            self.c.delivery(op["op"], "operator", "failure")
        self.assertEqual(self.c.one("SELECT count(*) n FROM tasks")["n"], 1)

    def test_safe_notification_retries_are_bounded(self):
        row = self.queue()
        self.c.stop(row["id"], row["version"], "operator", "source-blocked")
        (op,) = self.c.outbox()
        for status in ("pending", "pending", "reconcile"):
            self.assertEqual(self.c.delivery(op["op"], "operator", "failure")["status"], status)
        self.assertEqual(self.c.outbox()[0]["retries"], 3)

    def test_rescope_preserves_queue_limit_when_five_slots_are_occupied(self):
        row = self.queue()
        for i in range(2, 6):
            self.queue(i)
        self.c.stop(row["id"], row["version"], "operator", "scope-change")
        snapshot = {
            "repository": {"id": 123, "full_name": "example/project"},
            "base_sha": BASE,
            "issue": {"number": 1, "state": "open", "title": "A", "body": "Changed"},
        }
        admitted = validate_snapshot(
            snapshot,
            self.policy,
            approved_scope_digest=scope_digest(snapshot, self.policy),
            actor="operator",
        )
        self.assertEqual(self.c.admit(admitted, "operator")["scope_version"], 2)
        with self.assertRaises(ValueError):
            self.queue(6)

    def test_disk_reserve_and_queue_capacity_block_admission(self):
        for available, budget in [(19 * GIB, 0), (70 * GIB, 2 * GIB)]:
            self.capacity.update(disk_available=available, state_bytes=budget)
            with self.assertRaises(ValueError):
                self.queue()
        self.capacity.update(disk_available=70 * GIB, state_bytes=0)
        for i in range(1, 6):
            self.queue(i)
        with self.assertRaises(ValueError):
            self.queue(6)

    def test_restored_or_canary_databases_cannot_replay_or_accept_commands(self):
        self.queue()
        target = self.root / "restore"
        target.mkdir()
        copy = target / "snapshot.sqlite"
        snapshot_sqlite(self.c.path, copy)
        (target / ".reconciliation-required").write_text(json.dumps({"read_only": True}))
        for path, read_only in ((copy, False), (self.c.path, True)):
            recovered = Coordinator(path, policy=self.policy, read_only=read_only)
            self.addCleanup(recovered.close)
            self.assertEqual(recovered.tick(), [])
            self.assertEqual(recovered.status()["admission"], "disabled")
            self.assertEqual(recovered.status()["publication"], "disabled")
            with self.assertRaises(ValueError):
                recovered.switch("operator", publication=True)
            self.assertEqual(recovered.status()["counts"], {"queued": 1})


if __name__ == "__main__":
    unittest.main()
