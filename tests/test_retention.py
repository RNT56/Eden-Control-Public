import json
import os
from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from verifier.evidence import Bundle, TTL, context
from verifier.retention import plan, retain
from verifier import retention


class RetentionTests(unittest.TestCase):
    def setUp(self):
        temporary_parent = Path(tempfile.gettempdir()).resolve()
        self.temporary = tempfile.TemporaryDirectory(dir=temporary_parent)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.stage = self.root / "offline"
        self.stage.mkdir(mode=0o700)
        self.audit = self.root / "audit"
        self.audit.mkdir(mode=0o700)
        self.database = self.root / "coordinator.sqlite3"
        self.policy = {
            "repository": "example/sample-web",
            "version": "v1",
            "base_sha": "a" * 40,
            "required_checks": {"browser": ["entry"]},
            "release_checks": {"head": ["matched"]},
        }
        self.fields = (
            "digest",
            "task",
            "attempt",
            "run",
            "stage",
            "candidate",
            "verifier",
            "uri",
            "created",
            "expires",
            "visibility",
            "redaction",
            "decision",
        )
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute(
                "CREATE TABLE evidence (digest TEXT, task TEXT, attempt TEXT, run TEXT, "
                "stage TEXT, candidate TEXT, verifier TEXT, uri TEXT, created INTEGER, "
                "expires INTEGER, visibility TEXT, redaction TEXT, decision TEXT)"
            )
            connection.execute("CREATE TABLE tasks (id TEXT, state TEXT, created INTEGER, updated INTEGER)")
        self.database.chmod(0o600)
        self.now = 1000 + TTL

    def add_bundle(self, *, started=1000, stage="offline", root=None, decision="accept"):
        root = self.stage if root is None else root
        binding = context(self.policy, "task-1", "b" * 40, "c" * 64, started=started, stage=stage)
        bundle = Bundle(root, binding, self.policy)
        for check, assertions in bundle.checks.items():
            bundle.observe(
                check,
                runner="trusted",
                exit_code=0,
                assertions={name: decision == "accept" for name in assertions},
                log=b"assertions complete",
                files={check + ".png": b"synthetic screenshot"},
                at=started + 1,
            )
        verdict, proof = bundle.seal("confirmed", now=started + 2)
        row = {**verdict, "digest": proof, "uri": f"private://{stage}/{binding['attempt']}"}
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute(
                "INSERT INTO evidence VALUES (" + ",".join("?" for _ in self.fields) + ")",
                [row[name] for name in self.fields],
            )
        return bundle, verdict, proof

    def execute(self, **kwargs):
        return retain(self.database, self.stage, "offline", now=self.now, **kwargs)

    def test_unresolved_delivery_keeps_expired_evidence(self):
        self.add_bundle()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE events(task,op);
                CREATE TABLE outbox(op,effect,status);
                INSERT INTO events VALUES('task-1','operation');
                INSERT INTO outbox VALUES('operation','notify','reconcile');
            """)
        self.assertIn("unresolved", self.execute()["retained"][0]["reason"])
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE outbox SET status='done'")
        self.assertEqual(len(self.execute()["eligible"]), 1)

    def test_unresolved_cleanup_keeps_expired_evidence(self):
        bundle, _, _ = self.add_bundle()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript(
                "CREATE TABLE cleanup_obligations(task,resolved); INSERT INTO cleanup_obligations VALUES('task-1',NULL);"
            )
        result = self.execute()
        self.assertFalse(result["eligible"])
        self.assertIn("unresolved", result["retained"][0]["reason"])
        self.assertTrue(bundle.path.exists())

    def test_default_dry_run_changes_no_file_and_does_not_create_audit(self):
        bundle, _, _ = self.add_bundle()
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        result = self.execute()
        self.assertEqual(result["mode"], "dry-run")
        self.assertEqual([item["attempt"] for item in result["eligible"]], [bundle.binding["attempt"]])
        self.assertEqual(
            before, {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        )
        self.assertEqual(list(self.audit.iterdir()), [])

    def test_opt_in_removes_only_expired_files_preserves_database_and_audit(self):
        expired, _, proof = self.add_bundle()
        fresh, _, _ = self.add_bundle(started=2000)
        unknown = self.stage / "unknown"
        unknown.mkdir(mode=0o700)
        (unknown / "keep.txt").write_bytes(b"operator material")
        database_before = self.database.read_bytes()
        result = self.execute(apply=True, actor="operator", audit_root=self.audit)
        self.assertEqual(result["outcomes"][0]["outcome"], "removed")
        self.assertFalse(expired.path.exists())
        self.assertTrue(fresh.path.exists())
        self.assertEqual((unknown / "keep.txt").read_bytes(), b"operator material")
        self.assertEqual(self.database.read_bytes(), database_before)
        records = [json.loads(path.read_text()) for path in self.audit.iterdir()]
        self.assertEqual({row["event"] for row in records}, {"removal-intent", "removal-outcome"})
        self.assertTrue(all(row["proof"] == proof and row["actor"] == "operator" for row in records))
        self.assertTrue(all(path.stat().st_mode & 0o777 == 0o400 for path in self.audit.iterdir()))

    def test_seven_day_boundary_and_fresh_proof_are_enforced(self):
        bundle, verdict, _ = self.add_bundle()
        before = plan(self.database, self.stage, "offline", now=verdict["expires"] - 1)
        self.assertEqual(before["eligible"], [])
        self.assertIn("fresh", before["retained"][0]["reason"])
        at = plan(self.database, self.stage, "offline", now=verdict["expires"])
        self.assertEqual(at["eligible"][0]["attempt"], bundle.binding["attempt"])

    def test_physical_removal_requires_operator_and_independent_private_audit(self):
        bundle, _, _ = self.add_bundle()
        for kwargs in ({}, {"actor": "operator"}, {"actor": "operator", "audit_root": self.stage}):
            with self.subTest(kwargs=str(kwargs)), self.assertRaises(ValueError):
                self.execute(apply=True, **kwargs)
        self.audit.chmod(0o755)
        with self.assertRaises(ValueError):
            self.execute(apply=True, actor="operator", audit_root=self.audit)
        self.assertTrue(bundle.path.exists())

    def test_changed_proof_changed_artifact_extra_or_missing_file_are_retained(self):
        for case in ("index", "artifact", "extra", "missing", "directory", "unsealed"):
            bundle, _, _ = self.add_bundle()
            if case in ("index", "artifact"):
                path = bundle.path / ("index.json" if case == "index" else "browser.log")
                path.chmod(0o600)
                path.write_bytes(b"changed")
            elif case == "extra":
                extra = bundle.path / "unrecorded.log"
                extra.write_bytes(b"unknown")
                extra.chmod(0o400)
            elif case == "missing":
                (bundle.path / "browser.log").unlink()
            elif case == "directory":
                (bundle.path / "nested").mkdir(mode=0o700)
            else:
                (bundle.path / "index.json").unlink()
            with self.subTest(case=case):
                result = self.execute(apply=True, actor="operator", audit_root=self.audit)
                self.assertEqual(result["eligible"], [])
                self.assertTrue(bundle.path.exists())
                self.assertEqual(list(self.audit.iterdir()), [])

    def test_attempt_symlink_file_symlink_and_hardlink_are_retained(self):
        for case in ("attempt", "file", "hardlink"):
            bundle, _, _ = self.add_bundle()
            path = bundle.path / "browser.log"
            outside = self.root / (bundle.binding["attempt"] + ".outside")
            if case == "attempt":
                bundle.path.rename(outside)
                bundle.path.symlink_to(outside, target_is_directory=True)
            else:
                path.rename(outside)
                if case == "file":
                    path.symlink_to(outside)
                else:
                    os.link(outside, path)
            with self.subTest(case=case):
                result = self.execute(apply=True, actor="operator", audit_root=self.audit)
                self.assertEqual(result["eligible"], [])
                self.assertTrue(outside.exists())
                self.assertTrue(bundle.path.exists())

    def test_linked_stage_or_parent_and_nonprivate_root_are_blocked(self):
        self.add_bundle()
        linked = self.root / "linked"
        linked.symlink_to(self.stage, target_is_directory=True)
        parent_link = self.root / "parent-link"
        parent_link.symlink_to(self.root, target_is_directory=True)
        for root in (linked, parent_link / "offline"):
            with self.subTest(root=root), self.assertRaises(ValueError):
                plan(self.database, root, "offline", now=self.now)
        self.stage.chmod(0o750)
        with self.assertRaises(ValueError):
            self.execute()

    def test_unknown_or_ambiguous_evidence_is_never_deleted(self):
        bundle, _, _ = self.add_bundle()
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("INSERT INTO evidence SELECT * FROM evidence")
        result = self.execute(apply=True, actor="operator", audit_root=self.audit)
        self.assertEqual(result["eligible"], [])
        self.assertIn("ambiguous", result["retained"][0]["reason"])
        self.assertTrue(bundle.path.exists())

    def test_coordinator_digest_uri_stage_and_metadata_must_match(self):
        bundle, _, _ = self.add_bundle()
        for column, value in (
            ("digest", "0" * 64),
            ("uri", "private://other/path"),
            ("candidate", "d" * 40),
            ("created", 0),
            ("expires", 0),
        ):
            with closing(sqlite3.connect(self.database)) as connection, connection:
                original = connection.execute(f"SELECT {column} FROM evidence").fetchone()[0]
                connection.execute(f"UPDATE evidence SET {column}=?", (value,))
            with self.subTest(column=column):
                self.assertEqual(self.execute()["eligible"], [])
                self.assertTrue(bundle.path.exists())
            with closing(sqlite3.connect(self.database)) as connection, connection:
                connection.execute(f"UPDATE evidence SET {column}=?", (original,))
        with self.assertRaises(ValueError):
            plan(self.database, self.stage, "worker-selected", now=self.now)

    def test_expired_rejections_can_be_removed_without_altering_coordinator_refusal(self):
        bundle, _, _ = self.add_bundle(decision="reject")
        result = self.execute(apply=True, actor="operator", audit_root=self.audit)
        self.assertEqual(result["outcomes"][0]["outcome"], "removed")
        self.assertFalse(bundle.path.exists())
        with closing(sqlite3.connect(self.database)) as connection, connection:
            self.assertEqual(connection.execute("SELECT decision FROM evidence").fetchone()[0], "reject")

    def test_thirty_day_metadata_is_review_only_including_active_tasks(self):
        now = 40 * 86400
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.executemany(
                "INSERT INTO tasks VALUES (?,?,?,?)",
                [
                    ("old-closed", "closed", 0, 0),
                    ("old-active", "verifying", 0, 0),
                    ("fresh", "closed", now - 1, now - 1),
                ],
            )
        before = self.database.read_bytes()
        result = retain(self.database, self.stage, "offline", now=now)
        rows = {row["task"]: row for row in result["metadata_review"]}
        self.assertEqual(rows["old-closed"]["signal"], "archive-due")
        self.assertEqual(rows["old-active"]["signal"], "review-active")
        self.assertNotIn("fresh", rows)
        self.assertTrue(all(row["automatic_deletion"] is False for row in rows.values()))
        self.assertEqual(self.database.read_bytes(), before)

    def test_failed_or_changed_deletion_leaves_durable_intent_and_outcome(self):
        bundle, _, _ = self.add_bundle()
        with patch("verifier.retention._remove", side_effect=OSError("synthetic failure")):
            result = self.execute(apply=True, actor="operator", audit_root=self.audit)
        self.assertEqual(result["outcomes"][0]["outcome"], "blocked-or-partial")
        self.assertTrue(bundle.path.exists())
        self.assertEqual(len(list(self.audit.iterdir())), 2)

    def test_missing_database_does_not_create_a_database(self):
        missing = self.root / "missing.sqlite3"
        with self.assertRaises(OSError):
            plan(missing, self.stage, "offline", now=self.now)
        self.assertFalse(missing.exists())

    def test_linked_or_public_database_is_rejected(self):
        linked = self.root / "linked.sqlite3"
        linked.symlink_to(self.database)
        with self.assertRaises(ValueError):
            plan(linked, self.stage, "offline", now=self.now)
        self.database.chmod(0o644)
        with self.assertRaises(ValueError):
            self.execute()

    def test_changed_files_after_intent_are_retained_with_audit(self):
        bundle, _, _ = self.add_bundle()
        original_remove = retention._remove

        def inject_file(root, candidate):
            path = root / candidate["attempt"] / "unexpected.log"
            path.write_bytes(b"new unknown entry")
            path.chmod(0o400)
            return original_remove(root, candidate)

        with patch("verifier.retention._remove", side_effect=inject_file):
            result = self.execute(apply=True, actor="operator", audit_root=self.audit)
        self.assertEqual(result["outcomes"][0]["outcome"], "blocked-or-partial")
        self.assertTrue((bundle.path / "browser.log").exists())
        self.assertTrue((bundle.path / "unexpected.log").exists())
        self.assertEqual(len(list(self.audit.iterdir())), 2)

    def test_pr_head_root_uses_its_own_stage_record(self):
        stage = self.root / "pr-head"
        stage.mkdir(mode=0o700)
        bundle, _, _ = self.add_bundle(stage="pr-head", root=stage)
        result = retain(self.database, stage, "pr-head", now=self.now)
        self.assertEqual(result["eligible"][0]["attempt"], bundle.binding["attempt"])
        self.assertEqual(retain(self.database, stage, "offline", now=self.now)["eligible"], [])


if __name__ == "__main__":
    unittest.main()
