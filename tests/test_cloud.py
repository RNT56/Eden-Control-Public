"""Provider contracts with in-memory responses and no provider access."""

import base64
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

from console import cloud, hostinger, setup
from console.hostinger import SetupError


def replies():
    key = {"id": 33, "name": "Sample key", "public_key": "ssh-ed25519 fictional"}
    return {
        "hetzner": {
            "locations": {"locations": [{"name": "sample1", "city": "Sample West"}]},
            "server_types": {
                "server_types": [
                    {
                        "name": "demo-small",
                        "architecture": "x86",
                        "cores": 2,
                        "memory": 4,
                        "disk": 40,
                        "locations": [{"name": "sample1", "available": True}],
                    }
                ]
            },
            "ssh_keys": {"ssh_keys": [dict(key)]},
            "images": {
                "images": [
                    {"id": 12, "description": "Ubuntu 24.04", "architecture": "x86", "status": "available"}
                ]
            },
            "pricing": {
                "pricing": {
                    "currency": "EUR",
                    "server_types": [
                        {
                            "name": "demo-small",
                            "prices": [{"location": "sample1", "price_monthly": {"gross": "4.00"}}],
                        }
                    ],
                    "primary_ips": [
                        {
                            "type": "ipv4",
                            "prices": [{"location": "sample1", "price_monthly": {"gross": "0.50"}}],
                        }
                    ],
                }
            },
            "servers": {"server": {"id": 99}},
        },
        "digitalocean": {
            "regions": {"regions": [{"slug": "sample2", "name": "Sample East", "available": True}]},
            "sizes": {
                "sizes": [
                    {
                        "slug": "s-example",
                        "memory": 1024,
                        "vcpus": 1,
                        "regions": ["sample2"],
                        "disk": 25,
                        "price_monthly": 6,
                    }
                ]
            },
            "images": {
                "images": [
                    {
                        "id": 12,
                        "name": "24.04 LTS",
                        "distribution": "Ubuntu",
                        "min_disk_size": 20,
                        "regions": ["sample2"],
                    }
                ]
            },
            "account/keys": {"ssh_keys": [dict(key)]},
            "droplets": {"droplet": {"id": 99}},
        },
        "vultr": {
            "regions": {"regions": [{"id": "sample3", "city": "Sample East"}]},
            "plans": {
                "plans": [
                    {
                        "id": "sample-standard",
                        "type": "vc2",
                        "locations": ["sample3"],
                        "vcpu_count": 1,
                        "ram": 1024,
                        "disk": 25,
                        "monthly_cost": 5.0,
                    }
                ]
            },
            "os": {
                "os": [
                    {"id": 12, "name": "Debian 12", "arch": "x64"},
                    {"id": 13, "name": "Windows", "arch": "x64"},
                ]
            },
            "ssh-keys": {"ssh_keys": [{"id": "33", "name": "Sample key", "ssh_key": key["public_key"]}]},
            "instances": {"instance": {"id": 99}},
        },
    }


class CloudTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.console = setup.Setup(Path(temp.name))
        self.rows = replies()
        self.writes = []
        self.failure = False

        def serve(session, vendor, route, body=None):
            if body is not None:
                self.writes.append((vendor, route, body))
                if self.failure:
                    raise SetupError("Unconfirmed")
            return self.rows[vendor][route.split("?")[0]]

        for guard in (
            patch.dict(os.environ, EDEN_SYNC_ENABLED="1"),
            patch.object(cloud, "_request", side_effect=serve),
            patch.object(cloud.http.client, "HTTPSConnection", side_effect=AssertionError("real network")),
        ):
            guard.start()
            self.addCleanup(guard.stop)

    def session(self, vendor):
        grant = hostinger.Grant("fixture-only-secret", vendor)
        self.addCleanup(grant.close)
        return {"provider": grant}

    def choices(self, vendor="hetzner", auto=False):
        session = self.session(vendor)
        data = self.console.request(session, {"action": "catalog", "vendor": vendor})
        self.assertNotIn("ssh-ed25519", json.dumps(data))
        self.assertEqual(len(data["systems"]), 1)
        values = {k: data[k][0]["id"] for k in cloud.FIELDS}
        return session, dict(values, kind=vendor, label="sample-01", auto=auto)

    def test_review_and_plain_order(self):
        for vendor, total, endpoint in (
            ("hetzner", "EUR 4.5/month", "servers"),
            ("digitalocean", "USD 6/month", "droplets"),
            ("vultr", "USD 5/month", "instances"),
        ):
            with self.subTest(vendor=vendor):
                session, values = self.choices(vendor)
                review = self.console.request(session, {"action": "review", "values": values})
                self.assertEqual(review["plan"]["cost"], total)
                self.assertFalse(any(key.startswith("_") for key in review["plan"]))
                self.assertNotIn("fixture-only-secret", json.dumps(review))
                request = {"action": "confirm", "ticket": review["ticket"], "charge": values["label"]}
                self.console.request(session, request)
                for _ in range(100):
                    if not self.console.busy:
                        break
                    time.sleep(0.01)
                created = self.console.request(session, {"action": "status"})
                self.assertEqual(created["state"], "created")
                self.assertEqual(created["reference"], "99")
                with self.assertRaises(SetupError):
                    self.console.request(session, request)
                actual, route, body = self.writes[-1]
                self.assertEqual((actual, route), (vendor, endpoint))
                self.assertEqual(body.get("os_id", body.get("image")), 12)
                self.assertEqual(
                    body.get("sshkey_id", body.get("ssh_keys")), ["33"] if vendor == "vultr" else [33]
                )
                self.assertNotIn("user_data", body)
        self.assertEqual(len(self.writes), 3)

    def test_lost_confirmation_survives_restart_and_requires_explicit_outcome(self):
        session, values = self.choices()
        ticket = self.console.request(session, {"action": "review", "values": values})["ticket"]
        self.failure = True
        self.console.request(session, {"action": "confirm", "ticket": ticket, "charge": values["label"]})
        for _ in range(150):
            if not self.console.busy:
                break
            time.sleep(0.01)
        self.assertFalse(self.console.busy)
        self.assertEqual(len(self.writes), 1)
        restarted = setup.Setup(self.console.project)
        status = restarted.request({}, {"action": "status"})
        (operation,) = status["operations"]
        self.assertEqual(operation["outcome"], "unconfirmed")
        self.assertNotIn("plan_digest", operation)
        path = self.console.project / ".local/servers/operations.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for word in ("fixture-only-secret", "ssh-ed25519", "_values", "command", "ticket"):
            self.assertNotIn(word, path.read_text())
        with self.assertRaisesRegex(SetupError, "previous request"):
            restarted.request(session, {"action": "review", "values": values})
        payload = dict(
            action="reconcile",
            operation=operation["operation"],
            outcome="found",
            reference="order-99",
            label=values["label"],
        )
        for bad in (
            dict(payload, operation="b" * 32),
            dict(payload, label="wrong"),
            dict(payload, outcome="absent"),
        ):
            with self.assertRaises(SetupError):
                restarted.request({}, bad)
        restarted.request({}, payload)
        with self.assertRaises(SetupError):
            restarted.request({}, payload)
        recorded = setup.Setup(self.console.project).request({}, {"action": "status"})["operations"][0]
        self.assertEqual(recorded["reference"], "order-99")
        self.assertEqual(recorded["outcome"], "found")
        self.assertEqual(len(self.writes), 1)

    def test_provider_accepted_but_final_receipt_lost_stays_blocked(self):
        session, values = self.choices()
        plan = cloud.plan(session, values)
        save = setup.orders._save

        def lose_response(path, rows):
            if rows[0]["outcome"] == "confirmed":
                raise OSError("final commit failed")
            save(path, rows)

        with patch("console.orders._save", side_effect=lose_response), self.assertRaises(OSError):
            setup.apply(self.console.project, plan, lambda _: None, session, self.console.channel)
        self.assertEqual(len(self.writes), 1)
        restarted = setup.Setup(self.console.project)
        record = restarted.request({}, {"action": "status"})["operations"][0]
        self.assertEqual(record["outcome"], "unconfirmed")
        with self.assertRaises(SetupError):
            setup.apply(self.console.project, plan, lambda _: None, session, self.console.channel)
        self.assertEqual(len(self.writes), 1)

    def test_storage_failure_prevents_provider_dispatch(self):
        session, values = self.choices()
        plan = cloud.plan(session, values)
        with patch("console.orders._save", side_effect=OSError("full")), self.assertRaises(OSError):
            setup.apply(self.console.project, plan, lambda _: None, session, self.console.channel)
        self.assertEqual(self.writes, [])

    def test_expired_review_wrong_or_missing_charge(self):
        session, values = self.choices()
        for extra in ({}, {"charge": "other"}, {"charge": values["label"]}):
            info = self.console.request(session, {"action": "review", "values": values})
            if extra.get("charge") == values["label"]:
                session["setup_plan"] = (info["ticket"], 0, session["setup_plan"][2])
            with self.assertRaises(SetupError):
                self.console.request(session, {"action": "confirm", "ticket": info["ticket"], **extra})
        self.assertFalse(self.writes)

    def test_price_and_key_rechecked(self):
        session, values = self.choices("digitalocean")
        plan = cloud.plan(session, values)
        fields = self.rows["digitalocean"]
        for row, field in (
            (fields["sizes"]["sizes"][0], "price_monthly"),
            (fields["account/keys"]["ssh_keys"][0], "public_key"),
        ):
            with patch.dict(row, {field: "50"}):
                with self.assertRaisesRegex(SetupError, "changed"):
                    cloud.activate(session, plan, self.console.channel)
        self.assertFalse(self.writes)

    def test_architecture_min_disk_and_availability(self):
        for vendor, update in (
            ("hetzner", {"architecture": "arm"}),
            ("digitalocean", {"min_disk_size": 40}),
            ("digitalocean", {"regions": ["sample4"]}),
        ):
            session, values = self.choices(vendor)
            with patch.dict(self.rows[vendor]["images"]["images"][0], update):
                with self.assertRaisesRegex(SetupError, "compatible"):
                    cloud.plan(session, values)
        session, values = self.choices()
        self.rows["hetzner"]["server_types"]["server_types"][0]["locations"][0]["available"] = False
        with self.assertRaises(SetupError):
            cloud.plan(session, values)
        self.assertFalse(self.writes)

    def test_first_boot_is_optional_and_bounded(self):
        for vendor in cloud.PROVIDERS:
            session, values = self.choices(vendor, auto=True)
            with self.assertRaisesRegex(SetupError, "receiver"):
                self.console.request(session, {"action": "review", "values": values})
            channel = Mock()
            channel.issue.return_value = {"id": "abc", "command": "echo 'fixture invite'"}
            plan = setup.validate(self.console.project, values, session, channel)
            result = setup.apply(self.console.project, plan, lambda _: None, session, channel)
            self.assertEqual(session["pending_enrollment"], result["pair"])
            channel.issue.assert_called_once_with(label="sample-01", vendor=vendor)
            text = self.writes[-1][2]["user_data"]
            if vendor == "vultr":
                text = base64.b64decode(text).decode()
            self.assertEqual(text, "#!/bin/sh\nset -eu\necho 'fixture invite'\n")
            self.assertNotIn("fixture invite", json.dumps(result))

    def test_ambiguous_provider_failure_is_not_retried(self):
        session, values = self.choices("vultr", auto=True)
        channel = Mock()
        channel.issue.return_value = {"id": "abc", "command": "echo 'fixture'"}
        self.failure = True
        with self.assertRaisesRegex(SetupError, "duplicate charges"):
            cloud.activate(session, cloud.plan(session, values), channel)
        channel.discard.assert_called_once_with("abc")
        self.assertEqual(len(self.writes), 1)

    def test_wrong_vendor_disconnect_and_expiry_are_fail_closed(self):
        session = self.session("hetzner")
        with self.assertRaises(SetupError):
            hostinger._access(session)
        with self.assertRaises(SetupError):
            cloud.catalog(session, "vultr")
        session["provider"].expires = 0
        with self.assertRaises(SetupError):
            cloud.catalog(session, "hetzner")
        self.assertIsNone(self.console.request(session, {"action": "disconnect"})["vendor"])
        with self.assertRaises(SetupError):
            cloud.catalog(session, "hetzner")
        cloud._request.assert_not_called()

    def test_only_opaque_cursor_is_reused(self):
        cloud._request.side_effect = [
            {"os": [], "meta": {"links": {"next": "https://example.invalid/path?cursor=abc%2F123"}}},
            {"os": [{"id": 42}]},
        ]
        self.assertEqual(cloud._list({}, "vultr", "systems"), [{"id": 42}])
        self.assertEqual(cloud._request.call_args.args[-1], "os?per_page=100&cursor=abc%2F123")


