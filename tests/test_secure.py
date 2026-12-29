"""Isolated checks. No real enrollment, SSH, sudo, credentials or application changes."""

from collections import deque
import base64
import hashlib
import io
import json
from pathlib import Path
import secrets
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from console import touch
from deploy import attestation as proof, secure, servers, threats, watch, watch_install


class Fixtures(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        self.root = secure.directory(self.project)
        secure.private(self.root)
        (self.root / "devices").mkdir(mode=0o700)
        self.realm = secrets.token_hex(32)
        (self.root / "realm").write_text(self.realm)
        servers._write(self.root / "observer.json", dict(realm=self.realm, restricted=True))
        self.now = int(time.time()) // 5 * 5


class InstallerTests(Fixtures):
    def test_installer_approval_uses_exact_scope_and_propagates_refusal(self):
        from deploy.approval import approve_install

        args = (self.project, "servers", {"port": 9443}, "install")
        with patch("console.touch.authorize", side_effect=touch.Refused("cancelled")) as native:
            with patch("deploy.secure.configured", return_value=False):
                approve_install(*args)
                native.assert_not_called()
            with patch("deploy.secure.configured", return_value=True):
                with self.assertRaises(touch.Refused):
                    approve_install(*args)
                native.assert_called_once_with(*args)
                calls = []
                approve_install(*args, authorize=lambda *args: calls.append(args))
                self.assertEqual(calls, [args])


class ApprovalTests(Fixtures):
    def setUp(self):
        super().setUp()
        if not Path("/usr/bin/openssl").is_file():
            self.skipTest("OpenSSL command required for native verifier")
        self.fixture = str(self.root / "test-only.pem")
        self.openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", self.fixture)
        pem = self.openssl("ec", "-in", self.fixture, "-pubout")
        self.device = proof.digest(pem)
        self.public = self.root / "devices" / self.device
        self.public.write_bytes(pem)
        self.public.chmod(0o600)
        servers._write(
            self.root / "device.json",
            dict(id=self.device, realm=self.realm, wrapped="test", pem=pem.decode()),
        )

    def openssl(self, *args, raw=b""):
        return subprocess.run(
            ["/usr/bin/openssl", *args], capture_output=True, check=True, input=raw, timeout=8
        ).stdout

    def sign(self, message):
        return base64.b64encode(
            self.openssl("dgst", "-sha256", "-sign", self.fixture, raw=message)
        ).decode()

    def envelope(self, **changes):
        msg = dict(
            v="eden-approval/1",
            at=self.now,
            action="device",
            device=self.device,
            realm=self.realm,
            intent=secrets.token_hex(32),
            nonce=secrets.token_hex(32),
        )
        msg.update(changes)
        return proof.canonical(dict(message=msg, signature=self.sign(proof.canonical(msg))))

    def test_receipt_replay_audit_revocation_and_deleted_history(self):
        raw = self.envelope()
        first = proof.record(self.root, raw)
        with self.assertRaises(sqlite3.IntegrityError):
            proof.record(self.root, raw)
        two = proof.record(self.root, self.envelope())
        self.assertEqual(two["prior"], first["chain"])
        self.assertEqual(proof.audit(self.root, first["chain"])["count"], 2)
        (self.public.parent / (self.device + ".revoked")).touch()
        with self.assertRaises(ValueError):
            proof.record(self.root, self.envelope())
        self.assertEqual(proof.audit(self.root, two["chain"])["count"], 2)
        db = sqlite3.connect(self.root / "approvals.sqlite")
        db.execute("DELETE FROM approvals WHERE rowid=2")
        db.commit()
        db.close()
        with self.assertRaises(ValueError):
            proof.audit(self.root, two["chain"])

    def test_scope_clock_and_device_changes_fail_closed(self):
        tamper = json.loads(self.envelope())
        tamper["message"]["action"] = "mitigation"
        for raw in (
            self.envelope(at=self.now - 46),
            self.envelope(at=self.now + 30),
            self.envelope(realm="4" * 64),
            self.envelope(extra=True),
            self.envelope(action="anything"),
            proof.canonical(tamper),
            b"x" * 4097,
        ):
            with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                proof.record(self.root, raw)

    def test_signed_approval_only_after_confirmation_and_remote_verification(self):
        def signer(project, mode, values):
            self.assertEqual(mode, "sign")
            self.assertIn("Server setup", values["label"])
            return dict(
                signature=self.sign(base64.b64decode(values["message"])), pem=self.public.read_text()
            )

        def host(project, op, body):
            self.assertEqual(op, "approve")
            self.assertNotIn(b"secret-label", body)
            return proof.record(self.root, body)

        session = dict(
            setup_plan=("ticket", time.monotonic() + 10, dict(kind="ssh", label="secret-label"), 1)
        )
        payload = dict(action="confirm", ticket="ticket")
        with (
            patch.object(touch, "native", side_effect=signer) as n,
            patch.object(secure, "read", side_effect=host) as remote,
        ):
            touch.gate(self.project, "/api/servers", dict(action="review"), session)
            self.assertFalse(n.called)
            touch.gate(self.project, "/api/servers", payload, session)
            self.assertEqual(remote.call_count, 1)
            checkpoint = servers._read(self.root / "checkpoint.json")
            self.assertEqual(proof.audit(self.root)["head"], checkpoint["head"])
            remote.side_effect = ValueError()
            with self.assertRaises(touch.Refused):
                touch.gate(self.project, "/api/servers", payload, session)

    def test_no_fallback_on_cancel_expiry_wrong_ticket_or_concurrent_review(self):
        session = {"setup_plan": ("A", time.monotonic() + 60, {"kind": "hostinger", "label": "A"}, 0)}
        with (
            patch.object(touch, "native", side_effect=touch.Refused()) as n,
            patch.object(secure, "read") as remote,
        ):
            for ticket in ("B", "A"):
                with self.assertRaises(touch.Refused):
                    touch.gate(self.project, "/api/servers", dict(action="confirm", ticket=ticket), session)
            self.assertEqual(n.call_count, 1)
            self.assertFalse(remote.called)

        def swap(*args):
            session["setup_plan"] = ("B", time.monotonic() + 10, {"kind": "hostinger", "label": "B"}, 0)

        with patch.object(touch, "authorize", side_effect=swap), self.assertRaises(touch.Refused):
            touch.gate(self.project, "/api/servers", dict(action="confirm", ticket="A"), session)

    def test_mitigation_approval_covers_binding_targets_and_action(self):
        from types import SimpleNamespace

        slot = SimpleNamespace(
            key="coordinator",
            revision="r",
            binding="server-id",
            plans={
                "ssh": SimpleNamespace(brief=lambda: dict(kind="ssh", target="sshd", before=300, after=600))
            },
        )
        session = {
            "mitigation": (
                "ticket",
                time.monotonic() + 60,
                self.now + 30,
                slot,
                "arm",
                "ssh",
                (None, (), ("ssh",)),
            )
        }
        body = dict(action="confirm", ticket="ticket", recovery=True)
        with patch.object(touch, "authorize") as gate:
            touch.gate(self.project, "/api/mitigation", body, session)
            signed = gate.call_args.args[2]["review"]
            self.assertEqual(
                (signed["change"], signed["binding"], signed["plans"][0]["after"]),
                ("arm", "server-id", 600),
            )

    def test_recovery_actions_do_not_depend_on_the_signer(self):
        with patch.object(touch, "authorize") as sign:
            for route, op in (
                ("action", "emergency-stop"),
                ("action", "pause"),
                ("mitigation", "stop"),
                ("servers", "cancel"),
            ):
                touch.gate(self.project, "/api/" + route, {"action": op}, {})
            for op in ("release", "normal"):
                touch.gate(
                    self.project,
                    "/api/response",
                    dict(action="confirm", ticket="a"),
                    {"response_plan": ("a", time.monotonic() + 2, "coordinator", op, ())},
                )
            self.assertFalse(sign.called)


class ObserverTests(Fixtures):
    def test_recovery_drill_never_modifies_the_route(self):
        original = servers._read(self.root / "observer.json")
        with (
            patch.object(secure, "receipt", return_value=original),
            patch.object(secure, "directory", return_value=self.root),
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", side_effect=["1" * 16, "a" * 16]),
            patch("builtins.print"),
            patch.object(secure, "admin", return_value={"marker": "a" * 16}) as admin,
        ):
            self.assertFalse(secure.recovery()["same_boot"])
            self.assertFalse((self.root / "recovery.json").exists())
            self.assertTrue(secure.recovery()["same_boot"])
            admin.assert_called_with("boot", realm=self.realm)
        self.assertEqual(original, servers._read(self.root / "observer.json"))

    def test_suspension_closes_all_restricted_commands(self):
        (self.root / "suspended").touch()
        with patch.object(watch, "BASE", self.root):
            for command in ("health", "minutes", "stream", "dashboard", "approve", "links " + "0" * 64):
                with self.assertRaises(ValueError):
                    watch.gateway(command)

    @patch("deploy.sync.COORDINATOR_USER", "observer")
    @patch("deploy.sync.COORDINATOR_IP", "192.0.2.1")
    def test_forced_identity_uses_no_agent_forwarding_or_private_route_fallback(self):
        key = self.root / "observer"
        key.touch(mode=0o600)
        argv = secure.ssh(self.project, "health")
        for flag in (
            "IdentityAgent=none",
            "IdentitiesOnly=yes",
            "StrictHostKeyChecking=yes",
            "ClearAllForwardings=yes",
            "ForwardAgent=no",
        ):
            self.assertIn(flag, argv)
        for command in ["", "shell", "health;", "links no", "dashboard /etc"]:
            with self.assertRaises(ValueError):
                secure.ssh(self.project, command)
            with self.assertRaises(ValueError):
                watch.gateway(command)
        self.assertEqual(secure.address("10.2.3.4"), "10.2.3.4")
        for invalid in ("127.0.0.1", "0.0.0.0", "203.0.113.1", "example.com", "fe80::a%en0"):
            with self.assertRaises(ValueError):
                secure.address(invalid)
        (self.root / "observer.json").unlink()
        (self.root / "installation.json").touch()
        self.assertTrue(secure.configured(self.project))
        with self.assertRaises(FileNotFoundError):
            secure.ssh(self.project, "health")

    def test_package_and_service_are_bounded(self):
        bundle = secure.bundle()
        self.assertEqual(bundle, secure.bundle())
        self.assertLess(len(bundle), 65536)
        with zipfile.ZipFile(io.BytesIO(bundle)) as z:
            self.assertEqual(
                set(z.namelist()), {"guard_probe.py", "__main__.py", "probe.py", "attestation.py"}
            )
        unit = watch_install.SERVICE
        for line in (
            "RestrictAddressFamilies=AF_UNIX",
            "NoNewPrivileges=yes",
            "RuntimeDirectoryMode=0700",
            "Restart=always",
            "MemoryMax=96M",
            "WantedBy=default.target",
        ):
            self.assertIn(line, unit)

    def test_no_retention_past_three_hours_or_when_unreadable(self):
        items = deque(maxlen=180)
        for t in range(self.now - 14400, self.now + 1, 60):
            watch.retain(items, {"at": t, "coverage": [2, 0, 0, 0]}, t)
        self.assertEqual(len(items), 180)
        self.assertGreaterEqual(items[0]["at"] - 60, self.now - 10800)
        watch.retain(items, {"at": self.now + 60, "coverage": [0] * 4}, self.now + 60)
        self.assertEqual(items[-1]["at"], self.now)
        watch.retain(items, None, self.now - 120)
        self.assertFalse(items)

    def test_backfill_cannot_trigger_current_actions_or_restore_cleared_frames(self):
        monitor = threats.Monitor(self.project, None)
        key = "coordinator"
        spec = ("installed", "fixture")
        history = monitor.histories[key, spec] = threats.History()

        def frame(t):
            return dict(at=t, coverage=[2, 0, 0, 0], limited=False, buckets=[[t - 5, 25, 0, 0, 0, 0, 0, 1]])

        frames = [frame(self.now - 300), frame(self.now - 150), frame(self.now - 5)]
        servers._write(self.root / "cut.json", {"after": self.now - 240})
        with patch.object(secure, "read", return_value=frames):
            monitor._restore_minutes(key, spec, threading.Event())
        self.assertEqual(history.view(self.now)["state"], "waiting")
        self.assertEqual(len(history.bins), 12)
        self.assertEqual(min(history.bins), self.now - 210)
        history.accept(dict(frame(self.now), buckets=[]), self.now)
        self.assertEqual(history.view(self.now)["level"], "quiet")

    def test_append_scoped_key_is_idempotent_and_preserves_old_access(self):
        folder = self.project / ".ssh"
        folder.mkdir(mode=0o700)
        path = folder / "authorized_keys"
        path.write_bytes(b"existing fixture\n")
        path.chmod(0o600)
        program = self.root / "watch.pyz"
        program.write_bytes(b"sample")
        public = base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + secrets.token_bytes(32)).decode()
        req = dict(public="ssh-ed25519 " + public, digest=hashlib.sha256(b"sample").hexdigest())
        with (
            patch.multiple(watch_install, HOME=self.project, BASE=self.root, PROGRAM=program),
            patch.object(watch_install, "control"),
        ):
            for _ in range(2):
                watch_install.grant(req)
            with self.assertRaises(ValueError):
                watch_install.grant(dict(req, public=req["public"] + "\n"))
        self.assertTrue(path.read_bytes().startswith(b"existing fixture\nrestrict,command="))
        self.assertEqual(len(path.read_bytes().splitlines()), 2)


