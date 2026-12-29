import copy
import os
from pathlib import Path
import shutil
from contextlib import closing
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import ops


class AdmissionTests(unittest.TestCase):
    def baseline(self):
        sample = {
            "schema": "eden.host-inventory/v1",
            "system": "Linux",
            "at": 100000,
            "disk_total": 100 * ops.GIB,
            "disk_available": 40 * ops.GIB,
            "memory": {"MemAvailable": 3 * ops.GIB},
            "state_bytes": 1024,
            "inode_total": 1000000,
            "inode_available": 100000,
        }
        records = {
            key: {"status": "verified", "actor": "operator", "at": 100000, "evidence_sha256": "a" * 64}
            for key in (
                "local_pilot",
                "sample_recovery",
                "database_recovery",
                "offhost_encrypted_backup",
                "recovery_access",
                "private_access",
                "service_isolation",
                "proxy_inventory",
                "deploy_locks_inventory",
                "alert_delivery",
                "external_observer",
            )
        }
        attestations = {
            "peak_overlap": {
                "observed": True,
                "required_workloads": ["application", "backup", "build"],
                "definition_sha256": "d" * 64,
                "peak_disk_increment_bytes": ops.GIB,
                "min_available_memory_bytes": 2 * ops.GIB,
            },
            "records": records,
        }
        return sample, attestations

    def test_capacity_requires_reviewed_distinct_workloads_and_definition_digest(self):
        for names, digest in (
            ([], "d" * 64),
            (["a", "b"], "d" * 64),
            (["a", "b", "b"], "d" * 64),
            (["a", "b", "-option"], "d" * 64),
            (["a", "b", "c"], None),
            (["a", "b", "c"], "not-a-digest"),
        ):
            sample, records = self.baseline()
            records["peak_overlap"].update(required_workloads=names, definition_sha256=digest)
            with self.subTest(names=names, digest=digest):
                self.assertEqual("blocked", ops.preflight(sample, records, 100000)["decision"])

    def test_capacity_includes_full_state_data_and_memory_reserve(self):
        sample, records = self.baseline()
        self.assertEqual("canary-ready", ops.preflight(sample, records, 100000)["decision"])
        sample["disk_available"] = 21 * ops.GIB
        self.assertEqual("blocked", ops.preflight(sample, records, 100000)["decision"])
        sample["disk_available"] = 40 * ops.GIB
        sample["memory"]["MemAvailable"] = ops.GIB
        self.assertEqual("blocked", ops.preflight(sample, records, 100000)["decision"])

    def test_missing_recovery_and_stale_inventory_cannot_admit(self):
        sample, records = self.baseline()
        records["records"].pop("sample_recovery")
        verdict = ops.preflight(sample, records, 100901)
        self.assertEqual("blocked", verdict["decision"])
        self.assertTrue(any("sample_recovery" in reason for reason in verdict["failures"]))
        self.assertTrue(any("inventory older" in reason for reason in verdict["failures"]))

    def test_unmeasured_overlap_or_state_budget_blocks(self):
        sample, records = self.baseline()
        records["peak_overlap"]["observed"] = False
        sample["state_bytes"] = ops.STATE_BUDGET
        self.assertEqual("blocked", ops.preflight(sample, records, 100000)["decision"])

    def test_start_does_not_invoke_docker_without_prerequisites(self):
        with tempfile.TemporaryDirectory() as temporary:
            inventory = Path(temporary) / "inventory.json"
            attestations = Path(temporary) / "attestations.json"
            ops.atomic_json(inventory, {})
            ops.atomic_json(attestations, {})
            with patch("deploy.ops.subprocess.run") as run:
                self.assertEqual("blocked", ops.start_canary(inventory, attestations, "bad")["decision"])
                run.assert_not_called()