class TransportTests(unittest.TestCase):
    def test_fixed_api_paths_and_authentication(self):
        for vendor, (domain, base, create) in cloud.PROVIDERS.items():
            with self.subTest(vendor=vendor), patch.object(cloud.http.client, "HTTPSConnection") as factory:
                grant = hostinger.Grant("fictional-provider-material", vendor)
                self.addCleanup(grant.close)
                session = {"provider": grant}
                connection = factory.return_value
                response = connection.getresponse.return_value
                response.status = 201
                response.read.return_value = b'{"ok":true}'
                self.assertEqual(cloud._request(session, vendor, create, {"name": "fixture"}), {"ok": True})
                factory.assert_called_once_with(domain, timeout=12)
                method, path, body, headers = connection.request.call_args.args
                self.assertEqual((method, path), ("POST", base + create))
                self.assertEqual(headers["Authorization"], "Bearer fictional-provider-material")
                self.assertNotIn("fictional-provider-material", body)
                with self.assertRaises(SetupError):
                    cloud._request(session, vendor, "unexpected", {"name": "fixture"})
                self.assertEqual(connection.request.call_count, 1)

    def test_provider_redirect_is_not_followed(self):
        with patch.object(cloud.http.client, "HTTPSConnection") as factory:
            grant = hostinger.Grant("fictional-provider-material", "hetzner")
            self.addCleanup(grant.close)
            connection = factory.return_value
            response = connection.getresponse.return_value
            response.status = 307
            with self.assertRaises(SetupError):
                cloud._request({"provider": grant}, "hetzner", "servers", {"name": "fixture"})
            self.assertEqual(connection.request.call_count, 1)
            connection.close.assert_called_once()
            response.read.assert_not_called()
