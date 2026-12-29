"""Only fictional VPS accounts, keys, targets and temporary operator directories."""

import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from console import hostinger, setup
from deploy import servers
from tests.test_servers import discovery, NOW


class SetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.setup = setup.Setup(self.root)
        self.session = {}
        self.values = {
            "kind": "ssh",
            "label": "Sample node",
            "target": "deploy@server.example",
            "labels": False,
        }
        for guard in (
            patch.dict(os.environ, EDEN_SYNC_ENABLED="1"),
            patch("deploy.servers.time.time", return_value=NOW),
            patch("subprocess.Popen", side_effect=AssertionError("transport")),
            patch("http.client.HTTPSConnection", side_effect=AssertionError("provider")),
        ):
            guard.start()
            self.addCleanup(guard.stop)

    def review(self, **changes):
        return self.setup.request(
            self.session, {"action": "review", "values": dict(self.values, **changes)}
        )

    def confirm(self, review):
        payload = {"action": "confirm", "ticket": review["ticket"]}
        self.assertEqual(self.setup.request(self.session, payload)["state"], "starting")
        for _ in range(150):
            result = self.setup.request(self.session, {"action": "status"})
            if result["state"] != "starting":
                break
            time.sleep(0.01)
        self.assertFalse(self.setup.busy)
        with self.assertRaises(setup.SetupError):
            self.setup.request(self.session, payload)
        return result

    def test_before_and_after_first_valid_observation(self):
        with patch.object(
            servers, "_remote", return_value=discovery(at=int(time.time()), containers=True)
        ) as remote:
            review = self.review()
            self.assertEqual(servers.list_profiles(self.root), [])
            remote.assert_not_called()
            self.assertEqual(
                self.confirm(review),
                {"state": "done", "host": "server-sample-node", "label": "Sample node"},
            )
            remote.assert_called_once()
        data = servers.snapshots(self.root)
        self.assertEqual(data[0]["id"], "server-sample-node")
        self.assertTrue(data[0]["fleet"]["containers"])
        self.assertNotIn(self.values["target"], json.dumps(data))
        with self.assertRaises(setup.SetupError):
            self.review(label="Copy")

    def test_unreachable_or_invalid_no_profile_or_reflected_output(self):
        for result in (OSError("private"), {"at": 1}):
            with patch.object(servers, "_remote", side_effect=[result]):
                response = self.confirm(self.review())
                self.assertEqual(response["state"], "failed")
                self.assertNotIn("private", response["message"])
                self.assertEqual(servers.list_profiles(self.root), [])

    def test_no_local_or_free_form_execution(self):
        for fields in (
            {"kind": "local"},
            {"kind": "create"},
            {"kind": "vm"},
            {"target": "localhost"},
            {"target": "127.1.1.1"},
            {"target": "::1"},
            {"target": "name@::ffff:127.0.0.1"},
            {"target": "-oX=yes"},
            {"target": "host; reboot"},
            {"target": "name:password@machine"},
            {"labels": 1},
            {"command": "extra"},
            {"label": "Hostinger"},
            {"label": "Coordinator"},
        ):
            with self.subTest(fields=fields), self.assertRaises(setup.SetupError):
                self.review(**fields)
        with patch.dict(os.environ, EDEN_SYNC_ENABLED="0"), self.assertRaises(setup.SetupError):
            self.review()

    def test_ticket_is_private_expiring_and_immutable(self):
        payload = {"action": "confirm", "ticket": self.review()["ticket"]}
        with self.assertRaises(setup.SetupError):
            self.setup.request({}, payload)
        with self.assertRaises(setup.SetupError):
            self.setup.request(self.session, dict(payload, target="another"))
        with (
            patch("console.setup.time.monotonic", return_value=time.monotonic() + 181),
            self.assertRaises(setup.SetupError),
        ):
            self.setup.request(self.session, payload)
        self.assertEqual(servers.list_profiles(self.root), [])

    def account(self):
        self.values = {"kind": "hostinger", "plans": 14, "regions": 7, "systems": 32, "keys": 6}
        self.vm = {"id": 14, "state": "initial", "plan": "Sample", "hostname": "sample.invalid"}
        self.key = {"id": 6, "name": "work", "key": "ssh-ed25519 fictional-data"}
        self.posts = []
        self.session["provider"] = hostinger.Grant("test-only-placeholder")
        self.addCleanup(self.session["provider"].close)

        def fake(access, path, body=None):
            if body is not None:
                self.posts.append((path, body))
                return
            return {
                "virtual-machines": [
                    self.vm,
                    {"id": 15, "state": "running"},
                    {"id": 16, "state": "stopped"},
                ],
                "templates": [{"id": 32, "name": "Ubuntu"}],
                "data-centers": [{"id": 7, "city": "Sample City"}],
                "public-keys?page=1": {"data": [self.key]},
            }[path]

        for mock in (patch.object(hostinger, "_request", side_effect=fake),):
            mock.start()
            self.addCleanup(mock.stop)

    def test_prepaid_activation_bound_to_host_and_key(self):
        self.account()
        catalog = self.setup.request(self.session, {"action": "catalog"})
        self.assertEqual([p["id"] for p in catalog["plans"]], [14])
        self.assertNotIn("fictional-data", json.dumps(catalog))
        review = self.review()
        self.assertNotIn("fictional-data", json.dumps(review))
        self.assertNotIn("_key_digest", json.dumps(review))
        self.assertFalse(self.posts)
        result = self.confirm(review)
        self.assertEqual(result["state"], "provisioned")
        self.assertEqual(
            self.posts,
            [
                (
                    "virtual-machines/14/setup",
                    {"template_id": 32, "data_center_id": 7, "ssh_keys": [self.key["key"]]},
                )
            ],
        )
        self.assertEqual(servers.list_profiles(self.root), [])

    def test_never_setup_running_changed_or_unknown_plan(self):
        self.account()
        for fields in (
            {"plans": 15},
            {"plans": 16},
            {"plans": True},
            {"keys": 111},
            {"password": "x"},
            {"systems": "32"},
        ):
            with self.assertRaises(setup.SetupError):
                self.review(**fields)
        review = self.review()
        self.key["key"] = "ssh-ed25519 changed"
        self.assertEqual(self.confirm(review)["state"], "failed")
        review = self.review()
        self.vm["state"] = "running"
        self.assertEqual(self.confirm(review)["state"], "failed")
        self.assertFalse(self.posts)

    def test_provider_disabled_by_default_expires_and_disconnects(self):
        self.assertFalse(setup.capabilities(self.session)["hostinger"])
        with self.assertRaises(setup.SetupError):
            self.setup.request(self.session, {"action": "catalog"})
        self.account()
        grant = self.session["provider"]
        self.assertTrue(setup.capabilities(self.session)["hostinger"])
        self.assertFalse(setup.capabilities({})["hostinger"])
        with patch("time.monotonic", return_value=grant.expires + 1):
            with self.assertRaises(setup.SetupError):
                hostinger._access(self.session)
        self.setup.request(self.session, {"action": "disconnect"})
        self.assertFalse(grant.active())
        self.assertFalse(setup.capabilities(self.session)["hostinger"])
