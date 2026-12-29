"""Offline contracts for the deployed observer; no host or Docker access."""

from contextlib import ExitStack
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import observer, ops, sync

START = 2000000000
CID = "c" * 64
IMAGE = "eden-control@sha256:" + "a" * 64
CONFIG = "sha256:" + "b" * 64


def baseline():
    return {
        "schema": "eden.passive-baseline/v1",
        "at": START,
        "actor": "fictional-operator",
        "checks": {
            "proxy": {
                "scope": "host",
                "label": "Routing configuration",
                "status": "pass",
                "fingerprint": "proxy-pin",
            },
            "services": {
                "scope": "host",
                "label": "Existing services",
                "status": "pass",
                "fingerprint": "peer-pin",
            },
            "archive-backup": {
                "scope": "project",
                "label": "Archive backup",
                "status": "fail",
                "fingerprint": "exit-1",
            },
            "archive-restore": {
                "scope": "project",
                "label": "Archive restore verification",
                "status": "unknown",
                "fingerprint": "unavailable",
            },
        },
    }


def release():
    return {
        "image": IMAGE,
        "config": CONFIG,
        "canary_id": CID,
        "baseline_digest": ops.baseline_digest(baseline()),
    }


def observation(at=START):
    value = {
        "at": at,
        "canary_id": CID,
        "image": IMAGE,
        "started": "2033-05-18T03:33:20Z",
        "health": "healthy",
        "heartbeat_at": at,
        "unexpected_restarts": 0,
        "credentials": "read-only",
        "admission": "disabled",
        "publication": "disabled",
        "checks": copy.deepcopy(baseline()["checks"]),
        "baseline_digest": ops.baseline_digest(baseline()),
        "evidence_integrity": "verified",
        "credential_incident": False,
        "required_free_disk_bytes": 22 * ops.GIB,
        "peers_unchanged": True,
        "memory": {"MemTotal": 8 * ops.GIB, "MemAvailable": 4 * ops.GIB},
        "disk_total": 100 * ops.GIB,
        "disk_available": 50 * ops.GIB,
        "cpu_count": 4,
        "memory_bytes": 60 * 1024**2,
        "state_bytes": 1024,
        "load": 0.3,
        "clock_ns": 1000000000,
        "usage_us": 100000,
        "cpu_pct": None,
        "restarts": 0,
    }
    value["watchdog"] = ops.passive_watchdog(value, current_time=at, baseline=baseline())
    return value


def fleet_snapshot(at=START, clock=1000000000):
    return {
        "schema": "eden.fleet/v1",
        "at": at,
        "clock_ns": clock,
        "containers": [],
        "groups": [],
        "errors": [],
        "complete": True,
    }


