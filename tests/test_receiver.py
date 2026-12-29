"""Real TLS and the copied one-liner, with fictional telemetry and no service install."""

import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from console.server import clean
from console.setup import Setup, SetupError
from deploy import receiver, servers
from tests.test_servers import discovery


class ReceiverOffTests(unittest.TestCase):
    def test_shared_receiver_observation_contract(self):
        path = Path(__file__).resolve().parents[1] / "receiver/testdata/observations.json"
        for case in json.loads(path.read_bytes()):
            with self.subTest(case=case["name"]):
                now, sample = case["now"], case["snapshot"]
                if case["health"] == "invalid":
                    with self.assertRaises(ValueError):
                        servers._validate_observation(sample, offline=True, current_time=now)
                    continue
                snap = servers._validate_observation(sample, offline=True, current_time=now)
                for kind in ("paired", "ssh"):
                    profile = dict(kind=kind, id="fixture", label="Fixture", include_labels=False)
                    view = servers.host_view(profile, snap, None, [], {"status": "live"}, now=now)
                    self.assertEqual(view["health"], case["health"])

    def test_invalid_report_is_visible_until_a_clean_round(self):
        with (
            tempfile.TemporaryDirectory() as work,
            patch.dict(os.environ, EDEN_SYNC_ENABLED="1"),
            patch("deploy.receiver.read_config", return_value={"certificate": "fictional"}),
        ):
            chan = receiver.Channel(Path(work))
            with patch(
                "deploy.receiver.remote",
                return_value={"certificate": "fictional", "devices": [{"id": "a" * 32}]},
            ):
                chan.sync()
            self.assertEqual(chan.transport_status(), "unavailable")
            chan.last = 0
            with patch("deploy.receiver.remote", return_value={"certificate": "fictional", "devices": []}):
                chan.sync()
            self.assertEqual(chan.transport_status(), "current")

    def test_disabled_has_no_network_or_storage(self):
        with tempfile.TemporaryDirectory() as root, patch.object(receiver, "remote") as call:
            c = receiver.Channel(Path(root))
            self.assertFalse(c.enabled())
            self.assertFalse(c.hosts())
            self.assertFalse(c.sync())
            with self.assertRaises(receiver.ReceiverError):
                c.issue()
            call.assert_not_called()
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_installer_is_deterministic_and_checked(self):
        self.assertEqual(receiver.bundle(), receiver.bundle())
        with self.assertRaises(receiver.ReceiverError):
            receiver.command({"host": "127.0.0.1", "port": 9443}, {"invite": "wrong"}, False, "install")


def fixture():
    item = discovery(services=False, containers=True)
    item["at"] = int(time.time())
    row = item["engines"][0]["containers"][0]
    row["started_at"] = item["at"] - row["age_seconds"]
    item["system"]["architecture"] = "aarch64"
    return item


