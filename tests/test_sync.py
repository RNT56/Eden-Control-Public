"""Synthetic dashboard fixtures and local pipe subprocesses never contact SSH."""

from contextlib import nullcontext
import datetime as dt
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from deploy import sync

NOW = 1800000000


def dashboard(at=NOW):
    return {
        "schema": "eden.dashboard/v1",
        "at": at,
        "started_at": NOW - 600,
        "hostname": "Coordinator",
        "mode": "read-only",
        "image": "eden-control@sha256:" + "a" * 64,
        "health": "healthy",
        "heartbeat_at": at,
        "samples": [
            {
                "at": at - 300,
                "cpu_pct": None,
                "memory_bytes": 20000000,
                "mem_available": 5000000000,
                "disk_available": 80000000000,
                "state_bytes": 120000,
                "load": 0.1,
                "restarts": 0,
                "health": "healthy",
                "issues": [],
            },
            {
                "at": at,
                "cpu_pct": 1.2,
                "memory_bytes": 21000000,
                "mem_available": 5000000000,
                "disk_available": 80000000000,
                "state_bytes": 120000,
                "load": 0.2,
                "restarts": 0,
                "health": "healthy",
                "issues": [],
            },
        ],
        "memory_total": 8000000000,
        "disk_total": 100000000000,
        "cpu_count": 2,
        "cpu_limit": 0.5,
        "memory_limit": 268435456,
        "pids_limit": 64,
        "checks": {
            "isolation": {
                "scope": "eden",
                "status": "pass",
                "label": "Container isolation",
                "fingerprint": "protected",
            }
        },
        "canary": {"status": "observing", "count": 3, "elapsed": 600, "required": 577},
        "gates": [
            {"id": "passive", "label": "Passive observation", "state": "observing", "reasons": []},
            {
                "id": "workloads",
                "label": "Project workloads",
                "state": "closed",
                "reasons": ["Human review required"],
            },
        ],
        "incidents": [],
    }


class DashboardValidationTests(unittest.TestCase):
    def test_normalizes_allowlisted_fields_and_accepts_unknown_first_cpu_value(self):
        raw = dashboard()
        raw["unexpected_secret"] = "discarded"
        normalized = sync.validate(raw, NOW)
        self.assertNotIn("unexpected_secret", normalized)
        self.assertIsNone(normalized["samples"][0]["cpu_pct"])
        self.assertEqual("healthy", normalized["health"])

    def test_rejects_stale_future_wrong_authority_and_unpinned_images(self):
        changes = [
            lambda value: value.update(at=NOW - 901),
            lambda value: value.update(at=NOW + 31),
            lambda value: value.update(mode="write"),
            lambda value: value.update(hostname="invalid\nlabel"),
            lambda value: value.update(image="eden-control:latest"),
            lambda value: value.update(memory_limit=8000000000),
            lambda value: value.update(heartbeat_at=NOW - 601),
            lambda value: value["samples"][1].update(at=NOW - 301),
            lambda value: value["samples"][1].update(cpu_pct=float("nan")),
            lambda value: value["samples"][1].update(mem_available=9000000000),
            lambda value: value["gates"].append(value["gates"][0]),
            lambda value: value["canary"].update(required=1),
            lambda value: value.update(samples=[]),
        ]
        for change in changes:
            value = dashboard()
            change(value)
            with self.subTest(value=value), self.assertRaises((sync.SyncError, TypeError)):
                sync.validate(value, NOW)

    def test_live_unhealthy_status_is_reported_instead_of_hidden(self):
        value = dashboard()
        value.update(health="unhealthy", heartbeat_at=NOW - 700)
        value["samples"][-1].update(health="unhealthy", issues=["Coordinator health failed"])
        self.assertEqual("unhealthy", sync.validate(value, NOW)["health"])


