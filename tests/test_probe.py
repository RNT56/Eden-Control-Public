"""Portable probe tests never contact a server or a container engine."""

import ast
import copy
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deploy import probe

CID = "a" * 64
AT = 1800000000


def container():
    return {
        "id": CID,
        "name": "/actual-app-api-1",
        "running": True,
        "status": "running",
        "health": None,
        "started_at": "2027-01-15T07:50:00Z",
        "restarts": 0,
        "project": "actual-app",
        "service": "api",
        "limits": {key: 0 for key in probe.LIMITS},
    }


class ProbeTests(unittest.TestCase):
    def fixture(self, family="Linux", labels=False, containers=False):
        def read(path, maximum=65536):
            return {
                "/proc/meminfo": "MemTotal: 8192 kB\nMemAvailable: 4096 kB\nSwapTotal: 1024 kB\nSwapFree: 512 kB\n",
                "/proc/uptime": "123.5 9.0",
                "/proc/stat": "cpu 100 20 30 400 50 6 7 8 999 888\ncpu0 10 0 1 4\n",
                "/etc/os-release": "ID=ubuntu\n",
            }.get(str(path))

        def run(argv):
            if argv[-2:] == ["-n", "hw.memsize"]:
                return "16777216"
            if argv[-2:] == ["-n", "hw.physmem"]:
                return "16777216"
            if argv[-2:] == ["-n", "kern.boottime"]:
                return "{ sec = 1799999000, usec = 0 }"
            if argv[-2:] == ["-n", "vm.swapusage"]:
                return "total = 2.00M used = 1.00M free = 1.00M"
            if argv[-2:] == ["-n", "kern.cp_time"]:
                return "1 2 3 4 50"
            if argv[-2:] == ["-n", "hw.pagesize"]:
                return "4096"
            if argv[-1].startswith("vm.stats.vm.v_"):
                return "100"
            if argv[-1].endswith("vm_stat"):
                return "Mach Virtual Memory Statistics: (page size of 4096 bytes)\nPages free: 10.\nPages inactive: 20.\nPages speculative: 5.\n"
            if "ps" in argv:
                return CID
            if "inspect" in argv:
                return json.dumps(container())
            if "systemctl" in argv[0]:
                return "ssh.service loaded active running OpenSSH\napp.service loaded active running Private details excluded"
            if "launchctl" in argv[0]:
                return "PID Status Label\n123 0 com.example.app\n- 0 inactive.app"
            if "service" in argv[0]:
                return "/usr/local/etc/rc.d/example\n"
            if "sc.exe" in argv[0]:
                return "SERVICE_NAME: ExampleService\n        STATE              : 4 RUNNING\n"
            raise AssertionError(argv)

        def prefixes(engine, platform):
            return (
                ["/usr/bin/" + engine, "--host", "unix:///fixed.sock"]
                if containers and engine == "docker"
                else None
            )

        with (
            patch.object(probe, "_read", side_effect=read),
            patch.object(probe, "_tool", side_effect=lambda name: "/usr/bin/" + name),
            patch.object(probe, "_engine_argv", side_effect=prefixes),
            patch.object(
                probe,
                "_darwin_cpu",
                side_effect=lambda system: system.update(cpu_ticks_total=1000, cpu_ticks_idle=500),
            ),
            patch.object(
                probe,
                "_windows",
                side_effect=lambda mem, sys: (
                    mem.update(total_bytes=1000000, available_bytes=500000, source="windows-memory-status"),
                    sys.update(uptime_seconds=321),
                ),
            ),
        ):
            return probe.collect(include_labels=labels, runner=run, family=family, now=AT)

    def test_linux_aggregate_only_and_no_service_health_assumption(self):
        value = self.fixture()
        self.assertEqual(value["system"]["distribution"], "ubuntu")
        self.assertEqual(value["system"]["uptime_seconds"], 123)
        self.assertEqual(value["memory"]["total_bytes"], 8192 * 1024)
        self.assertEqual(value["memory"]["available_bytes"], 4096 * 1024)
        self.assertEqual(len(value["services"]), 2)
        self.assertEqual(value["services"][0]["health"], "unknown")
        self.assertNotIn("ssh.service", json.dumps(value))
        self.assertNotIn("Private details", json.dumps(value))
        self.assertNotIn("/usr/", json.dumps(value))

    def test_macos_and_freebsd_use_explicit_memory_sources(self):
        mac = self.fixture("Darwin")
        self.assertEqual(mac["memory"]["total_bytes"], 16777216)
        self.assertEqual(mac["memory"]["available_bytes"], 35 * 4096)
        self.assertEqual(mac["memory"]["source"], "vm-stat-reclaimable-estimate")
        self.assertEqual(mac["memory"]["swap_total_bytes"], 2 * 1024**2)
        self.assertEqual(len(mac["services"]), 1)
        bsd = self.fixture("FreeBSD")
        self.assertEqual(bsd["memory"]["available_bytes"], 300 * 4096)
        self.assertEqual(bsd["services"][0]["state"], "enabled")
        self.assertEqual(bsd["services"][0]["health"], "unknown")

    def test_windows_aggregate_and_active_services(self):
        value = self.fixture("Windows")
        self.assertEqual(value["memory"]["source"], "windows-memory-status")
        self.assertEqual(value["system"]["uptime_seconds"], 321)
        self.assertIsNone(value["memory"]["swap_total_bytes"])
        self.assertEqual(value["services"][0]["health"], "unknown")

    def test_container_names_are_opt_in_and_running_is_not_healthy(self):
        hidden = self.fixture(containers=True)
        shown = self.fixture(labels=True, containers=True)
        self.assertEqual(hidden["services"], [])
        service = shown["engines"][0]["containers"][0]
        self.assertEqual(service["label"], "actual-app-api-1")
        self.assertEqual(service["project_label"], "actual-app")
        self.assertEqual(service["service_label"], "api")
        self.assertEqual(service["health"], "not-configured")
        self.assertIsNone(service["usage"]["cpu_pct"])
        self.assertEqual(hidden["engines"][0]["containers"][0]["id"], service["id"])
        self.assertNotIn("actual-app", json.dumps(hidden))
        self.assertNotIn(CID, json.dumps(shown))

    def test_only_local_engine_endpoints_are_constructed(self):
        with (
            patch.object(probe, "_tool", return_value="/usr/bin/docker"),
            patch.object(Path, "exists", return_value=True),
            patch.object(Path, "is_socket", return_value=True),
        ):
            argv = probe._engine_argv("docker", "Linux")
            self.assertEqual(argv, ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"])
            podman = probe._engine_argv("podman", "Linux")
            self.assertEqual(podman[1:3], ["--remote", "--url"])
            self.assertTrue(podman[3].startswith("unix:///"))
            self.assertNotIn("ssh://", " ".join(argv + podman))
            self.assertIsNone(probe._engine_argv("podman", "Windows"))

    def test_malformed_engine_response_does_not_expose_raw_error(self):
        with (
            patch.object(
                probe,
                "_engine_argv",
                side_effect=lambda name, family: ["docker", "--host", "unix:///fixed"]
                if name == "docker"
                else None,
            ),
            patch.object(probe, "_tool", return_value=None),
        ):

            def run(argv):
                return "../private" if "ps" in argv else ""

            value = probe.collect(runner=run, family="Linux", now=AT)
        self.assertIn("docker-invalid", value["errors"])
        self.assertEqual(value["engines"][0]["containers"], [])
        self.assertNotIn("../private", json.dumps(value))

    def test_absent_service_manager_is_not_an_empty_verified_inventory(self):
        with (
            patch.object(probe, "_tool", return_value=None),
            patch.object(probe, "_engine_argv", return_value=None),
        ):
            observation = probe.collect(family="Linux")
        self.assertIn("services-unavailable", observation["errors"])
        self.assertEqual([], observation["services"])

    def test_unavailable_platform_fields_remain_null(self):
        with (
            patch.object(probe, "_read", return_value=None),
            patch.object(probe, "_tool", return_value=None),
            patch.object(probe, "_engine_argv", return_value=None),
        ):
            value = probe.collect(runner=lambda args: "", family="OpenBSD", now=AT)
        self.assertIsNone(value["memory"]["available_bytes"])
        self.assertIsNone(value["system"]["uptime_seconds"])
        self.assertIn("memory-unavailable", value["errors"])
        unknown = self.fixture("Other")
        self.assertIn("unsupported-platform", unknown["errors"])

    def test_sanitizer_removes_extras_and_refuses_fake_measurements(self):
        value = self.fixture(containers=True)
        value["environment"] = {"secret": "never send"}
        value["system"]["hostname"] = "private-host"
        value["engines"][0]["containers"][0]["mounts"] = ["/production"]
        result = probe.sanitize(value)
        self.assertNotIn("secret", json.dumps(result))
        self.assertNotIn("hostname", result["system"])
        self.assertNotIn("mounts", result["engines"][0]["containers"][0])
        for mutate in (
            lambda x: x["memory"].update(available_bytes=-1),
            lambda x: x["system"].update(load1=float("nan")),
            lambda x: x["engines"][0]["containers"][0]["usage"].update(cpu_pct=0),
            lambda x: x["engines"][0]["containers"][0].update(health="running"),
        ):
            broken = copy.deepcopy(result)
            mutate(broken)
            with self.assertRaises(ValueError):
                probe.sanitize(broken)
        for value in ({}, [], {"schema": probe.SCHEMA}):
            with self.assertRaises(ValueError):
                probe.sanitize(value)

    def test_normalization_rejects_inconsistent_observations(self):
        value = self.fixture(containers=True)
        value["services"] = self.fixture()["services"]
        for label, change in (
            ("family", lambda x: x["system"].update(family="UnknownOS")),
            ("memory", lambda x: x["memory"].update(available_bytes=x["memory"]["total_bytes"] + 1)),
            ("swap", lambda x: x["memory"].update(swap_total_bytes=1, swap_free_bytes=2)),
            ("origin", lambda x: x["memory"].update(source="unreported")),
            ("disk", lambda x: x["disk"].update(total_bytes=1, available_bytes=2)),
            ("alias", lambda x: x["engines"][0]["containers"][0].update(id="invalid")),
            ("group", lambda x: x["engines"][0]["containers"][0].update(service="invalid")),
            ("age", lambda x: x["engines"][0]["containers"][0].update(started_at=AT, age_seconds=1)),
            (
                "clock",
                lambda x: x["engines"][0]["containers"][0]["usage"].update(clock_ns=x["clock_ns"] + 1),
            ),
            ("engine list", lambda x: x.update(engines=None)),
            ("duplicate engine", lambda x: x.update(engines=x["engines"][:1] * 2)),
            ("no engine", lambda x: x["engines"][0].update(status="unavailable")),
            ("service list", lambda x: x.update(services=None)),
            ("duplicate service", lambda x: x.update(services=x["services"][:1] * 2)),
            ("service health", lambda x: x["services"][0].update(health="healthy")),
            ("diagnostics", lambda x: x.update(errors=["unknown"])),
        ):
            with self.subTest(field=label):
                malformed = copy.deepcopy(value)
                change(malformed)
                with self.assertRaises(ValueError):
                    probe.sanitize(malformed)
        self.assertEqual(probe.sanitize(value), value)

    def test_sensitive_names_cannot_escape_opt_in_label_filter(self):
        for name in (
            "/home/operator/keys",
            "password",
            "admin@example.org",
            "10.20.30.40",
            "ghp_abcdefghijklmnopqrstuvwxyz",
        ):
            self.assertEqual(probe._label(name, "Service example"), "Service example")
        self.assertEqual(probe._label("/sample-stack-api-1", "fallback"), "sample-stack-api-1")

    def test_service_count_and_container_count_are_bounded(self):
        with patch.object(probe, "_tool", return_value="systemctl"):
            rows, truncated = probe._services(
                "Linux",
                lambda args: "\n".join(
                    "service" + str(i) + ".service loaded active running" for i in range(100)
                ),
                True,
            )
        self.assertEqual(len(rows), 64)
        self.assertTrue(truncated)
        ids = [format(i, "064x") for i in range(70)]

        def run(args):
            if "ps" in args:
                return "\n".join(ids)
            return "\n".join(
                json.dumps(dict(container(), id=cid, name="service-" + str(i)))
                for i, cid in enumerate(ids[:64])
            )

        with tempfile.TemporaryDirectory() as td:
            rows, truncated = probe._containers(
                "docker", ["docker", "--host", "unix:///fixed"], run, False, AT, 1, Path(td)
            )
        self.assertEqual(len(rows), 64)
        self.assertTrue(truncated)

    def test_standalone_source_is_python38_and_has_no_project_import(self):
        source = Path(probe.__file__).read_text()
        ast.parse(source, feature_version=(3, 8))
        modules = []
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                modules.extend(item.name for item in node.names)
            elif isinstance(node, ast.ImportFrom):
                modules.append(node.module)
        self.assertFalse(
            any(name.startswith(("deploy", "coordinator", "worker", "verifier")) for name in modules)
        )
        self.assertNotIn("shell=True", source)

    def test_linux_cpu_totals_exclude_guest_and_include_iowait_as_idle(self):
        value = self.fixture()
        self.assertEqual(value["system"]["cpu_ticks_total"], 621)
        self.assertEqual(value["system"]["cpu_ticks_idle"], 450)
        system = {"cpu_ticks_total": None, "cpu_ticks_idle": None}
        with patch.object(
            probe,
            "_read",
            side_effect=lambda path, *args: "cpu 1 -2 3 4\n" if str(path) == "/proc/stat" else None,
        ):
            probe._linux({}, system, None, AT)
        self.assertIsNone(system["cpu_ticks_total"])

    def test_optional_counter_pair_accepts_older_records_and_rejects_bad_values(self):
        original = self.fixture()
        original["system"].pop("cpu_ticks_total")
        original["system"].pop("cpu_ticks_idle")
        old = probe.sanitize(original)
        self.assertIsNone(old["system"]["cpu_ticks_total"])
        self.assertIsNone(old["system"]["cpu_ticks_idle"])
        for total, idle in ((100, 101), (-1, 0), (100, None), (None, 10), (True, 0), (1.5, 0)):
            broken = copy.deepcopy(old)
            broken["system"].update(cpu_ticks_total=total, cpu_ticks_idle=idle)
            with self.assertRaises(ValueError):
                probe.sanitize(broken)

    def test_bsd_cpu_ticks_are_validated_and_unverified_variants_stay_unknown(self):
        self.assertEqual(self.fixture("FreeBSD")["system"]["cpu_ticks_total"], 60)
        self.assertEqual(self.fixture("FreeBSD")["system"]["cpu_ticks_idle"], 50)
        system = {"cpu_ticks_total": None, "cpu_ticks_idle": None}
        with patch.object(probe, "_sysctl", return_value="1 2 3 4 5 6"):
            probe._bsd_cpu(system, None, "FreeBSD")
        self.assertIsNone(system["cpu_ticks_total"])
        with patch.object(probe, "_sysctl") as query:
            probe._bsd_cpu(system, None, "OpenBSD")
        query.assert_not_called()

    def test_windows_getsystemtimes_uses_kernel_plus_user_with_idle_included(self):
        from unittest.mock import Mock

        function = Mock()

        def measure(idle, kernel, user):
            idle._obj.low = 70
            kernel._obj.low = 100
            user._obj.low = 50
            return 1

        function.side_effect = measure
        api = SimpleNamespace(kernel32=SimpleNamespace(GetSystemTimes=function))
        system = {"cpu_ticks_total": None, "cpu_ticks_idle": None}
        with patch.object(probe.ctypes, "windll", api, create=True):
            probe._windows_cpu(system)
        self.assertEqual(system, {"cpu_ticks_total": 150, "cpu_ticks_idle": 70})

    def test_darwin_mach_ticks_use_user_system_idle_nice_counters(self):
        from unittest.mock import Mock

        api = Mock()
        api.mach_host_self.return_value = 123

        def measure(host, flavor, ticks, count):
            self.assertEqual((host, flavor), (123, 3))
            for i, value in enumerate((10, 20, 70, 5)):
                ticks[i] = value
            count._obj.value = 4
            return 0

        api.host_statistics.side_effect = measure
        system = {"cpu_ticks_total": None, "cpu_ticks_idle": None}
        with patch.object(probe.ctypes, "CDLL", return_value=api):
            probe._darwin_cpu(system)
        self.assertEqual(system, {"cpu_ticks_total": 105, "cpu_ticks_idle": 70})
        with patch.object(probe.ctypes, "CDLL", side_effect=OSError()):
            probe._darwin_cpu({"cpu_ticks_total": None, "cpu_ticks_idle": None})

    def test_rootless_docker_local_socket_and_podman_metadata_template(self):
        def exists(path):
            return str(path) == "/run/user/1000/docker.sock"

        with (
            patch.object(probe, "_tool", return_value="/usr/bin/docker"),
            patch.object(probe.os, "getuid", return_value=1000),
            patch.object(Path, "exists", autospec=True, side_effect=exists),
            patch.object(Path, "is_socket", return_value=True),
        ):
            self.assertEqual(
                probe._engine_argv("docker", "Linux"),
                ["/usr/bin/docker", "--host", "unix:///run/user/1000/docker.sock"],
            )
        calls = []

        def run(args):
            calls.append(args)
            return CID if "ps" in args else json.dumps(container())

        with tempfile.TemporaryDirectory() as temp:
            probe._containers(
                "podman", ["podman", "--remote", "--url", "unix:///fixed"], run, True, AT, 1, Path(temp)
            )
        self.assertIn(probe.PODMAN_FORMAT, calls[1])
        self.assertIn("io.podman.compose.project", probe.PODMAN_FORMAT)
        self.assertIn("State.Healthcheck", probe.PODMAN_FORMAT)

    def test_local_unprivileged_probe_returns_valid_bounded_json(self):
        result = subprocess.run(
            [__import__("sys").executable, probe.__file__],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
        )
        value = probe.sanitize(json.loads(result.stdout))
        self.assertLess(len(result.stdout), probe.MAX_OUTPUT)
        self.assertGreater(value["system"]["cpu_count"], 0)
        self.assertGreater(value["disk"]["total_bytes"], 0)
        self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
