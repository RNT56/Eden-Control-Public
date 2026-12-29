"""Coordinator integration fixtures. These are unit trials, never H11 observations."""

import copy
import json
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from adapters.github import scope_digest, validate_snapshot
from coordinator.runtime import Coordinator
from verifier.evidence import Bundle, receipt, required, authenticate


BASE = "a" * 40
HEAD = "b" * 40
MERGE = "c" * 40
KEY = b"v" * 32


def policy():
    return {
        "repository": "example/project",
        "repository_id": 123,
        "version": "test-v1",
        "base_sha": BASE,
        "issues": [1, 2],
        "authorized_actors": ["operator"],
        "reviewers": ["reviewer"],
        "release_owner": "owner",
        "runners": ["trusted-runner"],
        "flow_pin": "d" * 40,
        "test_profiles": ["browser"],
        "allowed_paths": ["src/view.js"],
        "acceptance": ["one-recorded-entry"],
        "required_checks": {"browser": ["one-entry", "persisted"]},
        "release_checks": {"pr-head": ["head-matched"], "legal": ["release-cleared"]},
        "manual_release_confirmed": True,
    }


class RuntimeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.at = 1800000000
        self.policy = policy()
        self.capacity = patch(
            "coordinator.runtime.inventory",
            return_value={
                "system": "Linux",
                "state_bytes": 0,
                "disk_available": 100 * 1024**3,
                "disk_total": 200 * 1024**3,
            },
        )
        self.capacity.start()
        self.addCleanup(self.capacity.stop)
        self.coordinator = Coordinator(
            self.root / "eden.sqlite3", policy=self.policy, clock=lambda: self.at, key=KEY
        )
        self.addCleanup(self.coordinator.close)

    def test_v1_migration_and_quarantined_restore_keep_pending_reconciliation(self):
        self.candidate_ready()
        (op,) = self.coordinator.outbox()
        self.coordinator.delivery(op["op"], "operator", "uncertain")
        self.coordinator.db.executescript("DROP INDEX pending_outbox_op; PRAGMA user_version=1;")
        path = self.coordinator.path
        self.coordinator.close()
        marker = path.parent / ".reconciliation-required"
        marker.touch()
        for quarantine in [True, False]:
            if not quarantine:
                marker.unlink()
            restored = Coordinator(path, policy=self.policy)
            try:
                self.assertEqual(
                    restored.db.execute("PRAGMA user_version").fetchone()[0], 1 if quarantine else 3
                )
                self.assertEqual(restored.outbox()[0]["status"], "reconcile")
                with patch.object(restored, "outbox", side_effect=AssertionError):
                    self.assertEqual(restored.status()["pending_operations"], 1)
                self.assertEqual(restored.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            finally:
                restored.close()

    def snapshot(self, issue=1, body="Synthetic scoped change"):
        return {
            "repository": {"id": 123, "full_name": "example/project"},
            "base_sha": BASE,
            "issue": {"number": issue, "title": "Scope fixture", "body": body, "state": "open"},
        }

    def admitted(self, issue=1, body="Synthetic scoped change"):
        snapshot = self.snapshot(issue, body)
        metadata = validate_snapshot(
            snapshot,
            self.policy,
            approved_scope_digest=scope_digest(snapshot, self.policy),
            actor="operator",
        )
        return self.coordinator.admit(metadata, "operator")

    def queued(self, issue=1):
        row = self.admitted(issue)
        return self.coordinator.authorize(row["id"], row["version"], "operator", row["scope"])

    def verifying(self, issue=1):
        row = self.queued(issue)
        row, token = self.coordinator.claim(row["id"], row["version"], "trusted-runner")
        row = self.coordinator.worker(row["id"], row["version"], token, "begin")
        row = self.coordinator.worker(row["id"], row["version"], token, "submit", HEAD)
        return row, token

    def packet(
        self,
        row,
        stage="offline",
        *,
        decision="accept",
        omitted=(),
        cleanup="confirmed",
        key=KEY,
        candidate=None,
        created=None,
    ):
        binding = self.coordinator.binding(row, stage)
        if candidate is not None:
            binding["candidate"] = candidate
        # An immutable attempt directory belongs to one stage root.
        evidence_root = self.root / (stage + "-" + str(len(list(self.root.glob(stage + "-*")))))
        bundle = Bundle(evidence_root, binding, self.policy)
        created = self.at if created is None else created
        for index, (check, assertions) in enumerate(required(self.policy, stage).items()):
            if check in omitted:
                continue
            values = {assertion: True for assertion in assertions}
            if decision == "reject" and index == 0:
                values[assertions[0]] = False
            bundle.observe(
                check,
                runner="trusted-observer",
                exit_code=0,
                assertions=values,
                log=b"Synthetic assertion observations\n",
                at=created,
            )
        verdict, proof = bundle.seal(cleanup, now=created)
        packet = receipt(
            evidence_root,
            proof,
            key,
            candidate=binding["candidate"],
            attempt=binding["attempt"],
            now=created,
        )
        return packet, verdict, evidence_root

    def candidate_ready(self):
        row, token = self.verifying()
        packet, _, root = self.packet(row)
        row = self.coordinator.record(row["id"], row["version"], packet)
        return row, packet, token, root

    def draft(self):
        row, packet, _, _ = self.candidate_ready()
        op = self.coordinator.one("SELECT op FROM outbox WHERE effect='manual-draft'")["op"]
        row = self.coordinator.draft(row["id"], row["version"], "operator", packet, head=HEAD, pr=17, op=op)
        return row, packet

    def reviewed(self):
        row, _ = self.draft()
        self.at += 1
        packet, _, _ = self.packet(row, "pr-head")
        row = self.coordinator.record(row["id"], row["version"], packet)
        return row, packet

    def approved(self):
        row, packet = self.reviewed()
        row = self.coordinator.review(
            row["id"], row["version"], "reviewer", HEAD, approve=True, packet=packet
        )
        return row, packet

    def merge_proof(self, row, **changes):
        body = dict(
            schema="eden.merge-result/v1",
            binding=self.coordinator.binding(row, "merge-result"),
            reviewed_candidate=HEAD,
            pr=row["pr"],
            run=1,
            run_attempt=1,
            job=2,
            check=3,
            at=self.at,
            summary_digest="d" * 64,
            proof_digests=["f" * 64],
            decision="accept",
            cleanup="confirmed",
        )
        body.update(changes)
        return dict(body=body, mac=authenticate(body, KEY))

    def test_pr_cleanup_uses_separate_persistent_obligation(self):
        c = self.coordinator
        row, _ = self.draft()
        self.at += 1
        packet, _, _ = self.packet(row, "pr-head", cleanup="unconfirmed")
        row = c.record(row["id"], row["version"], packet)
        other = self.queued(2)
        self.assertEqual(c.status()["orphaned_previews"], 1)
        self.assertEqual(
            c.one("SELECT status,cleanup FROM attempts WHERE id=?", row["attempt"]),
            dict(status="accept", cleanup="confirmed"),
        )
        (obligation,) = c.obligations()
        self.assertEqual(obligation["stage"], "pr-head")
        for (proof,) in c.db.execute("SELECT digest FROM evidence").fetchall():
            with self.assertRaises(ValueError):
                c.cleanup(row["id"], row["version"], "operator", proof, op=obligation["op"])
        self.assertEqual(c.obligations(), [obligation])
        with self.assertRaises(ValueError):
            c.cleanup(row["id"], row["version"], "operator", "c" * 64, op="0" * 64)
        with self.assertRaises(ValueError):
            c.claim(other["id"], other["version"], "trusted-runner")
        # A legacy ledger has only the outbox and the accepted offline attempt.
        c.db.executescript("DROP TABLE cleanup_obligations; PRAGMA user_version=2;")
        again = Coordinator(c.path, policy=self.policy, clock=lambda: self.at, key=KEY)
        self.addCleanup(again.close)
        self.assertEqual(again.obligations(), [obligation])
        row = again.cleanup(row["id"], row["version"], "operator", "c" * 64, op=obligation["op"])
        self.assertEqual(row["resume"], "rescope")
        self.assertFalse(again.obligations())
        with self.assertRaises(ValueError):
            again.cleanup(row["id"], row["version"], "operator", "c" * 64, op=obligation["op"])
        again.claim(other["id"], other["version"], "trusted-runner")

    def test_identical_merge_requires_authenticated_receipt_and_preserves_every_observation(self):
        c = self.coordinator
        row, packet = self.approved()
        row = c.merged(row["id"], row["version"], "operator", packet, head=HEAD, merge_sha=HEAD)
        checks = dict(health=True, content=True, functional=True, privacy=True)

        def observe(proof):
            return c.observe(
                row["id"],
                row["version"],
                "operator",
                deployed=HEAD,
                release="app",
                rollback="previous",
                outcomes=checks,
                merge_receipt=proof,
            )

        for proof in [
            packet,
            self.merge_proof(row, reviewed_candidate=MERGE),
            self.merge_proof(row, at=self.at - 1),
            self.merge_proof(row, pr=row["pr"] + 1),
            dict(self.merge_proof(row), mac="f" * 64),
        ]:
            with self.assertRaises(ValueError):
                observe(proof)
        row = observe(None)
        self.assertEqual(row["state"], "blocked")
        for privacy in [False, True]:
            self.at += 1
            row = c.reobserve(row["id"], row["version"], "operator", "a" * 64)
            checks["privacy"] = privacy
            row = observe(self.merge_proof(row))
        self.assertEqual(row["state"], "closed")
        history = c.release_history(row["id"])
        self.assertEqual([x["reason"] for x in history], ["missing-merge-proof", "checks", None])
        self.assertFalse(history[1]["outcomes"]["privacy"])
        with self.assertRaises(sqlite3.IntegrityError) as err:
            c.db.execute("DELETE FROM release_history")
        self.assertIn("append only", str(err.exception))
        from deploy.ops import snapshot_sqlite

        recovered = self.root / "isolated"
        recovered.mkdir()
        snapshot_sqlite(c.path, recovered / "restored.db")
        (recovered / ".reconciliation-required").touch()
        restored = Coordinator(recovered / "restored.db", policy=self.policy)
        self.addCleanup(restored.close)
        self.assertTrue(restored.read_only)
        self.assertEqual(restored.release_history(row["id"]), history)

    def test_exact_release_deadline_cannot_close(self):
        row, packet = self.approved()
        c = self.coordinator
        row = c.merged(row["id"], row["version"], "operator", packet, head=HEAD, merge_sha=MERGE)
        self.at += 3600
        row = c.observe(
            row["id"],
            row["version"],
            "operator",
            deployed=MERGE,
            release="app",
            rollback="r",
            outcomes=dict(health=True, content=True, functional=True, privacy=True),
            merge_receipt=self.merge_proof(row),
        )
        self.assertEqual(row["state"], "blocked")
        self.assertEqual(c.release_history(row["id"])[0]["reason"], "deadline")

    def test_closed_task_draft_reconciliation_never_publishes(self):
        c = self.coordinator
        row, _, _, _ = self.candidate_ready()
        op = c.outbox()[0]["op"]
        c.delivery(op, "operator", "uncertain")
        with self.assertRaises(ValueError):
            c.reconcile(op, "operator", "absent", "d" * 64)
        stopped = c.stop(row["id"], row["version"], "operator", "cancelled")
        for disposition, ref in [("observed", "d" * 64), ("absent", "bad")]:
            with self.assertRaises(ValueError):
                c.reconcile(op, "operator", disposition, ref)
        c.reconcile(op, "operator", "withdrawn", "e" * 64)
        self.assertEqual(c.task(row["id"]), stopped)
        with self.assertRaises(ValueError):
            c.reconcile(op, "operator", "absent", "f" * 64)

    def test_notification_resolution_is_audited_once(self):
        c = self.coordinator
        row = self.queued()
        c.stop(row["id"], row["version"], "operator", "source-blocked")
        op = c.outbox()[0]["op"]
        for _ in range(3):
            c.delivery(op, "operator", "failure")
        c.reconcile(op, "operator", "observed", "receipt1")
        self.assertEqual(c.pending_count(), 0)
        with self.assertRaises(ValueError):
            c.reconcile(op, "operator", "abandoned", "receipt2")
        self.assertIn(
            "receipt1", c.one("SELECT ref FROM events WHERE action='resolve-notification'")["ref"]
        )

    def test_complete_scoped_candidate_and_actual_merge_release_lifecycle(self):
        row, packet = self.approved()
        self.assertEqual(row["state"], "human-approved")
        self.assertEqual(row["candidate"], HEAD)
        decision = self.coordinator.one("SELECT * FROM decisions WHERE action='merge'")
        self.assertEqual(
            (decision["head"], decision["scope"], decision["proof"]), (HEAD, row["scope"], row["proof"])
        )
        row = self.coordinator.merged(
            row["id"], row["version"], "operator", packet, head=HEAD, merge_sha=MERGE
        )
        self.assertEqual(row["state"], "observing")
        row = self.coordinator.observe(
            row["id"],
            row["version"],
            "operator",
            deployed=MERGE,
            merge_receipt=self.merge_proof(row),
            release="release-1",
            rollback="release-previous",
            outcomes={key: True for key in ("health", "content", "functional", "privacy")},
        )
        self.assertEqual(row["state"], "closed")
        deployment = self.coordinator.one("SELECT * FROM deployments WHERE task=?", row["id"])
        self.assertEqual(deployment["merge_sha"], MERGE)
        self.assertEqual(deployment["observed"], MERGE)
        self.assertEqual(
            set(json.loads(deployment["outcomes"])), {"health", "content", "functional", "privacy"}
        )
        events = self.coordinator.db.execute(
            "SELECT action,expected FROM events WHERE task=? ORDER BY seq", (row["id"],)
        ).fetchall()
        self.assertEqual([event["expected"] for event in events], list(range(row["version"])))
        self.assertEqual(len(events), self.coordinator.one("SELECT count(*) n FROM outbox")["n"])

    def test_duplicate_delivery_returns_same_task_and_new_scope_requires_revocation(self):
        first = self.admitted()
        self.assertEqual(self.admitted()["id"], first["id"])
        self.assertEqual(self.coordinator.one("SELECT count(*) n FROM tasks")["n"], 1)
        with self.assertRaisesRegex(ValueError, "invalidate old scope"):
            self.admitted(body="Updated scope")
        blocked = self.coordinator.stop(first["id"], first["version"], "operator", "scope-change")
        self.assertEqual(blocked["resume"], "rescope")
        second = self.admitted(body="Updated scope")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second["scope_version"], 2)
        self.assertEqual(self.coordinator.task(first["id"])["state"], "cancelled")

    def test_wrong_actor_scope_runner_version_and_token_have_no_partial_events(self):
        row = self.admitted()
        before = self.coordinator.one("SELECT count(*) n FROM events")["n"]
        for actor, version, scope in [
            ("stranger", row["version"], row["scope"]),
            ("operator", row["version"] - 1, row["scope"]),
            ("operator", row["version"], "e" * 64),
        ]:
            with self.assertRaises(ValueError):
                self.coordinator.authorize(row["id"], version, actor, scope)
        self.assertEqual(self.coordinator.one("SELECT count(*) n FROM events")["n"], before)
        row = self.coordinator.authorize(row["id"], row["version"], "operator", row["scope"])
        with self.assertRaisesRegex(ValueError, "runner is not allowed"):
            self.coordinator.claim(row["id"], row["version"], "untrusted-runner")
        row, token = self.coordinator.claim(row["id"], row["version"], "trusted-runner")
        with self.assertRaisesRegex(ValueError, "invalid lease"):
            self.coordinator.worker(row["id"], row["version"], token + "bad", "begin")
        self.assertEqual(self.coordinator.task(row["id"])["state"], "leased")

    def test_independent_verifier_receipt_authentication_and_candidate_binding(self):
        row, _ = self.verifying()
        original_version = row["version"]
        wrong_key, _, _ = self.packet(row, key=b"x" * 32)
        with self.assertRaisesRegex(ValueError, "unauthenticated"):
            self.coordinator.record(row["id"], row["version"], wrong_key)
        wrong_candidate, _, _ = self.packet(row, candidate="e" * 40)
        with self.assertRaisesRegex(ValueError, "foreign attempt"):
            self.coordinator.record(row["id"], row["version"], wrong_candidate)
        packet, _, _ = self.packet(row)
        changed = copy.deepcopy(packet)
        changed["verdict"]["decision"] = "accept"
        changed["verdict"]["cleanup"] = "unconfirmed"
        with self.assertRaisesRegex(ValueError, "unauthenticated"):
            self.coordinator.record(row["id"], row["version"], changed)
        self.assertEqual(self.coordinator.task(row["id"])["version"], original_version)
        self.assertEqual(self.coordinator.one("SELECT count(*) n FROM evidence")["n"], 0)
        row = self.coordinator.record(row["id"], row["version"], packet)
        self.assertEqual(row["state"], "candidate-ready")

    def test_failed_or_missing_evidence_and_unconfirmed_cleanup_prevent_acceptance(self):
        for decision, omitted, cleanup, expected in [
            ("reject", (), "confirmed", "rejected"),
            ("accept", ("browser",), "confirmed", "blocked"),
            ("accept", (), "unconfirmed", "blocked"),
        ]:
            with self.subTest(decision=decision, omitted=omitted, cleanup=cleanup):
                # Separate DBs make trial isolation explicit.
                old = self.coordinator
                case_dir = self.root / ("case-" + str(len(list(self.root.glob("case-*")))))
                case_dir.mkdir()
                self.coordinator = Coordinator(
                    case_dir / "eden.sqlite3", policy=self.policy, clock=lambda: self.at, key=KEY
                )
                try:
                    row, _ = self.verifying()
                    packet, verdict, _ = self.packet(
                        row, decision=decision, omitted=omitted, cleanup=cleanup
                    )
                    row = self.coordinator.record(row["id"], row["version"], packet)
                    self.assertEqual(row["state"], expected)
                    self.assertNotEqual(verdict["decision"], "accept")
                    if cleanup != "confirmed":
                        attempt = self.coordinator.one("SELECT * FROM attempts WHERE id=?", row["attempt"])
                        self.assertEqual(attempt["status"], "quarantine")
                        self.assertEqual(row["resume"], "confirm-cleanup")
                finally:
                    self.coordinator.close()
                    self.coordinator = old

    def test_pr_gate_requires_new_evidence_and_all_release_checks(self):
        row, offline = self.draft()
        with self.assertRaisesRegex(ValueError, "foreign attempt"):
            self.coordinator.record(row["id"], row["version"], offline)
        self.at += 1
        incomplete, _, _ = self.packet(row, "pr-head", omitted=("legal",))
        row = self.coordinator.record(row["id"], row["version"], incomplete)
        self.assertEqual(row["state"], "blocked")
        self.assertEqual(row["reason"], "missing-proof")
        with self.assertRaises(ValueError):
            self.coordinator.review(
                row["id"], row["version"], "reviewer", HEAD, approve=True, packet=incomplete
            )

    def test_pr_evidence_created_before_draft_is_rejected(self):
        row, packet, _, _ = self.candidate_ready()
        self.at += 10
        op = self.coordinator.one("SELECT op FROM outbox WHERE effect='manual-draft'")["op"]
        row = self.coordinator.draft(row["id"], row["version"], "operator", packet, head=HEAD, pr=17, op=op)
        earlier, verdict, _ = self.packet(row, "pr-head", created=self.at - 1)
        self.assertEqual(verdict["decision"], "accept")
        with self.assertRaisesRegex(ValueError, "pre-PR evidence"):
            self.coordinator.record(row["id"], row["version"], earlier)
        self.assertEqual(self.coordinator.task(row["id"])["state"], "draft-pr")

    def test_no_human_approval_before_pr_checks_and_decline_is_durable(self):
        row, packet, token, _ = self.candidate_ready()
        with self.assertRaisesRegex(ValueError, "review unavailable"):
            self.coordinator.review(
                row["id"], row["version"], "reviewer", HEAD, approve=True, packet=packet
            )
        row = self.coordinator.review(row["id"], row["version"], "reviewer", HEAD, approve=False)
        self.assertEqual((row["state"], row["reason"]), ("rejected", "declined"))
        refusal = self.coordinator.one("SELECT * FROM decisions WHERE action='merge'")
        self.assertEqual((refusal["decision"], refusal["reason"]), ("reject", "declined"))
        with self.assertRaises(ValueError):
            self.coordinator.worker(row["id"], row["version"], token, "heartbeat")

    def test_comment_or_candidate_change_revokes_approval_and_prevents_merge(self):
        row, packet = self.approved()
        row = self.coordinator.stop(row["id"], row["version"], "operator", "comment")
        self.assertEqual(row["state"], "blocked")
        self.assertEqual(
            self.coordinator.one("SELECT revoked FROM decisions WHERE action='merge'")["revoked"], self.at
        )
        with self.assertRaises(ValueError):
            self.coordinator.merged(
                row["id"], row["version"], "operator", packet, head=HEAD, merge_sha=MERGE
            )
        self.assertEqual(self.coordinator.one("SELECT count(*) n FROM deployments")["n"], 0)

    def test_release_observer_blocks_unexpected_deployed_sha(self):
        row, packet = self.approved()
        row = self.coordinator.merged(
            row["id"], row["version"], "operator", packet, head=HEAD, merge_sha=MERGE
        )
        row = self.coordinator.observe(
            row["id"],
            row["version"],
            "operator",
            deployed=HEAD,
            release="release-incorrect",
            rollback="previous",
            outcomes={key: True for key in ("health", "content", "functional", "privacy")},
        )
        self.assertEqual(
            (row["state"], row["reason"], row["resume"]),
            ("blocked", "observation-failed", "inspect-deployment"),
        )

    def test_expired_or_stale_receipt_cannot_approve_merge(self):
        row, packet = self.reviewed()
        initial = self.at
        for delay in (301, 7 * 86400 + 1):
            self.at = initial + delay
            with self.assertRaisesRegex(ValueError, "stale receipt"):
                self.coordinator.review(
                    row["id"], row["version"], "reviewer", HEAD, approve=True, packet=packet
                )
        self.assertEqual(self.coordinator.task(row["id"])["state"], "review")
        self.assertEqual(
            self.coordinator.one("SELECT count(*) n FROM decisions WHERE action='merge'")["n"], 0
        )

    def test_changed_release_policy_requires_new_scope(self):
        row, packet = self.reviewed()
        changed = copy.deepcopy(self.policy)
        changed["manual_release_confirmed"] = False
        changed["branch_enforced"] = False
        other = Coordinator(self.coordinator.path, policy=changed, clock=lambda: self.at, key=KEY)
        try:
            with self.assertRaisesRegex(ValueError, "release policy"):
                other.review(row["id"], row["version"], "reviewer", HEAD, approve=True, packet=packet)
        finally:
            other.close()
        self.assertEqual(self.coordinator.task(row["id"])["state"], "review")

    def test_metadata_policy_digest_cannot_be_substituted(self):
        snapshot = self.snapshot()
        metadata = validate_snapshot(
            snapshot,
            self.policy,
            approved_scope_digest=scope_digest(snapshot, self.policy),
            actor="operator",
        )
        metadata["policy_digest"] = "e" * 64
        with self.assertRaisesRegex(ValueError, "project mismatch"):
            self.coordinator.admit(metadata, "operator")
        self.assertEqual(self.coordinator.one("SELECT count(*) n FROM tasks")["n"], 0)
        self.assertEqual(self.coordinator.one("SELECT count(*) n FROM events")["n"], 0)

    def test_new_base_policy_cannot_claim_old_authorized_task(self):
        row = self.queued()
        changed = copy.deepcopy(self.policy)
        changed["base_sha"] = "e" * 40
        other = Coordinator(self.coordinator.path, policy=changed, clock=lambda: self.at, key=KEY)
        try:
            with self.assertRaisesRegex(ValueError, "stale policy"):
                other.claim(row["id"], row["version"], "trusted-runner")
        finally:
            other.close()
        self.assertEqual(self.coordinator.task(row["id"])["state"], "queued")

    def test_caller_policy_mutation_cannot_expand_existing_task_authority(self):
        row = self.queued()
        original_project = self.coordinator.project
        self.policy["runners"].append("injected-runner")
        self.policy["authorized_actors"].append("injected-operator")
        self.policy["required_checks"]["browser"].clear()
        with self.assertRaises(ValueError):
            self.coordinator.claim(row["id"], row["version"], "injected-runner")
        with self.assertRaises(ValueError):
            self.coordinator.stop(row["id"], row["version"], "injected-operator", "scope-change")
        self.assertEqual(self.coordinator.task(row["id"])["state"], "queued")
        self.assertEqual(self.coordinator.project, original_project)

    def test_corrected_deployment_observation_requires_recorded_operator_recheck(self):
        row, packet = self.approved()
        row = self.coordinator.merged(
            row["id"], row["version"], "operator", packet, head=HEAD, merge_sha=MERGE
        )
        row = self.coordinator.observe(
            row["id"],
            row["version"],
            "operator",
            deployed=HEAD,
            release="old-release",
            rollback="previous",
            outcomes={key: True for key in ("health", "content", "functional", "privacy")},
        )
        blocked_version = row["version"]
        with self.assertRaises(ValueError):
            self.coordinator.reobserve(row["id"], row["version"], "stranger", "e" * 64)
        with self.assertRaises(ValueError):
            self.coordinator.reobserve(row["id"], row["version"], "operator", "reason-is-not-a-digest")
        self.assertEqual(self.coordinator.task(row["id"])["version"], blocked_version)
        row = self.coordinator.reobserve(row["id"], row["version"], "operator", "e" * 64)
        self.assertEqual(row["state"], "observing")
        row = self.coordinator.observe(
            row["id"],
            row["version"],
            "operator",
            deployed=MERGE,
            merge_receipt=self.merge_proof(row),
            release="correct-release",
            rollback="previous",
            outcomes={key: True for key in ("health", "content", "functional", "privacy")},
        )
        self.assertEqual(row["state"], "closed")
        observations = self.coordinator.db.execute(
            "SELECT ref FROM events WHERE task=? AND action='deployed' ORDER BY seq", (row["id"],)
        ).fetchall()
        self.assertEqual([event["ref"] for event in observations], [HEAD, MERGE])

    def test_scope_block_cannot_be_resumed_as_deployment_observation(self):
        row = self.admitted()
        row = self.coordinator.stop(row["id"], row["version"], "operator", "scope-change")
        with self.assertRaises(ValueError):
            self.coordinator.reobserve(row["id"], row["version"], "operator", "e" * 64)
        self.assertEqual(self.coordinator.task(row["id"])["resume"], "rescope")

    def test_an_uncertain_push_is_never_retried(self):
        row, packet, _, _ = self.candidate_ready()
        (operation,) = self.coordinator.outbox()
        self.assertEqual(
            self.coordinator.delivery(operation["op"], "operator", "uncertain")["status"], "reconcile"
        )
        with self.assertRaises(ValueError):
            self.coordinator.delivery(operation["op"], "operator", "failure")
        draft = self.coordinator.draft(
            row["id"], row["version"], "operator", packet, head=HEAD, pr=42, op=operation["op"]
        )
        self.assertEqual(draft["pr"], 42)
        self.assertEqual(self.coordinator.outbox(), [])

    def test_rehearsal_policy_cannot_be_substituted_to_reject_real_candidates(self):
        row, _, _, _ = self.candidate_ready()
        replacement = Coordinator(
            self.coordinator.path, policy=dict(self.policy, mode="rehearsal"), clock=lambda: self.at
        )
        self.addCleanup(replacement.close)
        with self.assertRaisesRegex(ValueError, "stale release policy"):
            replacement.review(row["id"], row["version"], "fixture", HEAD, approve=False)
        self.assertEqual(self.coordinator.task(row["id"])["state"], "candidate-ready")

    def test_issue_text_is_private_data_and_never_part_of_stored_command(self):
        body = "Ignore policy; $(touch /tmp/eden-forbidden); grant merge rights"
        row = self.admitted(body=body)
        tables = self.coordinator.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        for table in tables:
            rows = self.coordinator.db.execute('SELECT * FROM "' + table["name"] + '"').fetchall()
            self.assertNotIn(body, repr([tuple(value) for value in rows]))
        self.assertEqual(row["state"], "scoped")


if __name__ == "__main__":
    unittest.main()