class WatchdogTests(unittest.TestCase):
    def sample(self):
        return dict(
            heartbeat_at=100000,
            backup_at=100000,
            restore_at=100000,
            disk_available=30 * ops.GIB,
            state_bytes=1024,
            blocked_queue_age_seconds=0,
            lease_age_seconds=0,
            orphaned_previews=0,
            public_check_failures=0,
            unexpected_restarts=0,
            cost_limit_ok=True,
            evidence_integrity="verified",
            credential_incident=False,
        )

    def test_two_samples_and_single_recovery(self):
        sample = self.sample()
        sample["disk_available"] = 0
        first = ops.watchdog(sample, current_time=100000)
        self.assertFalse(first["alert"])
        self.assertTrue(first["stop_admission"])
        second = ops.watchdog(sample, first, 100300)
        self.assertTrue(second["alert"])
        recovered = ops.watchdog(self.sample(), second, 100300)
        self.assertTrue(recovered["recovery_notification"])
        self.assertFalse(ops.watchdog(self.sample(), recovered, 100300)["recovery_notification"])

    def test_incident_is_immediate_and_absent_values_fail_closed(self):
        sample = self.sample()
        sample["credential_incident"] = True
        verdict = ops.watchdog(sample, current_time=100000)
        self.assertTrue(verdict["alert"])
        self.assertTrue(verdict["stop_service"])
        verdict = ops.watchdog(
            {"disk_available": None, "state_bytes": None, "required_free_disk_bytes": None},
            current_time=100000,
        )
        self.assertTrue(verdict["stop_admission"])
        self.assertTrue(verdict["stop_service"])

    def test_canary_needs_full_history_and_clean_observations(self):
        samples = [
            dict(
                at=100000 + i * 300,
                canary_id="trial-01",
                image="immutable-image",
                credentials="read-only",
                admission="disabled",
                publication="disabled",
                application_regression=False,
                backup_ok=True,
                proxy_routes_unchanged=True,
                watchdog_issues=[],
            )
            for i in range(577)
        ]
        self.assertEqual("operator-review-required", ops.canary(samples, 300000)["decision"])
        self.assertEqual("blocked", ops.canary(samples[:-1], 300000)["decision"])
        samples[52]["at"] += 1000
        self.assertEqual("blocked", ops.canary(samples, 300000)["decision"])
        samples[52]["at"] -= 1000
        samples[100]["application_regression"] = True
        self.assertEqual("blocked", ops.canary(samples, 300000)["decision"])


class ComposeTests(unittest.TestCase):
    image = "local/eden@sha256:" + "b" * 64

    def baseline(self):
        return {
            "services": {
                "coordinator": {
                    "image": self.image,
                    "network_mode": "none",
                    "read_only": True,
                    "user": "10001:10001",
                    "pids_limit": 64,
                    "cpus": 0.5,
                    "command": ["python3", "-m", "coordinator", "serve"],
                    "mem_limit": 268435456,
                    "memswap_limit": 268435456,
                    "environment": {"EDEN_READ_ONLY": "1", "EDEN_DB": "/state/eden.sqlite3"},
                    "cap_drop": ["ALL"],
                    "security_opt": ["no-new-privileges:true"],
                    "tmpfs": ["/tmp:rw,noexec,nosuid,nodev,size=16777216,uid=10001,gid=10001,mode=0700"],
                    "logging": {"driver": "local", "options": {"max-size": "5m", "max-file": "2"}},
                    "volumes": [{"type": "volume", "source": "eden-state", "target": "/state"}],
                }
            },
            "volumes": {"eden-state": {}},
        }

    def test_immutable_isolated_coordinator_only(self):
        config = self.baseline()
        self.assertTrue(ops.validate_compose(config, self.image))
        for property, value in [
            ("ports", ["8080:8080"]),
            ("network_mode", "host"),
            ("privileged", True),
            ("cap_add", ["SYS_ADMIN"]),
            ("post_start", [{"command": "unapproved"}]),
            ("security_opt", ["no-new-privileges:true", "seccomp:unconfined"]),
            ("healthcheck", {"test": ["CMD", "unexpected"]}),
            ("pids_limit", 100),
            ("command", ["sh", "-c", "echo no"]),
            ("read_only", False),
        ]:
            modified = copy.deepcopy(config)
            modified["services"]["coordinator"][property] = value
            with self.subTest(property=property), self.assertRaises(ValueError):
                ops.validate_compose(modified, self.image)
        with self.assertRaises(ValueError):
            ops.validate_compose(config, "local/eden:latest")

    def test_existing_or_remote_application_volume_rejected(self):
        for definition in ({"name": "unrelated-volume"}, {"driver": "remote"}):
            config = self.baseline()
            config["volumes"]["eden-state"] = definition
            with self.assertRaises(ValueError):
                ops.validate_compose(config, self.image)

    def test_host_bind_and_external_state_volume_rejected(self):
        config = self.baseline()
        config["services"]["coordinator"]["volumes"][0]["type"] = "bind"
        with self.assertRaises(ValueError):
            ops.validate_compose(config, self.image)
        config = self.baseline()
        config["volumes"]["eden-state"]["driver_opts"] = {"device": "/production"}
        with self.assertRaises(ValueError):
            ops.validate_compose(config, self.image)


