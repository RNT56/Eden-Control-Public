"""Exercise launch, installation and cleanup in disposable directories only."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, call

from deploy import probe, receiver as rx, receiver_install as installer

with patch.dict(sys.modules, probe=probe):
    from receiver import observer


class TemporaryInstallation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.guard(redirect_stdout(io.StringIO()))
        self.guard(patch.dict(os.environ, EDEN_SYNC_ENABLED="1"))
        self.guard(patch.object(rx, "PROJECT", self.root))
        self.guard(patch.object(installer, "BASE", self.root / ".local/receiver"))
        self.guard(patch.object(installer, "HOST", "192.0.2.1"))
        self.guard(patch.object(rx.sync, "target", return_value="operator@192.0.2.1"))
        self.ssh = self.guard(patch.object(installer, "ssh"))
        self.remote = self.guard(patch.object(rx, "remote"))
        self.exec = self.guard(
            patch.object(subprocess, "run", side_effect=AssertionError("unexpected execution"))
        )

    def guard(self, context):
        item = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return item


class LauncherTests(TemporaryInstallation):
    def setUp(self):
        super().setUp()
        self.guard(patch.object(rx, "bundle", return_value=b"device-code"))
        (self.root / ".local").mkdir(mode=0o700)
        rx.servers._write(self.root / ".local/coordinator/installed/release.json", {"test": True})
        self.identity = "a" * 64
        self.certificate = "c" * 64
        self.remote.return_value = {
            "ok": True,
            "certificate": self.certificate,
            "bundle": rx.fingerprint(rx.bundle()),
        }
        self.create = self.guard(patch.object(installer, "create", return_value=self.identity))
        self.installed = self.guard(patch.object(installer, "installed", return_value=None))

    def test_return_never_connects(self):
        with (
            patch.object(sys, "argv", ["receiver"]),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch("builtins.input", return_value=""),
        ):
            installer.main()
        self.installed.assert_not_called()
        self.create.assert_not_called()
        self.remote.assert_not_called()
        self.ssh.assert_not_called()
        self.assertFalse(installer.BASE.exists())

    def test_private_receipt_stop_ownership_and_resume(self):
        installer.change(True)
        self.assertTrue(rx.Channel(self.root).enabled())
        self.installed.return_value = ("d" * 64, "running")
        with self.assertRaisesRegex(ValueError, "ownership"):
            installer.change(False)
        self.assertTrue(rx.read_config(self.root))
        self.installed.side_effect = [(self.identity, "running"), (self.identity, "exited")]
        installer.change(False)
        self.assertFalse(rx.Channel(self.root).enabled())
        self.ssh.assert_has_calls(
            [
                call("docker update --restart=no " + self.identity),
                call("docker stop --time 10 " + self.identity),
            ]
        )
        self.installed.side_effect = None
        self.installed.return_value = (self.identity, "exited")
        installer.change(True)
        self.assertTrue(rx.Channel(self.root).enabled())
        self.create.assert_called_once()

    def test_failed_identity_verification_stops_only_new_receiver(self):
        self.remote.return_value["bundle"] = "0" * 64
        self.installed.side_effect = [None, (self.identity, "exited")]
        with self.assertRaisesRegex(ValueError, "identity"):
            installer.change(True)
        self.ssh.assert_called_with("docker stop --time 10 " + self.identity)
        self.assertFalse(rx.Channel(self.root).enabled())


class ObserverTests(TemporaryInstallation):
    def setUp(self):
        super().setUp()
        self.base = self.root / "data"
        self.unit = self.root / "units" / observer.UNIT
        self.file = self.root / "download.pyz"
        self.file.write_bytes(b"fixture")
        self.addCleanup(os.umask, os.umask(0o077))
        self.guard(patch.object(sys, "platform", "linux"))
        self.guard(patch.object(sys, "argv", [str(self.file)]))
        self.guard(
            patch.object(observer, "layout", return_value=(self.base, self.unit, ["systemctl", "--user"]))
        )
        self.guard(patch.object(observer, "service_available", return_value=True))
        self.guard(patch.object(observer.os, "geteuid", return_value=501))
        self.guard(patch.object(observer.probe, "collect", return_value={"fictional": True}))
        self.join = self.guard(patch.object(observer, "post", return_value={"ok": True}))
        self.exec.side_effect = None

    def test_service_files_are_private_removable_and_not_overwritten(self):
        observer.install({"key": "single-use", "labels": False}, False)
        self.assertIn("NoNewPrivileges=yes", self.unit.read_text())
        config = self.base / "config.json"
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("single-use", config.read_text())
        self.assertEqual(len(json.loads(config.read_text())["key"]), 64)
        self.assertEqual((self.base / "observer.pyz").read_bytes(), b"fixture")
        with self.assertRaisesRegex(ValueError, "already installed"):
            observer.install({"key": "other"}, False)
        self.join.assert_called_once()
        observer.remove()
        self.assertFalse(self.base.exists())
        self.assertFalse(self.unit.exists())

    def test_registration_failure_rolls_back_installation(self):
        self.join.side_effect = observer.Refused("expired")
        with self.assertRaises(observer.Refused):
            observer.install({"labels": False}, False)
        self.assertFalse(self.base.exists())
        self.assertFalse(self.unit.exists())

    def test_no_service_manager_leaves_invitation_unspent(self):
        with (
            patch.object(observer, "service_available", return_value=False),
            self.assertRaisesRegex(ValueError, "foreground"),
        ):
            observer.install({}, False)
        self.join.assert_not_called()
        self.exec.assert_not_called()
        self.assertFalse(self.base.exists())