@unittest.skipUnless(shutil.which("go"), "Go required for loopback receiver")
class ReceiverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.exe = cls.root / "relay"
        subprocess.run(
            ["go", "build", "-trimpath", "-buildvcs=false", "-o", str(cls.exe), "receiver/main.go"],
            env=dict(
                os.environ,
                GOTELEMETRY="off",
                GOTOOLCHAIN="local",
                CGO_ENABLED="0",
                GOCACHE=str(Path.cwd() / ".local/go-cache"),
            ),
            check=True,
            timeout=120,
        )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        fake = ("def collect(include_labels=False):\n return " + repr(fixture()) + "\n").encode()
        self.bundle = receiver.bundle(fake)
        self.file = self.dir / "app.pyz"
        self.file.write_bytes(self.bundle)
        self.start()
        self.config = {"host": "127.0.0.1", "port": self.port, **self.admin({"action": "status"})}
        for guard in (
            patch.object(receiver, "read_config", return_value=self.config),
            patch.object(receiver, "bundle", return_value=self.bundle),
            patch.object(receiver, "remote", side_effect=self.admin),
            patch.dict(os.environ, EDEN_SYNC_ENABLED="1"),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        self.channel = receiver.Channel(self.dir)

    def start(self):
        self.service = subprocess.Popen(
            [self.exe, "serve", self.dir, "127.0.0.1", "127.0.0.1:" + str(self.port), self.file]
        )
        self.addCleanup(self.stop, self.service)
        for _ in range(150):
            try:
                if self.admin({"action": "status"}).get("ok"):
                    return
            except subprocess.CalledProcessError:
                time.sleep(0.02)
        self.fail("Receiver did not start")

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=4)

    def admin(self, op):
        return json.loads(
            subprocess.run(
                [self.exe, "admin", self.dir],
                input=json.dumps(op).encode(),
                capture_output=True,
                timeout=4,
                check=True,
            ).stdout
        )

    def request(self, ca, secret, route, payload):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cadata=base64.b64decode(ca))
        client = http.client.HTTPSConnection("127.0.0.1", self.port, context=ctx, timeout=3)
        try:
            client.request(
                "POST", "/v1/" + route, json.dumps(payload), {"Authorization": "Bearer " + secret}
            )
            res = client.getresponse()
            raw = res.read()
            return res.status, json.loads(raw) if raw else {}
        finally:
            client.close()

    def test_exact_copied_command_arrives_once_and_revoke_removes_it(self):
        console = Setup(self.dir)
        console.channel = self.channel
        session = {}
        self.channel.sync()
        request = clean(
            console.request(
                session,
                {
                    "action": "invite",
                    "label": "Test node",
                    "labels": False,
                    "mode": "foreground",
                    "vendor": "hardware",
                },
            )
        )
        self.assertNotIn("command", json.dumps(session))
        watch = {"action": "watch", "id": request["id"]}
        with self.assertRaises(SetupError):
            console.request({}, watch)
        process = subprocess.Popen(
            ["sh", "-c", request["command"]],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            for _ in range(100):
                if self.admin({"action": "status"})["devices"] == 1:
                    break
                if process.poll() is not None:
                    break
                time.sleep(0.05)
            self.assertEqual(self.admin({"action": "status"})["devices"], 1)
            self.assertEqual(console.request(session, watch)["state"], "done")
            self.assertNotIn("pending_enrollment", session)
            hosts = self.channel.hosts()
            self.assertEqual(len(hosts), 1)
            h = hosts[0]
            self.assertEqual(h["observer_mode"], "foreground")
            self.assertEqual(
                (h["hostname"], h["provider"], h["system"]["architecture"]),
                ("Test node", "Home server", "aarch64"),
            )
            self.assertEqual(len(h["fleet"]["containers"]), 1)
            self.assertNotIn("fictional-app", json.dumps(h))
            self.assertEqual(h["mode"], "read-only")
            with patch.object(receiver.time, "time", return_value=h["at"] + servers.MAX_AGE + 1):
                stale = self.channel.hosts()[0]
                self.assertEqual(stale["health"], "stale")
                self.assertEqual(stale["checks"]["observation"]["status"], "unknown")
            replay = subprocess.run(["sh", "-c", request["command"]], capture_output=True, timeout=5)
            self.assertNotEqual(replay.returncode, 0)
            self.channel.discard(request["id"], revoke=True)
            self.assertFalse(self.channel.hosts())
            self.assertEqual(self.admin({"action": "status"})["devices"], 0)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
            process.communicate(timeout=5)

    def test_context_isolated_and_survives_restart(self):
        ticket = self.admin({"action": "invite", "vendor": "other"})
        key = "a" * 64

        def call(route, body, key=key):
            return self.request(ticket["ca"], key, route, body)

        self.assertEqual(call("admin", {})[0], 403)
        self.assertEqual(call("report", fixture())[0], 403)
        info = fixture()
        info["at"] -= 120
        info["engines"][0]["containers"][0]["started_at"] -= 120
        payload = {"snapshot": info, "digest": hashlib.sha256(key.encode()).hexdigest()}
        self.assertEqual(call("join", payload, ticket["invite"])[0], 200)
        self.assertEqual(call("join", payload, ticket["invite"])[0], 403)
        self.assertEqual(call("admin", {})[0], 404)
        self.assertEqual(call("report", info)[0], 422)
        self.assertEqual(call("report", fixture())[0], 200)
        self.channel.sync(True)
        self.assertEqual(len(self.channel.hosts()[0]["samples"]), 2)
        self.assertIn("round", call("pulse", {})[1])
        self.assertNotIn(key, (self.dir / ("node-" + ticket["id"] + ".json")).read_text())
        self.stop(self.service)
        self.start()
        self.assertEqual(call("pulse", {})[0], 200)
        self.assertEqual(self.admin({"action": "status"})["devices"], 1)
        self.channel.discard(ticket["id"], revoke=True)
        self.assertEqual(call("pulse", {})[0], 403)

    def test_invite_cancel_and_binding(self):
        result = self.admin({"action": "invite"})
        with self.assertRaises(receiver.ReceiverError):
            receiver.command(dict(self.config, certificate="0" * 64), result, False, "install")
        self.channel.discard(result["id"])
        self.assertEqual(self.request(result["ca"], result["invite"], "package", {})[0], 403)
        self.assertEqual(self.admin({"action": "status"})["pending"], 0)
        self.assertFalse(servers.list_profiles(self.dir))

    def test_signals_require_both_permissions_and_are_volatile(self):
        now = int(time.time()) // 5 * 5
        record = {
            "at": now,
            "coverage": [2, 0, 0, 0],
            "limited": False,
            "buckets": [[now - 5, 19, 0, 0, 0, 0, 0, 0]],
        }
        for enabled in (False, True):
            ticket = self.admin({"action": "invite", "vendor": "hardware", "threats": enabled})
            device = ticket["id"]
            token = ("a" if enabled else "b") * 64
            payload = {"snapshot": fixture(), "digest": hashlib.sha256(token.encode()).hexdigest()}
            self.assertEqual(self.request(ticket["ca"], ticket["invite"], "join", payload)[0], 200)

            def post(value):
                return self.request(ticket["ca"], token, "signals", value)[0]

            self.assertEqual(post(record), 422)
            op = {"action": "signals", "ids": [device]}
            self.assertFalse(self.admin(op)["frames"])
            pulse = self.request(ticket["ca"], token, "pulse", {})[1]
            self.assertEqual(bool(pulse.get("signals")), enabled)
            self.assertEqual(post(dict(record, message="private")), 422)
            self.assertEqual(post(record), 200 if enabled else 422)
            self.assertNotIn("buckets", (self.dir / ("node-" + device + ".json")).read_text())
            self.assertEqual(self.admin(op)["frames"], {device: record} if enabled else {})
            self.assertFalse(self.admin({"action": "signals", "ids": []})["frames"])
            self.assertEqual(post(record), 422)