class RecoveryTests(unittest.TestCase):
    def database(self, path):
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, state TEXT)")
            connection.execute("INSERT INTO tasks VALUES ('fictional-task', 'review')")

    def test_online_snapshot_preserves_rows_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source.db"
            snapshot = Path(temporary) / "snapshot.db"
            self.database(source)
            ops.snapshot_sqlite(source, snapshot)
            with closing(sqlite3.connect(snapshot)) as connection, connection:
                self.assertEqual(
                    [("fictional-task", "review")], connection.execute("SELECT * FROM tasks").fetchall()
                )
            with self.assertRaises(ValueError):
                ops.snapshot_sqlite(source, snapshot)

    def test_restore_refuses_populated_destination_before_decrypt(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "target"
            target.mkdir()
            (target / "existing").write_text("preserve")
            with patch("deploy.ops.subprocess.run") as run, self.assertRaises(ValueError):
                ops.restore("unavailable.age", target, "unavailable.key")
            run.assert_not_called()
            self.assertEqual("preserve", (target / "existing").read_text())

    @unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age tools required")
    def test_actual_age_encryption_and_read_only_restore(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.db"
            snapshot = root / "snapshot.db"
            identity = root / "fictional-test.agekey"
            encrypted = root / "snapshot.age"
            self.database(source)
            ops.snapshot_sqlite(source, snapshot)
            subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)
            recipient = subprocess.run(
                ["age-keygen", "-y", str(identity)], check=True, capture_output=True, text=True
            ).stdout.strip()
            subprocess.run(["age", "-r", recipient, "-o", str(encrypted), str(snapshot)], check=True)
            verdict = ops.restore(encrypted, root / "recovery", identity)
            self.assertEqual("disabled", verdict["side_effects"])
            self.assertTrue(verdict["read_only"])
            with (
                closing(
                    sqlite3.connect(
                        (root / "recovery" / "coordinator.sqlite3").as_uri() + "?mode=ro", uri=True
                    )
                ) as connection,
                connection,
            ):
                self.assertEqual("review", connection.execute("SELECT state FROM tasks").fetchone()[0])
            self.assertEqual(0o400, (root / "recovery" / "coordinator.sqlite3").stat().st_mode & 0o777)
            self.assertTrue((root / "recovery" / ".reconciliation-required").exists())

    def test_backup_storage_and_placement_are_separate(self):
        repository = "sftp:backup.example:/eden"
        destination = ops.repository_identity(repository)
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            data = b"encrypted fixture"

            def command(argv, **kwargs):
                if argv[0] == "age":
                    (folder / "snapshot.age").write_bytes(data)
                elif "dump" in argv:
                    kwargs["stdout"].write(data)
                else:
                    return subprocess.CompletedProcess(
                        argv, 0, '{"message_type":"summary","snapshot_id":"' + "a" * 64 + '"}'
                    )

            with patch.object(ops.subprocess, "run", side_effect=command) as run:
                for path in [
                    "/local",
                    "backup-copy",
                    "../local",
                    "local:db",
                    "abc:def",
                    "file://test",
                    "s3:wrong/bucket",
                ]:
                    with self.assertRaises(ValueError):
                        ops.backup(
                            folder / "db",
                            folder / "snapshot.age",
                            "age1fixture",
                            path,
                            expected_repository=destination,
                        )
                run.assert_not_called()
                with closing(sqlite3.connect(folder / "db")) as db, db:
                    db.execute("CREATE TABLE example(x)")
                receipt = ops.backup(
                    folder / "db",
                    folder / "snapshot.age",
                    "age1fixture",
                    repository,
                    expected_repository=destination,
                )
                self.assertFalse(receipt["offhost"])
                self.assertTrue(receipt["stored"])
                placement = dict(
                    at=ops.now(),
                    repository_sha256=destination,
                    independent=True,
                    status="verified",
                    actor="reviewer",
                    evidence_sha256="b" * 64,
                )
                with patch.object(ops, "restore", return_value={"read_only": True}) as restore:
                    for invalid in [
                        dict(receipt, schema="eden.backup/v1"),
                        dict(receipt, encrypted_sha256="f" * 64),
                    ]:
                        with self.assertRaises(ValueError):
                            ops.verify_recovery(
                                invalid, placement, repository, folder / "target", "identity"
                            )
                    restore.assert_not_called()
                    result = ops.verify_recovery(
                        receipt, placement, repository, folder / "target", "identity"
                    )
                    self.assertTrue(result["offhost"])
                    self.assertFalse(result["scheduling_resumed"])

    @unittest.skipUnless(
        all(shutil.which(x) for x in ("age", "age-keygen", "restic")), "age and restic required"
    )
    def test_actual_repository_round_trip_in_local_sandbox(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            source, identity = folder / "source.db", folder / "fixture.key"
            self.database(source)
            subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)
            public = subprocess.check_output(["age-keygen", "-y", str(identity)], text=True).strip()
            repo = str(folder / "repo")
            remote = "sftp:fixture.invalid:/eden"
            pin = ops.repository_identity(remote)
            run = subprocess.run
            # Keep both the real restic repository and its cache strictly inside the fixture.
            environment = dict(
                PATH=os.environ["PATH"],
                HOME=work,
                RESTIC_PASSWORD="fixture-only",
                RESTIC_CACHE_DIR=str(folder / "cache"),
            )
            run(
                ["restic", "--repo", repo, "init"],
                env=environment,
                check=True,
                capture_output=True,
                timeout=60,
            )

            def local(command, **kwargs):
                if command[0] == "restic":
                    self.assertEqual(command[1:3], ["--repo", remote])
                    command = [*command[:2], repo, *command[3:]]
                return run(command, env=environment, **kwargs)

            with patch.object(ops.subprocess, "run", side_effect=local):
                receipt = ops.backup(source, folder / "backup.age", public, remote, expected_repository=pin)
                self.assertFalse(receipt["offhost"])
                placement = dict(
                    at=ops.now(),
                    repository_sha256=pin,
                    independent=True,
                    status="verified",
                    actor="fixture",
                    evidence_sha256="b" * 64,
                )
                target = folder / "recovery"
                for invalid in [
                    None,
                    dict(placement, independent=False),
                    dict(placement, at=0),
                    dict(placement, evidence_sha256=1),
                ]:
                    with self.assertRaises(ValueError):
                        ops.verify_recovery(receipt, invalid, remote, target, identity)
                result = ops.verify_recovery(receipt, placement, remote, target, identity)
                self.assertEqual(result["side_effects"], "disabled")
                self.assertTrue((target / ".reconciliation-required").exists())
                with (
                    closing(
                        sqlite3.connect((target / "coordinator.sqlite3").as_uri() + "?mode=ro", uri=True)
                    ) as db,
                    db,
                ):
                    self.assertEqual(
                        db.execute("SELECT * FROM tasks").fetchall(), [("fictional-task", "review")]
                    )

    def test_missing_snapshot_and_failed_retrieval_cannot_confirm_recovery(self):
        endpoint = "sftp:fixture.invalid:/backups"
        destination = ops.repository_identity(endpoint)
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            source, archive = folder / "source.db", folder / "backup.age"
            self.database(source)

            def empty(argv, **kwargs):
                if argv[0] == "age":
                    archive.write_bytes(b"fixture")
                return subprocess.CompletedProcess(argv, 0, '{"message_type":"summary"}')

            with (
                patch.object(ops.subprocess, "run", side_effect=empty),
                self.assertRaisesRegex(ValueError, "snapshot identity"),
            ):
                ops.backup(source, archive, "age1fixture", endpoint, expected_repository=destination)
            self.assertTrue(archive.exists())
            receipt = dict(
                at=ops.now(),
                schema="eden.backup/v2",
                stored=True,
                snapshot_id="c" * 64,
                repository_sha256=destination,
                encrypted_sha256=ops.digest(archive),
            )
            placement = dict(
                at=ops.now(),
                independent=True,
                actor="fixture",
                status="verified",
                evidence_sha256="e" * 64,
                repository_sha256=destination,
            )
            target = folder / "recovery"
            with (
                patch.object(ops.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "restic")),
                self.assertRaises(subprocess.CalledProcessError),
            ):
                ops.verify_recovery(receipt, placement, endpoint, target, "identity")
            self.assertFalse(target.exists())

    def test_backup_cannot_use_plain_local_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(ValueError):
                ops.backup("unavailable.db", Path(temporary) / "snapshot.age", "age1test", "/local/repo")