class RefreshTests(unittest.TestCase):
    def write_local_evidence(self, root):
        legal = root / ".local/legal/public-baseline.json"
        legal.parent.mkdir(parents=True)
        scope = legal.with_name("notice-scope.json")
        scope.write_text(
            json.dumps(
                {
                    "schema": "eden.notice-scope/v1",
                    "project": "sample",
                    "checks": [
                        {"surface": surface, "locale": locale}
                        for surface in ("terms", "accessibility")
                        for locale in ("es", "fr")
                    ],
                }
            )
        )
        scope.chmod(0o600)
        legal.write_text(
            json.dumps(
                {
                    "schema": "eden.public-notice-baseline/v1",
                    "project": "sample",
                    "observed": dt.datetime.fromtimestamp(NOW - 1000, dt.timezone.utc).isoformat(),
                    "outcomes": [
                        {
                            "surface": surface,
                            "locale": locale,
                            "http_status": 503,
                            "failures": ["incomplete-content"],
                        }
                        for surface in ("terms", "accessibility")
                        for locale in ("es", "fr")
                    ],
                }
            )
        )
        (root / ".local/catalog.json").write_text(
            json.dumps(
                {
                    "schema": "eden.catalog/v1",
                    "generated_at": NOW - 200,
                    "projects": {
                        "sample": {"branch_protected": False},
                        "gate": {"branch_protected": True},
                    },
                }
            )
        )

    def refresh(self, root, value, at=NOW):
        with (
            patch("deploy.sync._fetch", return_value=json.dumps(value).encode()),
            patch("deploy.sync.time.time", return_value=at),
        ):
            return sync.refresh(root)

    def test_refresh_atomically_saves_private_canonical_snapshot_and_scopes_local_incidents(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_local_evidence(root)
            snapshot = self.refresh(root, dashboard())
            path = root / ".local/coordinator/live.json"
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
            self.assertEqual(snapshot, json.loads(path.read_bytes()))
            self.assertEqual([], list(path.parent.glob(".live-*")))
            self.assertEqual("healthy", snapshot["health"])
            self.assertEqual("observing", snapshot["gates"][0]["state"])
            self.assertEqual("closed", snapshot["gates"][-1]["state"])
            self.assertEqual("local-project-release-evidence", snapshot["gates"][-1]["id"])
            notice = next(
                item for item in snapshot["incidents"] if item["label"] == "Notice snapshot failures"
            )
            self.assertIn("Current production status is unverified", notice["detail"])
            self.assertIn("2027-01-15", notice["detail"])
            branches = [
                item
                for item in snapshot["incidents"]
                if item["label"] == "Branch protection requires confirmation"
            ]
            self.assertEqual(["sample"], [item["project"] for item in branches])
            self.assertEqual("live", snapshot["sync"]["status"])

    def test_same_timestamp_identical_remote_payload_is_unchanged_without_resetting_source_age(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self.refresh(root, dashboard())
            second = self.refresh(root, dashboard(), NOW + 100)
            self.assertEqual("unchanged", second["sync"]["status"])
            self.assertEqual(first["at"], second["at"])
            self.assertEqual(100, second["sync"]["age_seconds"])
            self.assertEqual(first["sync"]["source_sha256"], second["sync"]["source_sha256"])

    def test_failure_stale_and_conflicting_replay_preserve_the_last_good_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.refresh(root, dashboard())
            path = root / ".local/coordinator/live.json"
            original = path.read_bytes()
            conflict = dashboard()
            conflict["health"] = "unhealthy"
            for value, at in ((conflict, NOW), (dashboard(NOW - 1), NOW), (dashboard(), NOW + 901)):
                with self.assertRaises(sync.SyncError):
                    self.refresh(root, value, at)
                self.assertEqual(original, path.read_bytes())
            with (
                patch("deploy.sync._fetch", side_effect=sync.SyncError("transport unavailable")),
                self.assertRaises(sync.SyncError),
            ):
                sync.refresh(root)
            self.assertEqual(original, path.read_bytes())

    def test_canary_and_heartbeat_counters_cannot_replay_or_mix_images(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.refresh(root, dashboard())
            for change in (
                lambda value: value.update(started_at=NOW - 700),
                lambda value: value.update(image="eden-control@sha256:" + "b" * 64),
                lambda value: value.update(heartbeat_at=NOW - 1),
                lambda value: value["canary"].update(count=2),
                lambda value: value["canary"].update(elapsed=599),
            ):
                value = dashboard(NOW + 1)
                change(value)
                with self.subTest(value=value), self.assertRaises(sync.SyncError):
                    self.refresh(root, value, NOW + 1)

    def test_new_explicit_canary_can_reset_counters_with_later_started_at(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.refresh(root, dashboard())
            value = dashboard(NOW + 600)
            value.update(started_at=NOW + 300, image="eden-control@sha256:" + "b" * 64)
            value["canary"].update(count=2, elapsed=300)
            snapshot = self.refresh(root, value, NOW + 600)
            self.assertEqual(value["image"], snapshot["image"])

    def test_missing_local_evidence_is_explicitly_unavailable(self):
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.refresh(Path(temporary), dashboard())
            labels = [item["label"] for item in snapshot["incidents"]]
            self.assertIn("Notice scope unverified", labels)
            self.assertIn("Repository release evidence unavailable", labels)
            self.assertEqual("closed", snapshot["gates"][-1]["state"])
            self.assertEqual("healthy", snapshot["health"])

    def test_reserved_local_gate_oversized_or_invalid_payload_never_replaces_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.refresh(root, dashboard())
            path = root / ".local/coordinator/live.json"
            original = path.read_bytes()
            value = dashboard(NOW + 1)
            value["gates"].append(
                {"id": "local-project-release-evidence", "label": "Spoof", "state": "open", "reasons": []}
            )
            with self.assertRaises(sync.SyncError):
                self.refresh(root, value, NOW + 1)
            for data in (b"{", b"x" * (sync.MAX_BYTES + 1)):
                with patch("deploy.sync._fetch", return_value=data), self.assertRaises(sync.SyncError):
                    sync.refresh(root)
            self.assertEqual(original, path.read_bytes())


class OptionalFleetSyncTests(unittest.TestCase):
    def fleet(self, at=NOW):
        return {
            "schema": "eden.fleet/v1",
            "at": at,
            "clock_ns": 1000000000,
            "containers": [
                {
                    "id": "eden-coordinator",
                    "instance": "a" * 12,
                    "project": "eden",
                    "label": "untrusted label",
                    "service": "untrusted role",
                    "status": "running",
                    "health": "healthy",
                    "started_at": at - 1000,
                    "age_seconds": 1000,
                    "restarts": 0,
                    "limits": {key: None for key in sync.fleet.LIMIT_FIELDS},
                    "usage": {
                        "memory_bytes": 1000000,
                        "cpu_usage_ns": 2000000,
                        "cpu_pct": None,
                        "clock_ns": 1000000000,
                        "source": "cgroup-v2-systemd",
                    },
                    "availability": {"memory": "available", "cpu": "first-sample"},
                    "environment": "must-not-survive",
                }
            ],
            "groups": [],
            "errors": [],
            "complete": True,
            "unexpected_secret": "discarded",
        }

    def test_optional_fleet_is_sanitized_without_modifying_protected_fields(self):
        source = dashboard()
        expected = sync.validate(source, NOW)
        source["fleet"] = self.fleet()
        result = sync.validate(source, NOW)
        clean = result.pop("fleet")
        self.assertEqual(expected, result)
        self.assertEqual("Coordinator", clean["containers"][0]["label"])
        self.assertEqual("coordinator", clean["containers"][0]["service"])
        self.assertNotIn("environment", clean["containers"][0])
        self.assertNotIn("unexpected_secret", clean)
        self.assertEqual("eden", clean["groups"][0]["id"])

    def test_missing_stale_incomplete_or_invalid_fleet_leaves_core_dashboard_available(self):
        expected = sync.validate(dashboard(), NOW)
        for optional in (
            None,
            {},
            self.fleet(NOW - 1),
            self.fleet(NOW + 1),
            dict(self.fleet(), complete=False, containers=[]),
        ):
            with self.subTest(optional=optional):
                source = dashboard()
                source["fleet"] = optional
                self.assertEqual(expected, sync.validate(source, NOW))

    def test_refresh_retains_real_fleet_and_future_refresh_can_drop_unavailable_fleet(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = RefreshTests()
            source = dashboard()
            source["fleet"] = self.fleet()
            first = fixture.refresh(Path(temporary), source)
            self.assertIn("fleet", first)
            source = dashboard(NOW + 1)
            source["fleet"] = None
            second = fixture.refresh(Path(temporary), source, NOW + 1)
            self.assertNotIn("fleet", second)
            self.assertEqual("healthy", second["health"])


class NoticeScopeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        RefreshTests().write_local_evidence(self.root)
        self.scope = self.root / ".local/legal/notice-scope.json"
        self.baseline = self.scope.with_name("public-baseline.json")

    def write_json(self, path, value):
        path.write_text(json.dumps(value))

    def passing_baseline(self):
        value = json.loads(self.baseline.read_bytes())
        for item in value["outcomes"]:
            item.update(http_status=200, failures=[])
        self.write_json(self.baseline, value)
        return value

    def assert_unverified(self, label, project="projects"):
        incidents, reasons, evidence = sync._notice_findings(self.root, NOW)
        self.assertEqual([item["label"] for item in incidents], [label])
        self.assertEqual(incidents[0]["project"], project)
        self.assertTrue(reasons)
        self.assertEqual(evidence, [])

    def test_explicit_scope_supports_arbitrary_pairs_and_retains_its_binding(self):
        self.passing_baseline()
        scope = json.loads(self.scope.read_bytes())
        scope.update(project="example-store", checks=[{"surface": "accessibility", "locale": "pt-BR"}])
        self.write_json(self.scope, scope)
        value = json.loads(self.baseline.read_bytes())
        value.update(
            project=scope["project"], outcomes=[dict(scope["checks"][0], http_status=200, failures=[])]
        )
        self.write_json(self.baseline, value)
        incidents, reasons, evidence = sync._notice_findings(self.root, NOW)
        self.assertEqual((incidents, reasons), ([], []))
        self.assertEqual(evidence[0]["project"], "example-store")
        import hashlib

        self.assertEqual(evidence[0]["scope_sha256"], hashlib.sha256(self.scope.read_bytes()).hexdigest())

    def test_a_baseline_never_defines_its_own_scope(self):
        self.passing_baseline()
        self.scope.unlink()
        self.assert_unverified("Notice scope unverified")
        snapshot = RefreshTests().refresh(self.root, dashboard())
        self.assertEqual(snapshot["gates"][-1]["state"], "closed")
        self.assertFalse(
            any(
                item["project"] == "sample" and "notice" in item["label"].lower()
                for item in snapshot["incidents"]
            )
        )

    def test_invalid_or_duplicate_scope_cannot_claim_readiness(self):
        self.passing_baseline()
        initial = json.loads(self.scope.read_bytes())
        for update in (
            {"schema": "unknown"},
            {"project": "../other"},
            {"checks": []},
            {"checks": [initial["checks"][0], initial["checks"][0]]},
            {"checks": [{"surface": "terms", "locale": ""}]},
            {"checks": [{"surface": "terms", "locale": ["fr"]}]},
            {"checks": [{"surface": "terms", "locale": "fr", "extra": True}]},
            {"extra": True},
        ):
            with self.subTest(update=update):
                self.write_json(self.scope, dict(initial, **update))
                self.assert_unverified("Notice scope unverified")
        for raw in ('{"project":"one","project":"two"}', "[", "x" * 16385):
            with self.subTest(size=len(raw)):
                self.scope.write_text(raw)
                self.assert_unverified("Notice scope unverified")

    def test_baseline_requires_the_project_and_exact_unique_coverage(self):
        initial = self.passing_baseline()
        import copy

        for change in (
            lambda value: value.update(project="other"),
            lambda value: value.pop("project"),
            lambda value: value["outcomes"].pop(),
            lambda value: value["outcomes"].append(value["outcomes"][0]),
            lambda value: value["outcomes"].__setitem__(1, value["outcomes"][0]),
            lambda value: value["outcomes"][0].update(locale="ja"),
            lambda value: value["outcomes"][0].update(http_status=True),
            lambda value: value["outcomes"][0].update(failures="none"),
        ):
            with self.subTest(change=change):
                value = copy.deepcopy(initial)
                change(value)
                self.write_json(self.baseline, value)
                self.assert_unverified("Notice evidence unavailable", "sample")

    def test_scope_is_private_owned_and_regular(self):
        self.passing_baseline()
        self.scope.chmod(0o644)
        self.assert_unverified("Notice scope unverified")
        self.scope.chmod(0o600)
        real = self.scope.with_name("original.json")
        self.scope.rename(real)
        self.scope.symlink_to(real)
        self.assert_unverified("Notice scope unverified")
        self.scope.unlink()
        import os

        os.link(real, self.scope)
        self.assert_unverified("Notice scope unverified")
        self.scope.unlink()
        real.rename(self.scope)
        parent = self.scope.parent
        parent.chmod(0o777)
        self.assert_unverified("Notice scope unverified")
        parent.chmod(0o700)
        original = parent.with_name("original")
        parent.rename(original)
        parent.symlink_to(original, target_is_directory=True)
        self.assert_unverified("Notice scope unverified")
        parent.unlink()
        original.rename(parent)


class ConcurrentRefreshTests(unittest.TestCase):
    def test_in_progress_save_cannot_be_overwritten_by_parallel_refresh(self):
        fixture = RefreshTests()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture.refresh(root, dashboard())
            destination = root / ".local/coordinator/live.json"
            original = destination.read_bytes()
            with sync._refresh_lock(destination):
                with self.assertRaises(sync.SyncError):
                    fixture.refresh(root, dashboard(NOW + 1), NOW + 1)
            self.assertEqual(original, destination.read_bytes())
            refreshed = fixture.refresh(root, dashboard(NOW + 1), NOW + 1)
            self.assertEqual(NOW + 1, refreshed["at"])
            self.assertEqual(0o600, (destination.parent / ".refresh.lock").stat().st_mode & 0o777)


class BoundedTransportTests(unittest.TestCase):
    def setUp(self):
        for key, value in [
            ("COORDINATOR_USER", "observer"),
            ("COORDINATOR_DASHBOARD", "/srv/observer/dashboard.json"),
        ]:
            guard = patch.object(sync, key, value)
            guard.start()
            self.addCleanup(guard.stop)
        guard = patch.object(sync, "COORDINATOR_IP", "192.0.2.1")
        guard.start()
        self.addCleanup(guard.stop)

    def local_pipe(self, script):
        native_popen = subprocess.Popen
        calls = []

        def substitute(argv, **kwargs):
            calls.append((argv, kwargs))
            return native_popen([sys.executable, "-c", script], **kwargs)

        return calls, substitute

    def test_transport_uses_fixed_read_only_ssh_arguments_and_bounded_pipes(self):
        calls, substitute = self.local_pipe("import os; os.write(1, b'fixture')")
        with patch("deploy.sync.subprocess.Popen", side_effect=substitute):
            self.assertEqual(b"fixture", sync._fetch())
        self.assertEqual(sync.SSH_ARGV[:-2], calls[0][0][:-2])
        self.assertEqual("observer@192.0.2.1", calls[0][0][-2])
        self.assertEqual("cat -- /srv/observer/dashboard.json", calls[0][0][-1])
        self.assertEqual(subprocess.DEVNULL, calls[0][1]["stdin"])
        for flag in (
            "StrictHostKeyChecking=yes",
            "BatchMode=yes",
            "ForwardAgent=no",
            "ClearAllForwardings=yes",
            "ConnectTimeout=8",
        ):
            self.assertIn(flag, calls[0][0])

    def test_oversized_stdout_stderr_nonzero_and_timeout_fail_without_network(self):
        for script, changes in (
            ("import os; os.write(1, b'x'*100)", {"MAX_BYTES": 32}),
            ("import os; os.write(2, b'x'*100)", {"MAX_STDERR": 32}),
            ("raise SystemExit(4)", {}),
            ("import time; time.sleep(2)", {"TIMEOUT": 0.05}),
        ):
            _, substitute = self.local_pipe(script)
            with (
                self.subTest(script=script),
                patch("deploy.sync.subprocess.Popen", side_effect=substitute),
                patch.multiple("deploy.sync", **changes) if changes else nullcontext(),
                self.assertRaises(sync.SyncError),
            ):
                sync._fetch()


class AccountConfigurationTests(unittest.TestCase):
    def test_missing_account_and_dashboard_never_open_transport(self):
        for user, path in [("", "/srv/app/dashboard.json"), ("observer", "")]:
            with patch.multiple(
                sync, COORDINATOR_IP="192.0.2.1", COORDINATOR_USER=user, COORDINATOR_DASHBOARD=path
            ):
                with patch.object(sync.subprocess, "Popen") as process:
                    with self.assertRaises(sync.SyncError):
                        sync._fetch()
                    process.assert_not_called()

    def test_configured_path_is_one_quoted_remote_argument(self):
        import shlex

        path = "/srv/observer's data/dashboard.json"
        with patch.multiple(
            sync, COORDINATOR_IP="192.0.2.1", COORDINATOR_USER="observer", COORDINATOR_DASHBOARD=path
        ):
            with patch.object(sync.subprocess, "Popen", side_effect=OSError) as process:
                with self.assertRaises(OSError):
                    sync._fetch()
                argv = process.call_args.args[0]
                self.assertEqual(argv[-2], "observer@192.0.2.1")
                self.assertEqual(shlex.split(argv[-1]), ["cat", "--", path])

    def test_generalized_labels_are_preserved(self):
        value = dashboard()
        value["hostname"] = "Sample host"
        self.assertEqual(sync.validate(value, NOW)["hostname"], "Sample host")
