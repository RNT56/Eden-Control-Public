"""Check the passive heartbeat in a separate process, including stopped collectors."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from console import diagnostics
from deploy import servers, threats


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.now = int(time.time())
        self.monitor = threats.Monitor(self.root, None)
        self.server = SimpleNamespace(
            loop_at=self.now,
            started_at=self.now,
            read_ms=3,
            read_failures=0,
            threats=self.monitor,
            sync_status=dict(
                state="current",
                duration=0.35,
                last_success=self.now,
                oldest_sample=self.now - 300,
                failures=1,
            ),
        )

    def test_collectors_report_failed_loop_and_join_cooperative_readers(self):
        from console.server import Collectors

        service = Collectors(self.server)

        def failure(stop):
            raise OSError("private")

        service.start("links", failure)
        service.start("test", lambda stop: stop.wait(2))
        self.assertEqual(service.close(), [])
        report = diagnostics.snapshot(self.server)
        self.assertIn("links", report["alerts"])
        self.assertNotIn("private", json.dumps(report))

    def test_collector_deadlines_report_stalls_and_recovery_with_bounded_shutdown(self):
        from console.server import Collectors

        clock = [0]
        service = Collectors(self.server, clock=lambda: clock[0])
        held, release, completed = threading.Event(), threading.Event(), threading.Event()

        def reader(stop):
            held.set()
            release.wait(5)
            stop.wait(0)
            completed.set()
            stop.wait(60)

        service.start("links", reader, deadline=2)
        self.addCleanup(service.close)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(2))
        with self.assertRaises(ValueError):
            service.start("links", reader)
        clock[0] = 3
        self.assertIn("links", diagnostics.snapshot(self.server)["alerts"])
        release.set()
        self.assertTrue(completed.wait(2))
        health = diagnostics.snapshot(self.server)
        self.assertNotIn("links", health["alerts"])
        self.assertEqual(health["collectors"]["links"]["missed"], 1)
        self.assertEqual(service.close(), [])

    def test_child_activity_cannot_hide_a_stalled_owner(self):
        from console.collectors import Cancellation

        checkpoints = []
        stop = Cancellation(threading.Event(), checkpoints.append)
        child = threading.Thread(target=stop.wait, args=(0,))
        child.start()
        child.join(1)
        self.assertFalse(stop.is_set())
        self.assertFalse(child.is_alive())
        self.assertEqual(checkpoints, [])
        stop.wait(0)
        self.assertEqual(checkpoints, [0])

    def test_collector_join_timeout_and_unexpected_return(self):
        from console.server import Collectors

        service = Collectors(self.server)
        release = threading.Event()
        service.start("early", lambda stop: None)
        service.start("busy", lambda stop: release.wait(5))
        for _ in range(200):
            if service.health()["early"]["failure"]:
                break
            time.sleep(0.005)
        self.addCleanup(service.close)
        self.addCleanup(release.set)
        self.assertEqual(service.close(0.1), ["eden-busy"])
        self.assertEqual(service.health()["early"]["failure"], "stopped")
        release.set()
        self.assertEqual(service.close(), [])

    def test_paired_freshness_is_independent_of_poll_and_profile(self):
        from console.server import sync_loop
        from deploy.receiver import Channel

        channel = Channel(self.root)
        self.server.setup = SimpleNamespace(channel=channel)
        self.server.project = self.root
        for age, expected in [(1800, True), (-400, True), (30, False)]:
            channel.devices = {
                "a" * 32: dict(
                    at=self.now - age,
                    health="healthy",
                    id="server-node-" + "a" * 32,
                    hostname="fixture",
                    checks={"observation": {}},
                )
            }
            stop = threading.Event()

            def refresh(root):
                stop.set()
                return [dict(health="healthy", source="ssh", at=self.now)]

            with (
                patch.dict("os.environ", EDEN_SYNC_ENABLED="1"),
                patch.object(channel, "enabled", return_value=True),
                patch.object(channel, "transport_status", return_value="current"),
                patch.object(channel, "sync", return_value={}),
                patch("deploy.servers.refresh_all", side_effect=refresh),
            ):
                sync_loop(self.server, stop)
                result = diagnostics.snapshot(self.server)
            self.assertEqual("sampler" in result["alerts"], expected)
            self.assertEqual("paired" in result["sampler"]["overdue"], expected)
            self.assertNotIn("fixture", json.dumps(result))
        self.assertIn("sampler", diagnostics.evaluate(result, self.now + 901)["alerts"])

    def test_receiver_disabled_empty_and_failed_transport_are_distinct(self):
        from console.server import sync_loop
        from deploy.receiver import Channel

        channel = Channel(self.root)
        self.server.setup = SimpleNamespace(channel=channel)
        self.server.project = self.root
        for config, transport, state in [
            (None, "disabled", "empty"),
            ({"enabled": True}, "current", "empty"),
            (ValueError("broken marker"), "unavailable", "unavailable"),
        ]:
            stop = threading.Event()

            def refresh(root):
                stop.set()
                return []

            with (
                patch.dict("os.environ", EDEN_SYNC_ENABLED="1"),
                patch(
                    "deploy.receiver.read_config",
                    side_effect=config if isinstance(config, Exception) else None,
                    return_value=config,
                ),
                patch.object(channel, "sync", return_value={}),
                patch("deploy.servers.refresh_all", side_effect=refresh),
            ):
                sync_loop(self.server, stop)
                result = diagnostics.snapshot(self.server)
            self.assertEqual(result["sampler"]["transport"], transport)
            self.assertEqual(result["sampler"]["state"], state)
            self.assertEqual("sampler" in result["alerts"], state == "unavailable")

    def test_external_check_detects_stopped_console_and_stale_sampler(self):
        command = [sys.executable, "-m", "console.diagnostics", "--project", str(self.root)]

        def run(code):
            result = subprocess.run(command, capture_output=True, check=False, timeout=5)
            self.assertEqual(result.returncode, code)
            return json.loads(result.stdout)["alerts"]

        self.assertEqual(run(1), ["heartbeat"])
        path = self.root / ".local/console/heartbeat.json"
        with patch.dict("os.environ", EDEN_SYNC_ENABLED="1"):
            report = diagnostics.snapshot(self.server)
        self.assertEqual(report["sampler"]["duration_ms"], 350)
        self.assertEqual(report["observer"]["state"], "disabled")
        servers._write(path, report)
        self.assertEqual(run(0), [])
        report["sampler"]["sample_at"] -= 700
        servers._write(path, report)
        self.assertEqual(run(1), ["sampler"])
        report["at"] -= 60
        servers._write(path, report)
        self.assertIn("heartbeat", run(1))
        report["at"] += 120
        servers._write(path, report)
        self.assertIn("heartbeat", run(1))
        path.chmod(0o644)
        self.assertEqual(run(1), ["heartbeat"])

    def test_lost_signal_age_disabled_state_and_no_identifiers(self):
        history = threats.History()
        pair = ("private-device", ("test", "secret-host"))
        self.monitor.choices[pair[0]] = "test"
        self.monitor.histories[pair] = history
        history.received = history.at = self.now - 30
        report = diagnostics.snapshot(self.server)
        self.assertIn("observer", report["alerts"])
        self.assertNotIn("secret-host", json.dumps(report))
        self.assertNotIn("private-device", json.dumps(report))
        history.received = history.at = self.now
        self.assertNotIn("observer", diagnostics.snapshot(self.server)["alerts"])
        self.monitor._receive(*pair, None, threading.Event())
        report = diagnostics.snapshot(self.server)
        self.assertIn("observer", report["alerts"])
        self.assertEqual(report["observer"]["failures"], 1)
        self.monitor.histories.clear()
        self.server.loop_at -= 30
        self.assertEqual(diagnostics.snapshot(self.server)["alerts"], ["console"])
