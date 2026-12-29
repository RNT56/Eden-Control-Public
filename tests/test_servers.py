"""Portable operator profiles use fictional snapshots and mocked local transports."""

from contextlib import ExitStack, redirect_stdout
import json
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from deploy import probe, servers

NOW = 1800000000


def discovery(at=NOW, *, labels=False, services=True, containers=False):
    value = {
        "schema": "eden.discovery/v1",
        "at": at,
        "clock_ns": 1000000000 + (at - NOW) * 1000000000,
        "labels_included": labels,
        "system": {
            "family": "Linux",
            "distribution": "ubuntu",
            "version": "fictional-version",
            "architecture": "x86_64",
            "cpu_count": 4,
            "uptime_seconds": 1000,
            "load1": 0.3,
            "load5": 0.2,
            "load15": 0.1,
        },
        "memory": {
            "total_bytes": 8000000000,
            "available_bytes": 5000000000,
            "swap_total_bytes": 1000000000,
            "swap_free_bytes": 900000000,
            "source": "proc-meminfo",
        },
        "disk": {
            "total_bytes": 100000000000,
            "available_bytes": 80000000000,
            "inodes_total": 1000000,
            "inodes_available": 900000,
        },
        "engines": [],
        "services": [],
        "errors": [],
        "duration_ms": 12,
        "truncated": False,
    }
    if services:
        value["services"] = [
            {
                "id": "service-" + "d" * 12,
                "label": "fictional-app.service",
                "state": "running",
                "health": "unknown",
                "kind": "service",
            }
        ]
    if containers:
        value["engines"] = [
            {
                "id": "docker",
                "status": "observed",
                "containers": [
                    {
                        "id": "docker-" + "a" * 12,
                        "instance": "a" * 12,
                        "engine": "docker",
                        "project": "project-" + "b" * 12,
                        "project_label": "fictional-app",
                        "service": "service-" + "c" * 12,
                        "service_label": "api",
                        "label": "fictional-app-api-1",
                        "status": "running",
                        "health": "not-configured",
                        "started_at": NOW - 1000,
                        "age_seconds": at - NOW + 1000,
                        "restarts": 0,
                        "limits": {key: None for key in probe.LIMITS},
                        "usage": {
                            "memory_bytes": 1000000,
                            "cpu_usage_ns": 2000000 + max(at - NOW, 0) * 10000000,
                            "cpu_pct": None,
                            "clock_ns": value["clock_ns"],
                            "source": "cgroup-v2",
                        },
                    }
                ],
            }
        ]
    return value


class ServerProfileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch("deploy.servers.time.time", return_value=NOW))
        self.stack.enter_context(
            patch("subprocess.Popen", side_effect=AssertionError("network or process forbidden"))
        )
        self.stack.enter_context(
            patch.object(probe, "collect", side_effect=AssertionError("unapproved discovery forbidden"))
        )

    def add(self, name="sample", **kwargs):
        return servers.add(self.root, name, "Sample node", kind=kwargs.pop("kind", "local"), **kwargs)

    def test_terminal_connection_saves_only_chosen_alias_and_observes_once(self):
        with (
            patch("builtins.input", side_effect=["sample-alias", "Example server", ""]),
            patch.object(servers, "_remote", return_value=discovery()) as observe,
            redirect_stdout(StringIO()),
        ):
            servers.connect(self.root)
        profile = servers.list_profiles(self.root)[0]
        observe.assert_called_once_with(profile)
        self.assertEqual(profile["target"], "sample-alias")
        self.assertFalse(profile["include_labels"])
        self.assertEqual(servers.snapshots(self.root)[0]["id"], "server-example-server")

    def test_terminal_connection_accepts_explicit_local_machine(self):
        with (
            patch("builtins.input", side_effect=[".", "Workstation", "yes"]),
            patch.object(probe, "collect", return_value=discovery(labels=True)) as observe,
            redirect_stdout(StringIO()),
        ):
            servers.connect(self.root)
        observe.assert_called_once_with(include_labels=True)
        self.assertEqual(servers.list_profiles(self.root)[0]["kind"], "local")

    def test_terminal_input_rejects_empty_or_option_before_registering(self):
        for value in ("", "-F config"):
            with (
                patch("builtins.input", return_value=value),
                redirect_stdout(StringIO()),
                self.assertRaises(servers.ProfileError),
            ):
                servers.connect(self.root)
        self.assertEqual(servers.list_profiles(self.root), [])

    def local(self, value=None, name="sample", at=NOW):
        value = discovery(at) if value is None else value
        with (
            patch.object(probe, "collect", return_value=value),
            patch("deploy.servers.time.time", return_value=at),
        ):
            return servers.refresh(self.root, name)

    def write_snapshot(self, value, name="offline.json"):
        path = self.root / name
        path.write_text(json.dumps(value))
        path.chmod(0o600)
        return path

    def test_clean_installation_has_no_profiles_receipts_connections_or_invented_servers(self):
        self.assertEqual([], servers.snapshots(self.root))
        self.assertEqual([], servers.list_profiles(self.root))
        self.assertEqual([], servers.refresh_all(self.root))
        self.assertFalse((self.root / ".local").exists())

    def test_add_list_and_remove_are_private_local_operations_and_generation_never_reuses_history(self):
        first = self.add()
        index = self.root / ".local/servers/profiles.json"
        self.assertEqual(0o600, index.stat().st_mode & 0o777)
        self.assertEqual(0o700, index.parent.stat().st_mode & 0o777)
        self.assertEqual([first], servers.list_profiles(self.root))
        self.assertEqual("unavailable", servers.snapshots(self.root)[0]["health"])
        self.local()
        self.assertTrue(servers.remove(self.root, "sample")["removed"])
        self.assertEqual([], servers.snapshots(self.root))
        second = self.add()
        self.assertNotEqual(first["generation"], second["generation"])
        self.assertEqual([], servers.snapshots(self.root)[0]["samples"])
        self.assertEqual(0, servers.snapshots(self.root)[0]["at"])

    def test_duplicate_profile_unsupported_settings_and_unsafe_ssh_inputs_are_rejected(self):
        self.add()
        with self.assertRaises(servers.ProfileError):
            self.add()
        for name in ("../escape", "ALL", "-oProxyCommand", "sample/place"):
            with self.subTest(name=name), self.assertRaises(servers.ProfileError):
                self.add(name)
        for target in (
            "-oProxyCommand=bad",
            "host; touch bad",
            "user@host$(id)",
            "u@h@other",
            "user@host\n",
            "192.168.1.0/24",
            "sample[1-9]",
            "999.999.999.999",
            "user@[fe80::1%$(touch-bad)]",
        ):
            with self.subTest(target=target), self.assertRaises(servers.ProfileError):
                servers.ssh_target(target)
        for target in ("sample-alias", "user@node.example", "deploy@192.0.2.15", "user@[2001:db8::1]"):
            self.assertEqual(target, servers.ssh_target(target))
        with self.assertRaises(servers.ProfileError):
            self.add("bad", kind="local", target="another-host")
        with self.assertRaises(servers.ProfileError):
            servers.refresh(self.root, "unconfigured")

    def test_world_readable_or_symlinked_profile_records_are_refused(self):
        self.add()
        index = self.root / ".local/servers/profiles.json"
        index.chmod(0o644)
        with self.assertRaises(servers.ProfileError):
            servers.list_profiles(self.root)
        index.chmod(0o600)
        original = index.read_bytes()
        index.unlink()
        target = self.write_snapshot(json.loads(original), "index-copy.json")
        index.symlink_to(target)
        with self.assertRaises((OSError, servers.ProfileError)):
            servers.list_profiles(self.root)

    def test_profile_index_cannot_inject_commands_or_unknown_connection_fields(self):
        self.add(kind="ssh", target="sample-alias")
        path = self.root / ".local/servers/profiles.json"
        value = json.loads(path.read_bytes())
        value["profiles"][0]["command"] = "arbitrary"
        path.write_text(json.dumps(value))
        with self.assertRaises(servers.ProfileError):
            servers.list_profiles(self.root)

    def test_local_refresh_uses_explicit_label_choice_and_exposes_only_real_services(self):
        self.add(include_labels=True)
        value = discovery(labels=True)
        with patch.object(probe, "collect", return_value=value) as collect:
            host = servers.refresh(self.root, "sample")
        collect.assert_called_once_with(include_labels=True)
        self.assertEqual("server-sample", host["id"])
        self.assertEqual("Sample node", host["hostname"])
        self.assertEqual("read-only", host["mode"])
        self.assertEqual("Linux", host["system"]["family"])
        self.assertEqual("ubuntu", host["system_name"])
        self.assertEqual("healthy", host["health"])
        self.assertEqual(1, len(host["fleet"]["containers"]))
        service = host["fleet"]["containers"][0]
        self.assertEqual("service", service["kind"])
        self.assertEqual("system", service["engine"])
        self.assertEqual("fictional-app.service", service["label"])
        self.assertEqual("unknown", service["health"])
        self.assertIsNone(service["usage"]["memory_bytes"])
        self.assertIsNone(service["restarts"])
        self.assertEqual(host["services"], host["fleet"]["containers"])
        self.assertFalse(any(row["id"].startswith("eden-") for row in host["fleet"]["containers"]))

    def test_no_engine_or_service_never_creates_a_coordinator_or_fake_metrics(self):
        self.add()
        value = discovery(services=False)
        value["memory"].update(total_bytes=None, available_bytes=None, source="unavailable")
        value["system"].update(cpu_count=None, load1=None)
        value["errors"] = ["memory-unavailable"]
        host = self.local(value)
        self.assertEqual([], host["fleet"]["containers"])
        self.assertEqual([], host["services"])
        self.assertIsNone(host["memory_total"])
        self.assertIsNone(host["samples"][0]["memory_bytes"])
        self.assertIsNone(host["samples"][0]["cpu_pct"])
        self.assertEqual("partial", host["health"])

    def test_labels_are_not_exposed_without_opt_in_even_from_imported_named_snapshot(self):
        self.add(kind="offline")
        path = self.write_snapshot(discovery(labels=True, containers=True))
        host = servers.refresh(self.root, "sample", snapshot_path=path)
        self.assertFalse(host["labels_included"])
        self.assertNotIn("fictional-app", json.dumps(host))

    def test_two_real_container_counter_samples_derive_cpu_but_first_sample_stays_unknown(self):
        self.add(include_labels=True)
        first = self.local(discovery(labels=True, containers=True))
        self.assertIsNone(first["fleet"]["containers"][0]["usage"]["cpu_pct"])
        second = self.local(discovery(NOW + 100, labels=True, containers=True), at=NOW + 100)
        container = second["fleet"]["containers"][0]
        self.assertEqual(1.0, container["usage"]["cpu_pct"])
        self.assertEqual("available", container["availability"]["cpu"])
        self.assertEqual("docker", container["engine"])
        self.assertEqual("container", container["kind"])
        self.assertIsNone(second["samples"][-1]["cpu_pct"])

    def test_replay_conflict_stale_and_future_observations_preserve_last_good_snapshot(self):
        profile = self.add()
        self.local()
        path = servers._records(servers._root(self.root), profile) / "snapshot.json"
        original = path.read_bytes()
        for value, at in ((discovery(NOW - 1), NOW), (discovery(NOW + 31), NOW), (discovery(), NOW + 901)):
            with (
                patch.object(probe, "collect", return_value=value),
                patch("deploy.servers.time.time", return_value=at),
                self.assertRaises(servers.ProfileError),
            ):
                servers.refresh(self.root, "sample")
            self.assertEqual(original, path.read_bytes())
        conflict = discovery()
        conflict["memory"]["available_bytes"] -= 1
        with patch.object(probe, "collect", return_value=conflict), self.assertRaises(servers.ProfileError):
            servers.refresh(self.root, "sample")
        self.assertEqual(original, path.read_bytes())
        self.assertEqual("unavailable", servers.snapshots(self.root)[0]["health"])

    def test_single_commit_crash_reader_and_retry(self):
        profile = self.add()
        first = self.local()
        root = servers._root(self.root)
        path = servers._records(root, profile)
        sample = probe.sanitize(discovery(NOW + 10))
        original = servers.os.replace
        views = []

        def observe(src, dest):
            views.append(servers.snapshots(self.root)[0])
            original(src, dest)
            views.append(servers.snapshots(self.root)[0])
            raise OSError("interrupted after replacement")

        with (
            patch.object(servers.os, "replace", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            servers._store_observation(root, profile, sample)
        self.assertEqual(servers.snapshots(self.root)[0]["at"], first["at"])
        with patch.object(servers.os, "replace", side_effect=observe), self.assertRaises(OSError):
            servers._store_observation(root, profile, sample)
        self.assertEqual([item["at"] for item in views], [NOW, NOW + 10])
        self.assertTrue(all(item["samples"][-1]["at"] == item["at"] for item in views))
        servers._store_observation(root, profile, sample)
        record = servers._read(path / "snapshot.json")
        self.assertEqual(len(record["history"]), 2)
        self.assertEqual(record["previous"]["at"], NOW)
        for edited in (
            dict(record, generation="e" * 32),
            dict(record, history=record["history"][:-1]),
            dict(record, history=[dict(record["history"][-1], mem_available=42)]),
        ):
            servers._write(path / "snapshot.json", edited)
            self.assertEqual(servers.snapshots(self.root)[0]["health"], "unavailable")

    def test_legacy_record_transition_and_attempt_order(self):
        profile = self.add()
        root = servers._root(self.root)
        path = servers._records(root, profile)
        old = probe.sanitize(discovery(NOW))
        servers._write(path / "snapshot.json", old)
        self.assertEqual(servers.snapshots(self.root)[0]["health"], "unavailable")
        servers._write(path / "history.json", [servers._point(old)])
        self.assertEqual(servers.snapshots(self.root)[0]["at"], NOW)
        current = probe.sanitize(discovery(NOW + 1))
        servers._store_observation(root, profile, current, attempt_ns=12)
        servers._failure(path, "failed", 11)
        self.assertFalse(servers.snapshots(self.root)[0]["refresh_failed"])
        servers._failure(path, "failed", 15)
        self.assertTrue(servers.snapshots(self.root)[0]["refresh_failed"])
        servers._store_observation(root, profile, current, attempt_ns=16)
        host = servers.snapshots(self.root)[0]
        self.assertFalse(host["refresh_failed"])
        self.assertEqual(len(host["samples"]), 2)

    def test_equal_observation_deduplicates_and_history_is_bounded(self):
        self.add()
        self.local()
        self.local()
        self.assertEqual(1, len(servers.snapshots(self.root)[0]["samples"]))
        with patch.object(servers, "MAX_HISTORY", 3):
            for index in range(1, 5):
                self.local(discovery(NOW + index), at=NOW + index)
            history = servers.snapshots(self.root)[0]["samples"]
        self.assertEqual([NOW + 2, NOW + 3, NOW + 4], [point["at"] for point in history])

    def test_offline_import_requires_explicit_private_validated_file_and_remains_stale_when_old(self):
        self.add(kind="offline")
        old = discovery(NOW - 2000)
        old["clock_ns"] = 1000000000
        path = self.write_snapshot(old)
        host = servers.refresh(self.root, "sample", snapshot_path=path)
        self.assertEqual("stale", host["health"])
        with self.assertRaises(servers.ProfileError):
            servers.refresh(self.root, "sample")
        with patch.object(servers, "_remote") as remote:
            self.assertEqual(1, len(servers.refresh_all(self.root)))
        remote.assert_not_called()
        path.chmod(0o644)
        with self.assertRaises(servers.ProfileError):
            servers.refresh(self.root, "sample", snapshot_path=path)

    def test_snapshots_never_connect_and_refresh_all_polls_only_configured_online_hosts(self):
        self.add("local")
        self.add("remote", kind="ssh", target="user@sample-alias")
        self.add("archive", kind="offline")
        with patch.object(
            servers, "_remote", side_effect=AssertionError("read-only console cannot connect")
        ):
            self.assertEqual(3, len(servers.snapshots(self.root)))
        with (
            patch.object(probe, "collect", return_value=discovery()),
            patch.object(servers, "_remote", return_value=discovery()) as remote,
        ):
            hosts = servers.refresh_all(self.root)
        self.assertEqual(1, remote.call_count)
        self.assertEqual(3, len(hosts))
        self.assertEqual("user@sample-alias", remote.call_args.args[0]["target"])

    def test_failed_ssh_refresh_has_no_fabricated_measurement_and_keeps_other_profiles_usable(self):
        self.add("local")
        self.add("remote", kind="ssh", target="sample-alias")
        with (
            patch.object(probe, "collect", return_value=discovery()),
            patch.object(servers, "_remote", side_effect=servers.ProfileError("ssh-timeout")),
        ):
            hosts = servers.refresh_all(self.root)
        self.assertEqual("healthy", next(host for host in hosts if host["id"] == "server-local")["health"])
        remote = next(host for host in hosts if host["id"] == "server-remote")
        self.assertEqual("unavailable", remote["health"])
        self.assertEqual([], remote["samples"])
        self.assertEqual([], remote["fleet"]["containers"])


class CLIProfileTests(unittest.TestCase):
    setUp = ServerProfileTests.setUp

    def test_owner_cli_add_list_refresh_and_remove_use_only_explicit_local_profile(self):
        output = StringIO()
        with (
            patch.object(servers, "__file__", str(self.root / "deploy/servers.py")),
            redirect_stdout(output),
        ):
            self.assertEqual(0, servers.main(["add", "desktop", "--label", "Desktop", "--local"]))
            self.assertEqual(0, servers.main(["list"]))
            with patch.object(probe, "collect", return_value=discovery()):
                self.assertEqual(0, servers.main(["refresh", "desktop"]))
            self.assertEqual(0, servers.main(["remove", "desktop"]))
        self.assertIn("Read-only local profile", output.getvalue())
        self.assertIn("Desktop is healthy", output.getvalue())
        self.assertEqual([], servers.snapshots(self.root))


class SSHTransportTests(unittest.TestCase):
    def test_repeated_connection_timeouts_reap_children_and_release_pipes(self):
        native = subprocess.Popen
        children = []

        def delayed_probe(argv, **kwargs):
            child = native([sys.executable, "-c", "import time; time.sleep(5)"], **kwargs)
            children.append(child)
            return child

        profile = {"target": "sample-alias", "include_labels": False}
        with patch("deploy.servers.subprocess.Popen", side_effect=delayed_probe):
            for _ in range(6):
                with self.assertRaisesRegex(servers.ProfileError, "ssh-timeout"):
                    servers._remote(profile, connection_sample=("a" * 64, {}), timeout=0.04)
                child = children[-1]
                self.assertIsNotNone(child.returncode)
                self.assertTrue(all(pipe.closed for pipe in (child.stdin, child.stdout, child.stderr)))
        self.assertEqual(len(children), 6)

    def process(self, script):
        native = subprocess.Popen
        calls = []

        def substitute(argv, **kwargs):
            calls.append(argv)
            return native([sys.executable, "-c", script], **kwargs)

        return calls, substitute

    def test_fixed_reviewed_stdin_script_and_trusted_host_options_are_used(self):
        script = "import sys,json; source=sys.stdin.read(); print(json.dumps({'input_bytes':len(source),'fixed':source.startswith(chr(34)*3)}))"
        calls, substitute = self.process(script)
        profile = {"target": "operator@sample-alias", "include_labels": True}
        with patch("deploy.servers.subprocess.Popen", side_effect=substitute):
            result = servers._remote(profile)
        self.assertGreater(result["input_bytes"], 1000)
        self.assertTrue(result["fixed"])
        self.assertEqual("operator@sample-alias", calls[0][-2])
        self.assertEqual("python3 - --labels", calls[0][-1])
        for flag in (
            "StrictHostKeyChecking=yes",
            "BatchMode=yes",
            "ForwardAgent=no",
            "ClearAllForwardings=yes",
            "PermitLocalCommand=no",
            "ConnectTimeout=8",
        ):
            self.assertIn(flag, calls[0])

    def test_oversize_timeout_and_failed_remote_do_not_contact_network(self):
        for script, changes in (
            ("import sys; sys.stdin.read(); print('x'*200)", {"MAX_BYTES": 32}),
            ("import time; time.sleep(2)", {"TIMEOUT": 0.05}),
            ("import sys; sys.stdin.read(); raise SystemExit(4)", {"TIMEOUT": 3}),
        ):
            _, substitute = self.process(script)
            with (
                self.subTest(script=script),
                patch("deploy.servers.subprocess.Popen", side_effect=substitute),
                patch.multiple("deploy.servers", **changes),
                self.assertRaises(servers.ProfileError),
            ):
                servers._remote({"target": "sample-alias", "include_labels": False})


class ParallelRefreshTests(unittest.TestCase):
    setUp = ServerProfileTests.setUp
    add = ServerProfileTests.add

    def test_slow_or_failed_machine_does_not_prevent_other_profiles_refreshing_and_order_is_stable(self):
        import threading

        for name in ("slow", "fast", "broken", "later"):
            self.add(name)
        self.add("archive", kind="offline")
        fast_done = threading.Event()
        slow_observed_fast = []
        visited = []
        guard = threading.Lock()

        def refresh(project, name):
            with guard:
                visited.append(name)
            if name == "slow":
                succeeded = fast_done.wait(2)
                slow_observed_fast.append(succeeded)
                if not succeeded:
                    raise RuntimeError("fast observation was blocked by the slow machine")
            elif name == "fast":
                fast_done.set()
            elif name == "broken":
                raise RuntimeError("one optional observation failed")
            return {"id": "server-" + name}

        with patch.object(servers, "refresh", side_effect=refresh):
            result = servers.refresh_all(self.root)
        self.assertTrue(fast_done.is_set())
        self.assertEqual([True], slow_observed_fast)
        self.assertEqual({"slow", "fast", "broken", "later"}, set(visited))
        self.assertEqual(
            ["server-slow", "server-fast", "server-broken", "server-later", "server-archive"],
            [host["id"] for host in result],
        )
        broken = next(host for host in result if host["id"] == "server-broken")
        self.assertEqual("unavailable", broken["health"])
        self.assertIn("observation-unavailable", broken["incidents"][0]["detail"])

    def test_worker_count_is_bounded_at_four(self):
        import threading

        for index in range(8):
            self.add("host-" + str(index))
        entered, release = threading.Event(), threading.Event()
        lock = threading.Lock()
        active, peak, visits = 0, 0, 0
        results = []

        def refresh(project, name):
            nonlocal active, peak, visits
            with lock:
                active += 1
                visits += 1
                peak = max(peak, active)
                if active == 4:
                    entered.set()
            release.wait(2)
            with lock:
                active -= 1

        with patch.object(servers, "refresh", side_effect=refresh):
            runner = threading.Thread(target=lambda: results.extend(servers.refresh_all(self.root)))
            runner.start()
            self.assertTrue(entered.wait(2), "Four independent observations should run concurrently")
            with lock:
                self.assertEqual(4, active)
            release.set()
            runner.join(3)
        self.assertFalse(runner.is_alive())
        self.assertEqual(4, peak)
        self.assertEqual(8, visits)
        self.assertEqual(8, len(results))


class HostCpuHistoryTests(unittest.TestCase):
    setUp = ServerProfileTests.setUp
    add = ServerProfileTests.add
    local = ServerProfileTests.local

    def test_sanitized_real_cpu_counter_delta_is_retained_in_history(self):
        self.add()
        previous, current = HostCpuDeltaTests().pair()
        first = self.local(previous)
        self.assertIsNone(first["samples"][-1]["cpu_pct"])
        second = self.local(current, at=current["at"])
        self.assertEqual(25.0, second["samples"][-1]["cpu_pct"])
        self.assertEqual(25.0, servers.snapshots(self.root)[0]["samples"][-1]["cpu_pct"])


class HostCpuDeltaTests(unittest.TestCase):
    def pair(self):
        previous, current = discovery(), discovery(NOW + 100)
        previous["system"].update(uptime_seconds=1000, cpu_ticks_total=10000, cpu_ticks_idle=7000)
        current["system"].update(uptime_seconds=1100, cpu_ticks_total=12000, cpu_ticks_idle=8500)
        return previous, current

    def test_only_real_same_boot_aggregate_tick_deltas_establish_host_cpu_percentage(self):
        previous, current = self.pair()
        self.assertEqual(25.0, servers._point(current, previous)["cpu_pct"])
        self.assertIsNone(servers._point(current)["cpu_pct"])
        current["system"]["cpu_ticks_idle"] = 9000
        self.assertEqual(0.0, servers._point(current, previous)["cpu_pct"])
        current["system"]["cpu_ticks_idle"] = 7000
        self.assertEqual(100.0, servers._point(current, previous)["cpu_pct"])

    def test_absent_invalid_reset_or_different_host_counters_stay_unknown(self):
        for change in (
            lambda value: value["system"].pop("cpu_ticks_total"),
            lambda value: value["system"].update(cpu_ticks_idle=None),
            lambda value: value["system"].update(cpu_ticks_total=9999),
            lambda value: value["system"].update(cpu_ticks_total=10000),
            lambda value: value["system"].update(cpu_ticks_idle=6999),
            lambda value: value["system"].update(cpu_ticks_idle=10000),
            lambda value: value["system"].update(cpu_ticks_total=True),
            lambda value: value["system"].update(cpu_ticks_idle=13000),
            lambda value: value["system"].update(family="Darwin"),
            lambda value: value["system"].update(cpu_count=8),
            lambda value: value["system"].update(cpu_count=None),
            lambda value: value["system"].update(uptime_seconds=5),
            lambda value: value["system"].update(uptime_seconds=None),
            lambda value: value.update(clock_ns=1),
            lambda value: value.update(at=NOW),
        ):
            previous, current = self.pair()
            change(current)
            with self.subTest(current=current):
                self.assertIsNone(servers._point(current, previous)["cpu_pct"])

    def test_reboot_sleep_or_wall_clock_jump_cannot_join_unrelated_cpu_counters(self):
        previous, current = self.pair()
        # A reboot can produce greater counters and uptime than a very young
        # previous boot. Wall/monotonic consistency still rejects this pairing.
        previous["system"]["uptime_seconds"] = 10
        current["system"]["uptime_seconds"] = 20
        current["clock_ns"] = previous["clock_ns"] + 10000000000
        self.assertIsNone(servers._point(current, previous)["cpu_pct"])
        previous, current = self.pair()
        current["clock_ns"] = previous["clock_ns"] + 5000000000
        self.assertIsNone(servers._point(current, previous)["cpu_pct"])
