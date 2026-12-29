"""Fictional monitor frames, temporary setup state and simulated server commands."""

import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from console.response import Response
from console.setup import Setup, SetupError
from deploy import threats, ssh_cooldown as cooldown


class ResponseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.now = 1800000000
        self.ticks = 100
        for mock in (
            patch.dict(os.environ, EDEN_SYNC_ENABLED="1", EDEN_THREATS_ENABLED="1"),
            patch("time.time", side_effect=lambda: self.now),
            patch("time.monotonic", side_effect=lambda: self.ticks),
            patch("subprocess.Popen", side_effect=AssertionError("transport")),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.setup = Setup(root)
        self.monitor = threats.Monitor(root, self.setup.channel)
        self.active = {"server-a": ("a", "sample.invalid"), "server-b": ("b", "two.invalid")}
        self.monitor.candidates = lambda: self.active
        self.monitor.choices = {k: v[0] for k, v in self.active.items()}
        self.controller = Response(self.monitor, self.setup)
        self.session = {}
        self.controller.snapshot()
        self.sample()

    def sample(self, key="server-a", counts=(18, 0, 0, 0, 0, 0, 0), limited=False):
        series = self.monitor.histories[key, self.active[key]]
        series.accept(
            {
                "at": self.now,
                "coverage": [2, 2, 2, 2],
                "limited": limited,
                "buckets": [[self.now - 5, *counts]],
            },
            self.now,
        )
        return series

    def review(self, change, key="server-a"):
        return self.controller.request(self.session, {"action": "review", "change": change, "host": key})

    def confirm(self, review):
        return self.controller.request(self.session, {"action": "confirm", "ticket": review["ticket"]})

    def test_scoped_sensitivity_restoration_and_expiry(self):
        self.sample("server-b", (3, 0, 0, 0, 0, 0, 0))
        review = self.review("early", "server-b")
        self.assertEqual(self.controller.snapshot()["hosts"]["server-b"]["level"], "quiet")
        self.assertEqual(self.confirm(review)["until"], self.now + 900)
        hosts = self.controller.snapshot()["hosts"]
        self.assertEqual(hosts["server-b"]["level"], "watch")
        self.assertEqual(hosts["server-b"]["watch"], threats.EARLY)
        self.assertNotIn("watch", hosts["server-a"])
        self.assertEqual(hosts["server-a"]["level"], "high")
        self.assertFalse(self.monitor.path.exists())
        with self.assertRaises(ValueError):
            self.confirm(review)
        self.confirm(self.review("normal", "server-b"))
        self.assertEqual(self.controller.snapshot()["hosts"]["server-b"]["level"], "quiet")
        self.confirm(self.review("early", "server-b"))
        self.monitor.change({"host": "server-b", "action": "clear"})
        self.assertEqual(self.controller.snapshot()["hosts"]["server-b"]["watch"], threats.EARLY)
        self.ticks += 901
        self.assertNotIn("watch", self.controller.snapshot()["hosts"]["server-b"])

    def test_review_bound_to_registration_live_evidence_and_session(self):
        review = self.review("hold")
        with self.assertRaises(ValueError):
            self.controller.request({}, {"action": "confirm", "ticket": review["ticket"]})
        self.ticks += 60
        with self.assertRaises(ValueError):
            self.confirm(review)
        review = self.review("hold")
        self.now += 30
        with self.assertRaises(ValueError):
            self.confirm(review)
        self.sample()
        review = self.review("hold")
        self.active["server-a"] = ("new", "elsewhere.invalid")
        with self.assertRaises(ValueError):
            self.confirm(review)
        self.assertFalse(self.controller.snapshot()["setup_hold"])

    def test_clear_and_disable_invalidate_review(self):
        for action in ("clear", "disable"):
            review = self.review("early")
            self.monitor.change({"host": "server-a", "action": action})
            if action == "disable":
                self.monitor.change({"host": "server-a", "action": "enable"})
            self.now += 10
            self.sample()
            with self.assertRaises(ValueError):
                self.confirm(review)

    def test_unsupported_changes_and_uncertain_data(self):
        self.sample("server-b", (0, 200, 0, 0, 0, 55, 0))
        for change in ("hold", "block", "shell", "release", "normal"):
            with self.assertRaises(ValueError):
                self.review(change, "server-b")
        self.now += 5
        self.sample(limited=True)
        for action in ("hold", "early"):
            with self.assertRaises(ValueError):
                self.review(action)
        with self.assertRaises(ValueError):
            self.controller.request(
                self.session, {"action": "review", "host": "server-a", "change": "early", "value": 1}
            )

    def test_hold_applies_to_other_sessions_and_invalidates_old_setup(self):
        other = {}
        signup = {
            "action": "review",
            "values": {"kind": "ssh", "label": "Test", "target": "sample-vps", "labels": False},
        }
        original = self.setup.request(other, signup)
        self.confirm(self.review("hold"))
        self.assertEqual(self.controller.snapshot()["setup_hold"], self.now + 900)
        with self.assertRaises(SetupError):
            self.setup.request(other, signup)
        with self.assertRaises(SetupError):
            self.setup.request(
                other,
                {"action": "invite", "vendor": "other", "labels": False, "label": "X", "mode": "install"},
            )
        with patch.object(self.setup.channel, "hosts", return_value=[{"id": "server-a", "hostname": "A"}]):
            revoke = self.setup.request(
                {}, {"action": "review", "values": {"kind": "revoke", "host": "server-a"}}
            )
            self.assertEqual(revoke["state"], "review")
        self.assertEqual(self.setup.request({}, {"action": "status"})["state"], "idle")
        self.assertIsNone(self.setup.request({}, {"action": "disconnect"})["vendor"])
        self.monitor.choices.clear()
        self.confirm(self.review("release", ""))
        with self.assertRaises(SetupError):
            self.setup.request(other, {"action": "confirm", "ticket": original["ticket"]})
        self.assertEqual(self.setup.request(other, signup)["state"], "review")

    def test_hold_expiry_and_concurrent_release(self):
        self.confirm(self.review("hold"))
        review = self.review("release", "")
        self.now += 900
        self.assertEqual(self.controller.snapshot()["setup_hold"], 0)
        with self.assertRaises(ValueError):
            self.confirm(review)


class CooldownTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.value = 600
        self.calls = []
        for mock in (
            patch.object(cooldown, "LEASE", Path(tmp.name) / "active.json"),
            patch.object(cooldown, "run", side_effect=self.invoke),
            patch("subprocess.Popen", side_effect=AssertionError("real command")),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def invoke(self, *args):
        self.calls.append(args)
        if args[0] == cooldown.CLIENT:
            self.assertEqual(args[2:4], ("sshd", "bantime"))
            if args[1] == "set":
                self.value = int(args[4])
            return str(self.value).encode()
        self.assertIn(args[0], ["/usr/bin/systemd-run", "/usr/bin/systemctl"])
        return b""

    def activate(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cooldown.activate(600)

    def test_timer_first_and_no_overlapping_actions(self):
        self.activate()
        self.assertEqual(self.value, 900)
        self.assertIn("--on-active=15min", self.calls[1])
        self.assertEqual(self.calls[2][1], "is-active")
        self.assertEqual(self.calls[4], (cooldown.CLIENT, "set", "sshd", "bantime", "900"))
        with self.assertRaises(ValueError):
            self.activate()
        cooldown.restore("wrong")
        self.assertEqual(self.value, 900)
        cooldown.restore(self.calls[1][-1])
        self.assertEqual(self.value, 600)
        self.assertFalse(cooldown.LEASE.exists())
        self.assertEqual(cooldown.restore(), "No pending change.")

    def test_administrator_changes_win(self):
        self.activate()
        self.value = 7200
        cooldown.restore()
        self.assertEqual(self.value, 7200)

    def test_refuse_unverified_timer_and_existing_stronger_policy(self):
        for seconds in (-1, 0, 900, 3600):
            with self.assertRaises(ValueError):
                cooldown.proposed(seconds)
        self.assertEqual(cooldown.proposed(120), 240)
        self.value = 1800
        with self.assertRaises(ValueError):
            self.activate()
        with patch.object(
            cooldown, "run", side_effect=[b"600", b"", subprocess.CalledProcessError(1, "timer")]
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                self.activate()
        self.assertFalse(cooldown.LEASE.exists())

    def test_server_confirmation_and_protected_copy_are_required(self):
        with self.assertRaises(ValueError):
            cooldown.main(["apply"])
        with patch.object(cooldown, "trusted_program"), patch("sys.stdin.isatty", return_value=False):
            with self.assertRaises(ValueError):
                self.activate_from_pipe()
        self.assertFalse(cooldown.LEASE.exists())

    def activate_from_pipe(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cooldown.main(["apply"])

    def test_immediate_rollback_on_failed_verification(self):
        original = cooldown.current
        # The write lands but the first readback fails.
        with patch.object(cooldown, "current", side_effect=[600, 600, OSError(), 900, 600]):
            with self.assertRaises(OSError):
                self.activate()
        self.assertEqual(original(), 600)
        self.assertFalse(cooldown.LEASE.exists())