def container():
    return {
        "Id": CID,
        "Image": CONFIG,
        "RestartCount": 0,
        "HostConfig": {
            "Privileged": False,
            "ReadonlyRootfs": True,
            "NetworkMode": "none",
            "PortBindings": {},
            "CapAdd": [],
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "Memory": observer.MEMORY,
            "MemorySwap": observer.MEMORY,
            "NanoCpus": 500000000,
            "PidsLimit": 64,
            "Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=16777216,uid=10001,gid=10001,mode=0700"},
        },
        "Config": {
            "Image": IMAGE,
            "User": "10001:10001",
            "Cmd": ["python3", "-m", "coordinator", "serve"],
            "Entrypoint": None,
            "Env": ["PATH=/usr/bin", "EDEN_READ_ONLY=1", "EDEN_DB=/state/eden.sqlite3"],
        },
        "State": {
            "Running": True,
            "Pid": 1234,
            "StartedAt": "2033-05-18T03:33:20Z",
            "Health": {"Status": "healthy"},
        },
        "Mounts": [{"Type": "volume", "Name": "sample_eden-state", "Destination": "/state"}],
    }


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name).resolve()
        self.configuration = self.state / "routing.conf"
        self.configuration.write_text("sample configuration")
        self.configuration.chmod(0o600)
        self.profile = {
            "compose_project": "sample",
            "label": "Sample host",
            "configuration_files": {
                "proxy": {"path": str(self.configuration), "label": "Routing configuration"}
            },
            "service_checks": {
                "archive-backup": {"unit": "sample-backup.service", "label": "Archive backup"},
                "archive-restore": {
                    "unit": "sample-restore.service",
                    "label": "Archive restore verification",
                },
            },
        }
        ops.atomic_json(self.state / "observer-profile.json", self.profile)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(observer, "STATE", self.state))
        # Every external-process path is blocked, even if a test forgets a mock.
        self.stack.enter_context(
            patch("subprocess.run", side_effect=AssertionError("external command forbidden"))
        )
        self.stack.enter_context(
            patch("subprocess.Popen", side_effect=AssertionError("external process forbidden"))
        )
        self.stack.enter_context(
            patch("socket.create_connection", side_effect=AssertionError("network forbidden"))
        )
        self.stack.enter_context(patch.object(ops, "now", return_value=START))
        self.stack.enter_context(patch.object(observer.fleet, "collect", return_value=None))

    def seed(self, samples=None):
        ops.atomic_json(self.state / "baseline.json", baseline())
        ops.atomic_json(self.state / "release.json", release())
        if samples is not None:
            ops.atomic_json(self.state / "samples.json", samples)

    def inspect(self, value):
        with patch.object(observer, "command", return_value=json.dumps([value])) as command:
            result = observer.inspect_service(release())
        command.assert_called_once_with("docker", "inspect", "--type", "container", "sample-coordinator-1")
        return result

    def test_exact_container_identity_and_bounded_authority_are_accepted(self):
        identity = self.inspect(container())
        self.assertEqual(identity["canary_id"], CID)
        self.assertEqual(identity["health"], "healthy")
        self.assertEqual(identity["restarts"], 0)
        value = container()
        value["HostConfig"]["SecurityOpt"] = ["no-new-privileges"]
        self.assertEqual(self.inspect(value), identity)

    def test_container_release_resource_and_authority_changes_are_rejected(self):
        changes = [
            ("Image", CONFIG + "changed"),
            ("Config.Image", IMAGE + "changed"),
            ("Config.User", "0:0"),
            ("Config.Cmd", ["sh"]),
            ("Config.Entrypoint", ["sh"]),
            ("Config.Env", ["EDEN_READ_ONLY=0", "EDEN_DB=/state/eden.sqlite3"]),
            ("Config.Env", ["EDEN_READ_ONLY=1", "EDEN_DB=/state/eden.sqlite3", "TOKEN=fixture"]),
            ("HostConfig.Privileged", True),
            ("HostConfig.ReadonlyRootfs", False),
            ("HostConfig.NetworkMode", "host"),
            ("HostConfig.PortBindings", {"80/tcp": [{"HostPort": "80"}]}),
            ("HostConfig.CapAdd", ["SYS_ADMIN"]),
            ("HostConfig.CapDrop", []),
            ("HostConfig.SecurityOpt", ["seccomp:unconfined"]),
            ("HostConfig.Memory", observer.MEMORY + 1),
            ("HostConfig.MemorySwap", observer.MEMORY * 2),
            ("HostConfig.NanoCpus", 1000000000),
            ("HostConfig.PidsLimit", 100),
            ("HostConfig.Tmpfs", {}),
            ("Mounts", [{"Type": "bind", "Name": "production", "Destination": "/state"}]),
            ("Mounts", [{"Type": "volume", "Name": "other-state", "Destination": "/state"}]),
            ("State.Running", False),
        ]
        for path, replacement in changes:
            value = container()
            target = value
            parts = path.split(".")
            for part in parts[:-1]:
                target = target[part]
            target[parts[-1]] = replacement
            with self.subTest(path=path, replacement=replacement), self.assertRaises(ValueError):
                self.inspect(value)

    def test_image_identity_requires_fixed_immutable_digest(self):
        with patch.object(observer, "command", return_value=CONFIG) as command:
            self.assertEqual(observer.image_id(IMAGE), CONFIG)
            command.assert_called_once_with("docker", "image", "inspect", IMAGE, "--format", "{{.Id}}")
        for image in ("eden-control:latest", "another@sha256:" + "a" * 64):
            with patch.object(observer, "command") as command, self.assertRaises(ValueError):
                observer.image_id(image)
            command.assert_not_called()

    def test_host_inventory_excludes_coordinator_and_compares_only_peer_metadata(self):
        peers = ["/database 2033-start 0 healthy", "/sample 2033-start 0 healthy"]
        calls = []

        def command(*args):
            calls.append(args)
            if args[:2] == ("docker", "ps"):
                return "a" * 64 + " " + CID
            self.assertEqual(args[:4], ("docker", "inspect", "-f", observer.PEERS))
            return "\n".join(peers + ["/" + "sample-coordinator-1" + " 2033-start 0 healthy"])

        with (
            patch.object(observer, "command", side_effect=command),
            patch.object(observer, "project_checks", return_value={}),
            patch.object(ops, "digest", return_value="proxy-pin"),
        ):
            checks, observed = observer.host_checks()
        self.assertEqual(observed, peers)
        self.assertEqual(checks["services"]["status"], "pass")
        self.assertEqual(checks["services"]["fingerprint"], ops.baseline_digest(peers))
        self.assertEqual(len(calls), 2)
        with (
            patch.object(observer, "command", return_value="not-a-container-id") as command,
            self.assertRaises(ValueError),
        ):
            observer.host_checks()
        command.assert_called_once()

    def test_project_probe_failures_and_absent_timestamps_are_reported_truthfully(self):
        with patch.object(
            observer,
            "command",
            side_effect=[
                "Result=exit-code\nExecMainStatus=1\nExecMainExitTimestamp=Wed observed",
                "Result=success\nExecMainStatus=0\nExecMainExitTimestamp=",
            ],
        ):
            checks = observer.project_checks()
        self.assertEqual(checks["archive-backup"]["status"], "fail")
        self.assertEqual(checks["archive-backup"]["fingerprint"], "exit-1")
        self.assertEqual(checks["archive-restore"]["status"], "unknown")
        with patch.object(observer, "command", side_effect=OSError("unavailable")):
            checks = observer.project_checks()
        self.assertTrue(all(check["status"] == "unknown" for check in checks.values()))

    def test_baseline_is_captured_once_before_service_or_volume_exists(self):
        checks = baseline()["checks"]
        peers = ["/database start 0 healthy"]
        with (
            patch.object(observer, "command", side_effect=["", "", "fictional-operator"]) as command,
            patch.object(observer, "host_checks", return_value=(checks, peers)),
            patch.object(ops, "inventory", return_value={"state_bytes": 1234}),
        ):
            result = observer.capture_baseline()
        self.assertEqual(result["inventory"]["state_bytes"], 0)
        self.assertEqual(result["baseline"]["checks"], checks)
        self.assertEqual(ops.read_json(self.state / "peers.json"), peers)
        self.assertEqual(command.call_count, 3)
        with (
            patch.object(observer, "command") as command,
            self.assertRaisesRegex(ValueError, "already frozen"),
        ):
            observer.capture_baseline()
        command.assert_not_called()

    def test_measure_derives_cpu_from_monotonic_cgroup_deltas_without_docker_stats(self):
        ops.atomic_json(self.state / "peers.json", ["/database start 0 healthy"])
        identity = {
            "canary_id": CID,
            "restarts": 0,
            "pid": 1234,
            "started": observation()["started"],
            "health": "healthy",
        }
        status = {
            "read_only": True,
            "counts": {},
            "pending_operations": 0,
            "heartbeat_at": START,
            "admission": "disabled",
            "publication": "disabled",
        }
        calls = []

        def command(*args):
            calls.append(args)
            self.assertEqual(args[:3], ("docker", "exec", CID))
            return json.dumps(status) if args[-1] == "status" else "1024"

        def counter(path, *args, **kwargs):
            self.assertTrue(str(path).startswith("/sys/fs/cgroup/system.slice/docker-" + CID + ".scope/"))
            return "62914560" if path.name == "memory.current" else "usage_usec 160000\nuser_usec 100000"

        metrics = {
            key: copy.deepcopy(observation()[key])
            for key in ("memory", "disk_total", "disk_available", "cpu_count")
        }
        previous = observation()
        with (
            patch.object(observer, "inspect_service", return_value=identity),
            patch.object(Path, "read_text", autospec=True, side_effect=counter),
            patch.object(observer.time, "monotonic_ns", return_value=301000000000),
            patch.object(ops, "inventory", return_value=metrics),
            patch.object(observer, "command", side_effect=command),
            patch.object(
                observer, "host_checks", return_value=(baseline()["checks"], ["/database start 0 healthy"])
            ),
            patch.object(observer.os, "getloadavg", return_value=(0.3, 0.2, 0.1)),
        ):
            result = observer.measure(release(), baseline(), previous)
            first = observer.measure(release(), baseline(), None)
            previous["started"] = "different-start"
            restarted = observer.measure(release(), baseline(), previous)
            status["counts"] = {"tasks": 1}
            unsafe = observer.measure(release(), baseline(), None)
        self.assertEqual(result["cpu_pct"], 0.02)
        self.assertEqual(result["memory_bytes"], 62914560)
        self.assertEqual(result["unexpected_restarts"], 0)
        self.assertTrue(result["peers_unchanged"])
        self.assertIsNone(first["cpu_pct"])
        self.assertIsNone(restarted["unexpected_restarts"])
        self.assertEqual(unsafe["credentials"], "invalid")
        self.assertTrue(unsafe["credential_incident"])
        self.assertEqual(unsafe["evidence_integrity"], "unknown")
        self.assertFalse(any("stats" in call for call in calls))

    def test_measure_rejects_replaced_canary_before_reading_host_cgroups(self):
        with (
            patch.object(observer, "inspect_service", return_value={"canary_id": "d" * 64}),
            patch.object(Path, "read_text") as read,
            self.assertRaisesRegex(ValueError, "container replaced"),
        ):
            observer.measure(release(), baseline(), None)
        read.assert_not_called()

    def test_dashboard_output_passes_actual_sync_validator(self):
        samples = [observation(START), observation(START + 300)]
        result = ops.passive_canary(samples, baseline(), current_time=START + 300)
        view = observer.dashboard(samples, result)
        self.assertEqual(sync.validate(view, START + 300), view)
        self.assertEqual(view["canary"]["status"], "observing")
        self.assertEqual({item["project"] for item in view["incidents"]}, {"Project"})
        self.assertTrue(all(gate["state"] == "closed" for gate in view["gates"][2:]))

    def test_baseline_changes_and_current_failures_stay_distinct_in_dashboard(self):
        sample = observation()
        sample["checks"]["proxy"]["fingerprint"] = "operator-route-change"
        sample["watchdog"] = ops.passive_watchdog(sample, current_time=START, baseline=baseline())
        self.assertEqual(sample["watchdog"]["issues"], [])
        self.assertFalse(sample["watchdog"]["stop_service"])
        verdict = ops.passive_canary([sample], baseline(), current_time=START)
        view = observer.dashboard([sample], verdict)
        self.assertEqual(view["canary"]["status"], "blocked")
        self.assertIn("Changed since startup", [item["detail"] for item in view["incidents"]])
        self.assertEqual(sync.validate(view, START), view)

    def test_collect_uses_comparative_watchdog_and_recovers_after_two_failures(self):
        self.seed()
        samples = [observation(START + index * 300) for index in range(4)]
        for sample in samples[:2]:
            sample["checks"]["services"]["status"] = "fail"
        results = []
        for sample in samples:
            with (
                patch.object(observer, "measure", return_value=sample),
                patch.object(ops, "now", return_value=sample["at"]),
            ):
                results.append(observer.collect(release()))
        self.assertFalse(results[0]["watchdog"]["stop_service"])
        self.assertTrue(results[1]["watchdog"]["stop_service"])
        self.assertTrue(results[2]["watchdog"]["recovery_notification"])
        self.assertFalse(results[3]["watchdog"]["recovery_notification"])
        self.assertEqual(results[3]["watchdog"]["independent_findings"], ["archive-backup"])
        self.assertIn("archive-restore", results[3]["watchdog"]["unknowns"])

    def test_collect_detects_scope_authority_and_resource_failures(self):
        for failure in ("scope", "admission", "integrity", "memory", "disk", "state"):
            with self.subTest(failure=failure):
                self.seed([])
                sample = observation()
                if failure == "scope":
                    sample["checks"]["proxy"]["scope"] = "project"
                elif failure == "admission":
                    sample["admission"] = "enabled"
                elif failure == "integrity":
                    sample["evidence_integrity"] = "unknown"
                elif failure == "memory":
                    sample["memory"]["MemAvailable"] = ops.GIB - 1
                elif failure == "disk":
                    sample["disk_available"] = 1
                else:
                    sample["state_bytes"] = ops.STATE_BUDGET
                with patch.object(observer, "measure", return_value=sample):
                    result = observer.collect(release())
                self.assertTrue(result["watchdog"]["issues"])
                self.assertEqual(
                    result["watchdog"]["stop_service"], failure in {"scope", "admission", "integrity"}
                )
                self.assertEqual(
                    ops.read_json(self.state / "dashboard.json")["canary"]["status"], "blocked"
                )

    def test_collect_rejects_changed_baseline_before_sampling(self):
        self.seed()
        changed = dict(release(), baseline_digest="f" * 64)
        with (
            patch.object(observer, "measure") as measure,
            self.assertRaisesRegex(ValueError, "baseline changed"),
        ):
            observer.collect(changed)
        measure.assert_not_called()
        self.assertFalse((self.state / "samples.json").exists())

    def test_collect_skips_early_sample_and_accepts_five_second_tolerance(self):
        self.seed([observation()])
        with (
            patch.object(ops, "now", return_value=START + 294),
            patch.object(observer, "measure") as measure,
        ):
            self.assertIsNone(observer.collect(release()))
        measure.assert_not_called()
        next_sample = observation(START + 295)
        with (
            patch.object(ops, "now", return_value=START + 295),
            patch.object(observer, "measure", return_value=next_sample) as measure,
        ):
            self.assertIs(observer.collect(release()), next_sample)
        measure.assert_called_once()
        self.assertEqual(len(ops.read_json(self.state / "samples.json")), 2)

    def test_first_complete_window_is_frozen_and_live_history_rolls(self):
        samples = [observation(START + index * 300) for index in range(observer.WINDOW - 1)]
        self.seed(samples)
        end = START + 48 * 3600
        with (
            patch.object(ops, "now", return_value=end),
            patch.object(observer, "measure", return_value=observation(end)),
        ):
            observer.collect(release())
        frozen = {
            name: (self.state / name).read_bytes()
            for name in ("initial-samples.json", "window.json", "verdict.json")
        }
        window = ops.read_json(self.state / "window.json")
        self.assertEqual(window["sha256"], ops.digest(self.state / "initial-samples.json"))
        self.assertEqual(window["verdict"]["decision"], "operator-review-required")
        self.assertFalse(window["verdict"]["automatic_promotion"])
        self.assertFalse(window["verdict"]["workload_promotion"])
        next_sample = observation(end + 300)
        with (
            patch.object(ops, "now", return_value=end + 300),
            patch.object(observer, "measure", return_value=next_sample),
            patch.object(ops, "passive_canary") as canary,
        ):
            observer.collect(release())
        canary.assert_not_called()
        self.assertEqual(frozen, {name: (self.state / name).read_bytes() for name in frozen})
        live = ops.read_json(self.state / "samples.json")
        self.assertEqual(len(live), observer.WINDOW)
        self.assertEqual(live[0]["at"], START + 300)
        view = ops.read_json(self.state / "dashboard.json")
        self.assertEqual(view["started_at"], START)
        self.assertEqual(view["canary"]["count"], observer.WINDOW)
        self.assertEqual(view["canary"]["elapsed"], 48 * 3600)
        self.assertEqual(sync.validate(view, end + 300), view)

    def test_timestamp_disorder_and_monitoring_gap_block_actual_dashboard_verdict(self):
        for at in (START, START - 1, START + 661):
            with self.subTest(at=at):
                samples = [observation(START), observation(at)]
                result = ops.passive_canary(samples, baseline(), current_time=max(START, at))
                self.assertIn(
                    "samples unordered or monitoring gap exceeds eleven minutes", result["failures"]
                )
                self.assertEqual(observer.dashboard(samples, result)["canary"]["status"], "blocked")

    def test_observer_stops_only_matching_canary_and_preserves_state(self):
        self.seed()
        for cid in (CID, "d" * 64):
            sample = observation()
            sample["canary_id"] = cid
            sample["watchdog"]["stop_service"] = True
            with (
                self.subTest(cid=cid),
                patch.object(observer, "image_id", return_value=CONFIG),
                patch.object(observer, "collect", return_value=sample),
                patch.object(observer, "command") as command,
                self.assertRaisesRegex(ValueError, "halted"),
            ):
                observer.run_observer(once=True)
            if cid == CID:
                command.assert_called_once_with("docker", "stop", "-t", "15", CID)
            else:
                command.assert_not_called()
            self.assertTrue((self.state / "baseline.json").exists())

    def test_loaded_image_change_fails_before_observation_or_stop(self):
        self.seed()
        with (
            patch.object(observer, "image_id", return_value="different-image"),
            patch.object(observer, "collect") as collect,
            patch.object(observer, "command") as command,
            self.assertRaisesRegex(ValueError, "image identity changed"),
        ):
            observer.run_observer(once=True)
        collect.assert_not_called()
        command.assert_not_called()

    def test_observer_waits_on_original_grid_without_accumulating_probe_latency(self):
        self.seed()
        for at, now, expected in (
            (START + 301, START + 310, 290),
            (START + 310, START + 320, 290),
            (START + 300, START + 700, 1),
        ):
            with self.subTest(at=at):
                ops.atomic_json(self.state / "dashboard.json", {"started_at": START, "at": at})
                with (
                    patch.object(observer, "image_id", return_value=CONFIG),
                    patch.object(observer, "collect", return_value=None),
                    patch.object(ops, "now", return_value=now),
                    patch.object(observer.time, "sleep", side_effect=StopIteration) as sleep,
                    self.assertRaises(StopIteration),
                ):
                    observer.run_observer()
                sleep.assert_called_once_with(expected)

    def test_temporary_collection_failures_retry_without_invented_samples(self):
        self.seed()
        with (
            patch.object(observer, "image_id", return_value=CONFIG),
            patch.object(observer, "collect", side_effect=OSError("fictional outage")) as collect,
            patch.object(observer.time, "sleep") as sleep,
            self.assertRaises(OSError),
        ):
            observer.run_observer()
        self.assertEqual(collect.call_count, 5)
        self.assertEqual(sleep.call_count, 4)
        self.assertEqual(ops.read_json(self.state / "last-error.json")["kind"], "OSError")
        self.assertFalse((self.state / "samples.json").exists())
        with (
            patch.object(observer, "image_id", return_value=CONFIG),
            patch.object(observer, "collect", side_effect=subprocess.TimeoutExpired("docker", 25)),
            patch.object(observer.time, "sleep") as sleep,
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            observer.run_observer(once=True)
        sleep.assert_not_called()


class OptionalFleetObserverTests(unittest.TestCase):
    setUp = ObserverTests.setUp
    seed = ObserverTests.seed

    def test_latest_fleet_uses_prior_counters_without_rewriting_canary_history(self):
        originals = [observation(START), observation(START + 300)]
        self.seed(originals)
        old = fleet_snapshot(START + 300)
        ops.atomic_json(self.state / "fleet.json", old)
        sample = observation(START + 600)
        sample["clock_ns"] = 2000000000
        current = fleet_snapshot(sample["at"], sample["clock_ns"])
        with (
            patch.object(observer, "measure", return_value=sample),
            patch.object(ops, "now", return_value=sample["at"]),
            patch.object(observer.fleet, "collect", return_value=current) as collect,
        ):
            observer.collect(release())
        collect.assert_called_once_with(
            previous=old, command=observer.command, now=sample["at"], clock_ns=sample["clock_ns"]
        )
        view = ops.read_json(self.state / "dashboard.json")
        self.assertEqual(current, view["fleet"])
        self.assertEqual(current, ops.read_json(self.state / "fleet.json"))
        saved = ops.read_json(self.state / "samples.json")
        self.assertEqual(originals, saved[:2])
        self.assertTrue(all("fleet" not in item for item in saved))
        self.assertEqual(3, view["canary"]["count"])
        self.assertFalse(sample["watchdog"]["stop_service"])
        expected = observer.dashboard(
            saved, ops.passive_canary(saved, baseline(), current_time=sample["at"])
        )
        self.assertEqual(expected["gates"], view["gates"])
        self.assertEqual(expected["checks"], view["checks"])
        self.assertEqual(view, sync.validate(view, sample["at"]))

    def test_optional_fleet_failure_does_not_halt_or_change_decision(self):
        prior = fleet_snapshot()
        for failure in (
            OSError("unavailable"),
            RuntimeError("collector failure"),
            {"schema": "invalid"},
            dict(fleet_snapshot(START + 300), complete=False, errors=["inventory-unavailable"]),
            fleet_snapshot(START + 299),
        ):
            with self.subTest(failure=failure):
                self.seed([observation()])
                ops.atomic_json(self.state / "fleet.json", prior)
                original = (self.state / "fleet.json").read_bytes()
                sample = observation(START + 300)
                kwargs = (
                    {"side_effect": failure}
                    if isinstance(failure, Exception)
                    else {"return_value": failure}
                )
                with (
                    patch.object(observer, "measure", return_value=sample),
                    patch.object(ops, "now", return_value=sample["at"]),
                    patch.object(observer.fleet, "collect", **kwargs),
                ):
                    result = observer.collect(release())
                self.assertFalse(result["watchdog"]["stop_service"])
                self.assertEqual([], result["watchdog"]["issues"])
                view = ops.read_json(self.state / "dashboard.json")
                self.assertNotIn("fleet", view)
                self.assertEqual(2, view["canary"]["count"])
                self.assertEqual(original, (self.state / "fleet.json").read_bytes())
                self.assertEqual("observing", view["canary"]["status"])

    def test_early_observation_does_not_fetch_optional_fleet(self):
        self.seed([observation()])
        with patch.object(observer.fleet, "collect") as collect:
            self.assertIsNone(observer.collect(release()))
        collect.assert_not_called()


class ProfileTests(unittest.TestCase):
    setUp = ObserverTests.setUp

    def test_missing_or_unreviewed_profile_prevents_commands(self):
        path = self.state / "observer-profile.json"
        path.unlink()
        with patch.object(observer, "command") as command:
            for call in (
                observer.host_checks,
                observer.project_checks,
                observer.capture_baseline,
                lambda: observer.inspect_service(release()),
                observer.run_observer,
            ):
                with self.assertRaisesRegex(ValueError, "profile required"):
                    call()
            command.assert_not_called()

    def test_profile_requires_private_file_and_explicit_check_targets(self):
        path = self.state / "observer-profile.json"
        for change in (
            {"service_checks": {}},
            {"configuration_files": {}},
            {"compose_project": "-option"},
            {"label": "sample\nlabel"},
            {"extra": "unknown"},
        ):
            with self.subTest(change=change):
                ops.atomic_json(path, dict(self.profile, **change))
                with self.assertRaises(ValueError):
                    observer.profile()
        row = copy.deepcopy(self.profile)
        row["service_checks"]["archive-restore"]["unit"] = "sample-backup.service"
        ops.atomic_json(path, row)
        with self.assertRaisesRegex(ValueError, "independent units"):
            observer.profile()
        ops.atomic_json(path, self.profile)
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            observer.profile()

    def test_path_links_writable_files_and_unit_options_are_rejected(self):
        path = self.state / "observer-profile.json"
        for target in ("relative.conf", str(self.state / "missing")):
            row = copy.deepcopy(self.profile)
            row["configuration_files"]["proxy"]["path"] = target
            ops.atomic_json(path, row)
            with self.assertRaises(ValueError):
                observer.profile()
        row = copy.deepcopy(self.profile)
        row["service_checks"]["archive-backup"]["unit"] = "--option.service"
        ops.atomic_json(path, row)
        with self.assertRaises(ValueError):
            observer.profile()
        ops.atomic_json(path, self.profile)
        self.configuration.chmod(0o666)
        with self.assertRaises(ValueError):
            observer.profile()
        self.configuration.chmod(0o600)
        link = self.state / "linked.conf"
        link.symlink_to(self.configuration)
        row = copy.deepcopy(self.profile)
        row["configuration_files"]["proxy"]["path"] = str(link)
        ops.atomic_json(path, row)
        with self.assertRaises(ValueError):
            observer.profile()

    def test_arbitrary_reviewed_units_and_compose_project_are_used(self):
        with patch.object(
            observer,
            "command",
            return_value="Result=success\nExecMainStatus=0\nExecMainExitTimestamp=recorded",
        ) as command:
            checks = observer.project_checks()
        self.assertEqual(list(checks), ["archive-backup", "archive-restore"])
        self.assertTrue(all(c["status"] == "pass" for c in checks.values()))
        self.assertEqual(
            [c.args[2] for c in command.call_args_list], ["sample-backup.service", "sample-restore.service"]
        )
        self.assertEqual(
            observer.names(dict(self.profile, compose_project="another")),
            ("another-coordinator-1", "another_eden-state"),
        )


if __name__ == "__main__":
    unittest.main()