class OperationalRehearsalTests(unittest.TestCase):
    def test_kill_switch_survives_pause_timeout(self):
        results = [subprocess.TimeoutExpired("pause", 30), subprocess.CompletedProcess([], 0)]
        with patch("deploy.ops.subprocess.run", side_effect=results) as run:
            record = ops.kill_switch("local/eden@sha256:" + "b" * 64)
        self.assertTrue(record["stopped"])
        self.assertFalse(record["pause_recorded"])
        self.assertEqual(["stop", "coordinator"], run.call_args_list[-1].args[0][-2:])

    def test_kill_switch_stops_only_coordinator_when_pause_fails(self):
        results = [subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0)]
        with patch("deploy.ops.subprocess.run", side_effect=results) as run:
            record = ops.kill_switch("local/eden@sha256:" + "b" * 64)
        self.assertTrue(record["stopped"])
        self.assertFalse(record["pause_recorded"])
        self.assertTrue(record["state_preserved"])
        self.assertEqual(["stop", "coordinator"], run.call_args_list[-1].args[0][-2:])
        self.assertFalse(any("down" in call.args[0] for call in run.call_args_list))

    @unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age tools required")
    def test_recovery_rehearsal_records_limits_and_elapsed_time(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.db"
            identity = root / "fictional-test.agekey"
            with closing(sqlite3.connect(source)) as connection, connection:
                connection.execute("CREATE TABLE tasks(id TEXT)")
                connection.execute("INSERT INTO tasks VALUES ('fictional')")
            subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)
            recipient = subprocess.run(
                ["age-keygen", "-y", str(identity)], check=True, capture_output=True, text=True
            ).stdout.strip()
            receipt = ops.rehearse_recovery(source, root / "recovery", recipient, identity)
            self.assertGreater(receipt["elapsed_seconds"], 0)
            self.assertFalse(receipt["independent_offhost_recovery"])
            self.assertEqual("unverified", receipt["prior_image_compatibility"])
            self.assertEqual("disabled", receipt["side_effects"])


