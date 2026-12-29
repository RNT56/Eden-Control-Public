"""Fleet contracts use fixed fake Docker responses and temporary cgroup files only."""

import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import fleet

CID = "a" * 64
SECOND = "b" * 64
AT = 1800000000
START = "2027-01-15T07:50:00Z"


def row(cid=CID, name="/eden-control-coordinator-1"):
    return {
        "id": cid,
        "name": name,
        "running": True,
        "status": "running",
        "health": "healthy",
        "started_at": START,
        "restarts": 0,
        "limits": {
            "memory_bytes": 1610612736,
            "memory_swap_bytes": 1610612736,
            "nano_cpus": 2000000000,
            "cpu_quota": 0,
            "cpu_period": 0,
            "pids": 128,
        },
    }


class FleetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def counters(self, cid=CID, memory=1234, cpu=5000, layout="systemd"):
        group = (
            self.root / "system.slice" / ("docker-" + cid + ".scope")
            if layout == "systemd"
            else self.root / "docker" / cid
        )
        group.mkdir(parents=True, exist_ok=True)
        (group / "memory.current").write_text(str(memory) + "\n")
        (group / "cpu.stat").write_text("usage_usec " + str(cpu) + "\nuser_usec 10\nsystem_usec 20\n")
        return group

    def collect(self, rows=None, previous=None, clock=1000000000):
        rows = [row()] if rows is None else rows
        values = ["\n".join(item["id"] for item in rows), "\n".join(json.dumps(item) for item in rows)]
        calls = []

        def command(*args):
            calls.append(args)
            return values[len(calls) - 1]

        result = fleet.collect(previous, command=command, cgroup_root=self.root, now=AT, clock_ns=clock)
        return result, calls

    def test_batch_is_fixed_and_captures_actual_v2_counters(self):
        self.counters()
        self.counters(SECOND, memory=100, cpu=900)
        value, calls = self.collect([row(), row(SECOND, "/sample-stack-api-1")])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], ("docker", "ps", "-q", "--no-trunc"))
        self.assertEqual(calls[1][:5], ("docker", "inspect", "--type", "container", "--format"))
        self.assertEqual(calls[1][-2:], (CID, SECOND))
        self.assertEqual(calls[1][5], fleet.FORMAT)
        self.assertNotIn(".Config.Env", fleet.FORMAT)
        self.assertNotIn(".Mounts", fleet.FORMAT)
        service = next(item for item in value["containers"] if item["project"] == "eden")
        self.assertEqual(service["id"], "eden-coordinator")
        self.assertEqual(service["usage"]["memory_bytes"], 1234)
        self.assertEqual(service["usage"]["cpu_usage_ns"], 5000000)
        self.assertIsNone(service["usage"]["cpu_pct"])
        self.assertEqual(service["availability"]["cpu"], "first-sample")
        self.assertTrue(value["complete"])
        self.assertNotIn(CID, json.dumps(value))
        self.assertNotIn("/sys/", json.dumps(value))
        self.assertEqual(len(value["groups"]), 2)

    def test_second_sample_derives_cpu_from_matching_monotonic_counters(self):
        group = self.counters(cpu=1000000)
        old, _ = self.collect(clock=1000000000)
        (group / "cpu.stat").write_text("usage_usec 1500000\n")
        current, _ = self.collect(previous=old, clock=2000000000)
        self.assertEqual(current["containers"][0]["usage"]["cpu_pct"], 50)
        self.assertEqual(current["containers"][0]["availability"]["cpu"], "available")
        (group / "cpu.stat").write_text("usage_usec 0\n")
        reset, _ = self.collect(previous=current, clock=3000000000)
        self.assertIsNone(reset["containers"][0]["usage"]["cpu_pct"])
        self.assertEqual(reset["containers"][0]["availability"]["cpu"], "counter-reset")

    def test_missing_cgroup_does_not_invent_zero_or_health(self):
        item = row()
        item["health"] = None
        for key in item["limits"]:
            item["limits"][key] = 0
        value, _ = self.collect([item])
        service = value["containers"][0]
        self.assertEqual(service["health"], "not-configured")
        self.assertIsNone(service["usage"]["memory_bytes"])
        self.assertIsNone(service["usage"]["cpu_usage_ns"])
        self.assertEqual(service["availability"], {"memory": "unavailable", "cpu": "unavailable"})
        self.assertTrue(all(v is None for v in service["limits"].values()))
        self.assertIsNone(value["groups"][0]["memory_bytes"])

    def test_cgroup_fallbacks_and_zero_is_an_actual_measurement(self):
        self.counters(layout="docker", memory=0, cpu=0)
        value, _ = self.collect()
        self.assertEqual(value["containers"][0]["usage"]["memory_bytes"], 0)
        self.assertEqual(value["containers"][0]["usage"]["source"], "cgroup-v2-docker")
        for path in (self.root / "docker" / CID).iterdir():
            path.unlink()
        for path, data in (
            (self.root / "memory/docker" / CID / "memory.usage_in_bytes", "80"),
            (self.root / "cpuacct/docker" / CID / "cpuacct.usage", "9000"),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data)
        value, _ = self.collect()
        self.assertEqual(value["containers"][0]["usage"]["source"], "cgroup-v1")
        self.assertEqual(value["containers"][0]["usage"]["cpu_usage_ns"], 9000)

    def test_unknown_names_are_opaque_and_secret_fields_are_never_transmitted(self):
        item = row(name="/private-customer-name-secret")
        item["Config"] = {"Env": ["PASSWORD=do-not-read"]}
        item["Mounts"] = [{"Source": "/home/operator/production/private"}]
        value, _ = self.collect([item])
        text = json.dumps(value)
        self.assertNotIn("private-customer", text)
        self.assertNotIn("PASSWORD", text)
        self.assertNotIn("/home/operator", text)
        self.assertEqual(value["containers"][0]["project"], "other")
        self.assertTrue(value["containers"][0]["id"].startswith("other-"))

    def test_invalid_inventory_and_command_failures_fail_closed(self):
        for raw in ("../escape", "a" * 64 + "\n" + "a" * 64, "a" * 65, "x" * fleet.MAX_BYTES + "x"):
            calls = []

            def command(*args):
                calls.append(args)
                return raw

            value = fleet.collect(command=command, cgroup_root=self.root, now=AT, clock_ns=1)
            self.assertFalse(value["complete"])
            self.assertEqual(value["errors"], ["inventory-invalid"])
            self.assertEqual(len(calls), 1)

        def failed(*args):
            raise subprocess.TimeoutExpired("docker", 15)

        value = fleet.collect(command=failed, now=AT, clock_ns=1)
        self.assertEqual(value["errors"], ["inventory-unavailable"])
        self.assertEqual(value["containers"], [])

    def test_inspect_failure_and_identity_mismatch_are_distinct(self):
        for response in ("not json", json.dumps(row(SECOND)), json.dumps({"id": CID})):
            calls = []

            def command(*args):
                calls.append(args)
                return CID if len(calls) == 1 else response

            value = fleet.collect(command=command, cgroup_root=self.root, now=AT, clock_ns=1)
            self.assertEqual(value["errors"], ["inspect-invalid"])
            self.assertEqual(value["containers"], [])

        def command(*args):
            if args[1] == "ps":
                return CID
            raise OSError("private host error")

        value = fleet.collect(command=command, cgroup_root=self.root, now=AT, clock_ns=1)
        self.assertEqual(value["errors"], ["inspect-unavailable"])
        self.assertNotIn("private host error", json.dumps(value))

    def test_start_age_and_scaled_instances_are_recorded(self):
        value, _ = self.collect([row(), row(SECOND, "/sample-sample-2")])
        self.assertEqual(len({item["id"] for item in value["containers"]}), 2)
        for item in value["containers"]:
            self.assertIsInstance(item["started_at"], int)
            self.assertEqual(item["age_seconds"], AT - item["started_at"])
        item = row()
        item["started_at"] = "2039-01-01T00:00:00Z"
        value, _ = self.collect([item])
        self.assertIsNone(value["containers"][0]["started_at"])
        self.assertIsNone(value["containers"][0]["age_seconds"])

    def test_transport_validator_drops_unapproved_fields_and_derives_labels(self):
        value, _ = self.collect()
        value["credentials"] = "private"
        value["containers"][0]["label"] = "Injected private name"
        value["containers"][0]["environment"] = ["secret"]
        value["groups"] = [{"label": "injected"}]
        clean = fleet.validate(value)
        self.assertNotIn("credentials", clean)
        self.assertEqual(clean["containers"][0]["label"], "Coordinator")
        self.assertNotIn("environment", clean["containers"][0])
        self.assertEqual(clean["groups"][0]["label"], "Eden-Control")
        for field, bad in [("cpu_pct", float("nan")), ("memory_bytes", -1), ("clock_ns", -1)]:
            altered = copy.deepcopy(clean)
            altered["containers"][0]["usage"][field] = bad
            with self.assertRaises(ValueError):
                fleet.validate(altered)

    def test_invalid_prior_and_unreadable_counters_preserve_unknowns(self):
        group = self.counters()
        (group / "cpu.stat").write_text("usage_usec invalid\n")
        (group / "memory.current").unlink()
        target = self.root / "private-counter"
        target.write_text("900")
        (group / "memory.current").symlink_to(target)
        value, _ = self.collect(previous={"schema": "wrong"})
        self.assertIn("previous-invalid", value["errors"])
        self.assertIsNone(value["containers"][0]["usage"]["memory_bytes"])
        self.assertIsNone(value["containers"][0]["usage"]["cpu_usage_ns"])
        for malformed in ({}, {"schema": fleet.SCHEMA, "complete": True}, []):
            with self.assertRaises(ValueError):
                fleet.validate(malformed)

    def test_default_command_never_uses_shell_and_has_timeout(self):
        with patch(
            "deploy.fleet.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "ok", "")
        ) as run:
            self.assertEqual(fleet._command("docker", "ps", "-q"), "ok")
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertEqual(run.call_args.kwargs["timeout"], 15)

    def test_empty_fleet_and_inventory_race_are_explicit(self):
        calls = []

        def empty(*args):
            calls.append(args)
            return ""

        value = fleet.collect(command=empty, now=AT, clock_ns=1)
        self.assertEqual(value["containers"], [])
        self.assertTrue(value["complete"])
        self.assertEqual(len(calls), 1)
        item = row()
        item["running"] = False
        item["status"] = "exited"
        value, _ = self.collect([item])
        self.assertFalse(value["complete"])
        self.assertIn("inventory-race", value["errors"])
        self.assertEqual(value["containers"][0]["status"], "exited")


if __name__ == "__main__":
    unittest.main()