class ConfiguredObserverAccountTests(unittest.TestCase):
    def test_installer_rejects_unconfigured_root_and_shared_accounts(self):
        from types import SimpleNamespace

        user = SimpleNamespace(pw_name="observer", pw_uid=1001, pw_gid=1001, pw_dir="/srv/observer")
        group = SimpleNamespace(gr_name="observer", gr_gid=1001, gr_mem=[])
        with (
            patch.object(watch_install.os, "getuid", return_value=1001),
            patch.object(watch_install.os, "getgid", return_value=1001),
            patch.object(watch_install.pwd, "getpwuid", return_value=user),
            patch.object(watch_install.pwd, "getpwall", return_value=[user]),
            patch.object(watch_install.grp, "getgrgid", return_value=group),
            patch.object(watch_install, "HOME", Path(user.pw_dir)),
            patch.object(watch_install, "install", return_value={"ok": True}) as install,
        ):
            for account in [None, "root", "different", "bad;command"]:
                with self.assertRaises(ValueError):
                    watch_install.manage(dict(operation="install", account=account))
            self.assertEqual(
                watch_install.manage(dict(operation="install", account="observer")), {"ok": True}
            )
            group.gr_mem = ["another"]
            with self.assertRaises(ValueError):
                watch_install.manage(dict(operation="install", account="observer"))
            install.assert_called_once()

    def test_watch_requires_private_explicit_dashboard_path(self):
        with tempfile.TemporaryDirectory() as work, patch.object(watch, "BASE", Path(work)):
            path = Path(work) / "dashboard-path"
            with self.assertRaises(FileNotFoundError):
                watch.dashboard_path()
            path.write_text("/srv/observer/dashboard.json")
            path.chmod(0o600)
            self.assertEqual(watch.dashboard_path(), Path("/srv/observer/dashboard.json"))
            path.write_text("/srv/../private")
            with self.assertRaises(ValueError):
                watch.dashboard_path()