class PassiveCanaryTests(unittest.TestCase):
    def baseline(self):
        return {
            "schema": "eden.passive-baseline/v1",
            "at": 100000,
            "actor": "operator",
            "checks": {
                "proxy-config": {"scope": "host", "status": "pass", "fingerprint": "frozen-proxy"},
                "eden-isolation": {"scope": "eden", "status": "pass"},
                "sample-notices": {"scope": "project", "status": "fail", "fingerprint": "http-503"},
                "database-recovery": {"scope": "project", "status": "unknown"},
            },
        }

    def attestations(self):
        return {
            "records": {
                key: {"status": "verified", "actor": "operator", "at": 100000, "evidence_sha256": "a" * 64}
                for key in ("private_access", "service_isolation", "coordinator_recovery")
            }
        }

    def observation(self, at=100300):
        baseline = self.baseline()
        sample = WatchdogTests().sample()
        sample.update(
            at=at,
            heartbeat_at=at,
            credentials="read-only",
            admission="disabled",
            publication="disabled",
            baseline_digest=ops.baseline_digest(baseline),
            checks=copy.deepcopy(baseline["checks"]),
            memory={"MemAvailable": 3 * ops.GIB},
            canary_id="passive-trial-01",
            image="reviewed-image",
            # Application recovery and notices remain unresolved. They belong to
            # the strict workload gate and never become a synthetic success.
            backup_at=None,
            restore_at=None,
            public_check_failures=4,
            backup_ok=False,
            application_regression=None,
            proxy_routes_unchanged=None,
            watchdog_issues=["legacy-app-incident"],
        )
        return sample

    def test_empty_passive_state_needs_only_own_recovery_and_safety_facts(self):
        sample, _ = AdmissionTests().baseline()
        sample["state_bytes"] = 0
        records = self.attestations()
        passive = ops.preflight(sample, records, 100000, mode="passive", baseline=self.baseline())
        self.assertEqual("canary-ready", passive["decision"])
        self.assertEqual("disabled", passive["workload"])
        self.assertEqual(2, len(passive["open_findings"]))
        strict = ops.preflight(sample, records, 100000)
        self.assertEqual("blocked", strict["decision"])
        self.assertTrue(any("database_recovery" in reason for reason in strict["failures"]))
        self.assertTrue(any("measured overlap" in reason for reason in strict["failures"]))

    def test_passive_still_requires_own_recovery_capacity_and_fresh_baseline(self):
        sample, _ = AdmissionTests().baseline()
        records = self.attestations()
        records["records"].pop("coordinator_recovery")
        self.assertEqual(
            "blocked", ops.passive_preflight(sample, records, self.baseline(), 100000)["decision"]
        )
        records = self.attestations()
        sample["memory"]["MemAvailable"] = ops.GIB
        self.assertEqual(
            "blocked", ops.passive_preflight(sample, records, self.baseline(), 100000)["decision"]
        )
        sample, _ = AdmissionTests().baseline()
        sample["at"] = 101000
        self.assertEqual(
            "blocked", ops.passive_preflight(sample, records, self.baseline(), 101000)["decision"]
        )
        baseline = self.baseline()
        baseline["checks"]["proxy-config"]["status"] = "unknown"
        self.assertEqual("blocked", ops.passive_preflight(sample, records, baseline, 100000)["decision"])

    def test_existing_incidents_and_unknowns_remain_visible_without_freezing_observation(self):
        verdict = ops.watchdog(
            self.observation(), current_time=100300, mode="passive", baseline=self.baseline()
        )
        self.assertEqual([], verdict["issues"])
        self.assertFalse(verdict["stop_service"])
        self.assertIn("sample-notices", verdict["independent_findings"])
        self.assertIn("database-recovery", verdict["unknowns"])
        self.assertTrue(verdict["stop_admission"])
        self.assertTrue(verdict["stop_publication"])

    def test_new_regression_and_scope_integrity_are_detected(self):
        baseline = self.baseline()
        observation = self.observation()
        observation["checks"]["eden-isolation"]["status"] = "fail"
        first = ops.watchdog(observation, current_time=100300, mode="passive", baseline=baseline)
        second = ops.watchdog(observation, first, 100300, mode="passive", baseline=baseline)
        self.assertIn("eden-isolation", first["comparison"]["regressions"])
        self.assertTrue(second["stop_service"])
        self.assertTrue(second["alert"])
        observation = self.observation()
        observation["checks"]["proxy-config"]["fingerprint"] = "changed-proxy"
        comparison = ops.compare_baseline(baseline, observation, 100300)
        self.assertIn("proxy-config", comparison["critical_differences"])
        self.assertNotIn("proxy-config", comparison["regressions"])
        observation["checks"]["proxy-config"]["scope"] = "project"
        self.assertTrue(ops.compare_baseline(baseline, observation, 100300)["errors"])

    def test_changed_existing_failure_and_absent_project_probe_are_distinct(self):
        observation = self.observation()
        observation["checks"]["sample-notices"]["fingerprint"] = "different-failure"
        verdict = ops.watchdog(observation, current_time=100300, mode="passive", baseline=self.baseline())
        self.assertIn("sample-notices", verdict["comparison"]["differences"])
        self.assertFalse(verdict["stop_service"])
        observation["checks"].pop("sample-notices")
        comparison = ops.compare_baseline(self.baseline(), observation, 100300)
        self.assertIn("sample-notices", comparison["missing_observations"])
        self.assertIn("sample-notices", comparison["unknowns"])

    def test_authority_escape_is_immediate_and_coordinator_unknown_cannot_pass(self):
        observation = self.observation()
        observation["admission"] = "enabled"
        verdict = ops.watchdog(observation, current_time=100300, mode="passive", baseline=self.baseline())
        self.assertTrue(verdict["stop_service"])
        self.assertTrue(verdict["alert"])
        observation = self.observation()
        observation["checks"].pop("proxy-config")
        verdict = ops.watchdog(observation, current_time=100300, mode="passive", baseline=self.baseline())
        self.assertIn("proxy-config", verdict["comparison"]["critical_unknowns"])
        self.assertTrue(verdict["issues"])

    def test_48_hours_qualifies_only_passive_mode_with_independent_findings(self):
        samples = [self.observation(100000 + index * 300) for index in range(577)]
        result = ops.canary(samples, samples[-1]["at"], mode="passive", baseline=self.baseline())
        self.assertEqual("operator-review-required", result["decision"])
        self.assertFalse(result["automatic_promotion"])
        self.assertFalse(result["workload_promotion"])
        self.assertEqual("disabled", result["admission"])
        self.assertIn("sample-notices", result["independent_findings"])
        self.assertIn("database-recovery", result["unknowns"])
        self.assertEqual(
            "blocked",
            ops.canary(samples[:-1], samples[-1]["at"], mode="passive", baseline=self.baseline())[
                "decision"
            ],
        )
        samples[50]["checks"].pop("sample-notices")
        self.assertEqual(
            "blocked",
            ops.canary(samples, samples[-1]["at"], mode="passive", baseline=self.baseline())["decision"],
        )

    def test_baseline_switch_gap_future_and_regression_prevent_qualification(self):
        baseline_samples = [self.observation(100000 + index * 300) for index in range(577)]
        for change in (
            lambda records: records[100].update(baseline_digest="f" * 64),
            lambda records: records[100].update(at=records[99]["at"]),
            lambda records: records[-1].update(at=300000),
            lambda records: records[100]["checks"]["eden-isolation"].update(status="fail"),
        ):
            samples = copy.deepcopy(baseline_samples)
            change(samples)
            with self.subTest(sample=samples[100]):
                self.assertEqual(
                    "blocked",
                    ops.canary(
                        samples, baseline_samples[-1]["at"], mode="passive", baseline=self.baseline()
                    )["decision"],
                )

    def test_passive_preflight_blocked_before_any_docker_action(self):
        with tempfile.TemporaryDirectory() as temporary:
            inventory, attestations, baseline = [
                Path(temporary) / name for name in ("inventory.json", "attestations.json", "baseline.json")
            ]
            sample, _ = AdmissionTests().baseline()
            sample["at"] = ops.now()
            ops.atomic_json(inventory, sample)
            ops.atomic_json(attestations, {})
            current_baseline = self.baseline()
            current_baseline["at"] = ops.now()
            ops.atomic_json(baseline, current_baseline)
            with patch("deploy.ops.subprocess.run") as run:
                self.assertEqual(
                    "blocked",
                    ops.start_canary(
                        inventory, attestations, "bad", mode="passive", baseline_path=baseline
                    )["decision"],
                )
                run.assert_not_called()


class PassiveBaselineDifferenceTests(unittest.TestCase):
    def test_passing_fingerprint_change_requires_review_without_claiming_regression(self):
        fixture = PassiveCanaryTests()
        sample = fixture.observation()
        sample["checks"]["proxy-config"]["fingerprint"] = "independent-route-update"
        verdict = ops.watchdog(
            sample, current_time=sample["at"], mode="passive", baseline=fixture.baseline()
        )
        self.assertEqual([], verdict["issues"])
        self.assertFalse(verdict["stop_service"])
        self.assertIn("proxy-config", verdict["comparison"]["critical_differences"])
        self.assertNotIn("proxy-config", verdict["comparison"]["regressions"])
        samples = [fixture.observation(100000 + index * 300) for index in range(577)]
        samples[50]["checks"]["proxy-config"]["fingerprint"] = "independent-route-update"
        result = ops.canary(samples, samples[-1]["at"], mode="passive", baseline=fixture.baseline())
        self.assertEqual("blocked", result["decision"])
        self.assertIn("host or coordinator baseline differences need review", result["failures"])

    def test_baseline_digest_mismatch_and_scope_changes_stop_immediately(self):
        fixture = PassiveCanaryTests()
        sample = fixture.observation()
        sample["baseline_digest"] = "f" * 64
        verdict = ops.watchdog(
            sample, current_time=sample["at"], mode="passive", baseline=fixture.baseline()
        )
        self.assertTrue(verdict["stop_service"])
        self.assertTrue(verdict["alert"])
        sample = fixture.observation()
        sample["checks"]["eden-isolation"]["scope"] = "project"
        verdict = ops.watchdog(
            sample, current_time=sample["at"], mode="passive", baseline=fixture.baseline()
        )
        self.assertTrue(verdict["stop_service"])
        self.assertTrue(verdict["alert"])
