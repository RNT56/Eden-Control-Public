"""No provider connectivity, live data or signing hardware is used by these tests."""

import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from adapters import catalog
from console import hosting, site_control, touch
from console.projects import Projects
from console.server import clean
from deploy import servers, site_services
from tests.test_projects import seed


class SiteControlTests(unittest.TestCase):
    def setUp(self):
        from tests.connections import install

        install(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.root.mkdir()
        data = seed(self.root, ("shop", "portal", "sample-lib"))
        for k, r in data["projects"].items():
            r["repository_id"] = site_control.REPOSITORIES.get(k, 12)
        self.path = catalog.write_catalog(data, root=self.root)
        self.projects = Projects(self.root, clean)
        self.manager = site_control.SiteControl(self.projects)
        self.projects.hosting.enabled = True
        self.session = {}
        self.present = True
        self.record = dict(status="offline", id="fixture", deployment="a" * 24)
        self.projects.hosting.record("shop", "offline", "HTTP 404")

        def fake(name, **kwargs):
            m = patch(name, **kwargs)
            self.addCleanup(m.stop)
            return m.start()

        self.pair = fake("console.touch.status", return_value="paired")
        self.approve = fake("console.touch.authorize")
        self.probe = fake("console.hosting.check", side_effect=lambda key: (self.record["status"], "HTTPS"))
        self.inspect = fake("console.site_provider.inspect", side_effect=lambda *a: self.record.copy())
        self.change = fake(
            "console.site_provider.change",
            side_effect=lambda r, k, target, b: self.record.update(status=target),
        )
        self.wait = fake("console.site_control.time.sleep")

    def send(self, value, session=None):
        return self.manager.request(
            self.session if session is None else session, value, lambda: self.present
        )

    def plan(self, target="online"):
        review = self.send(dict(action="review", project="shop", target=target))
        self.assertNotIn("binding", review)
        return dict(action="confirm", ticket=review["ticket"], phrase=review["phrase"])

    def test_roundtrip_receipts_and_no_replay(self):
        for direction in ("online", "offline"):
            payload = self.plan(direction)
            self.assertEqual(payload["phrase"], direction.upper() + " shop")
            outcome = self.send(payload)
            self.assertEqual(outcome["result"], "verified")
            self.assertEqual(outcome["site"]["status"], direction)
            self.assertEqual(self.approve.call_args.args[1], "servers")
            self.assertEqual(
                self.approve.call_args.args[2]["binding"]["deployment"], self.record["deployment"]
            )
            with self.assertRaises(site_control.Refused):
                self.send(payload)
        self.assertEqual(self.change.call_count, 2)
        self.assertEqual(self.approve.call_count, 2)
        events = self.manager._history()
        self.assertEqual([x["target"] for x in events], ["online", "offline"])
        self.assertNotIn(payload["ticket"], json.dumps(events))
        self.assertFalse(self.manager.journal.stat().st_mode & 0o077)

    def test_binding_phrase_cancel_session_and_expiry(self):
        payload = self.plan()
        with self.assertRaises(site_control.Refused):
            self.send(payload, {})
        with self.assertRaises(site_control.Refused):
            self.send(dict(payload, phrase="ONLINE portal"))
        with self.assertRaises(site_control.Refused):
            self.send(payload)
        payload = self.plan()
        self.send(dict(action="cancel", ticket=payload["ticket"]))
        with self.assertRaises(site_control.Refused):
            self.send(payload)
        payload = self.plan()
        self.session["site_review"]["deadline"] = time.monotonic()
        with self.assertRaises(site_control.Refused):
            self.send(payload)
        self.approve.assert_not_called()
        self.change.assert_not_called()

    def test_fixed_targets_and_exact_requests(self):
        base = dict(action="review", project="shop", target="online")
        for payload in [
            dict(base, host="override"),
            dict(base, project="sample-lib"),
            dict(base, project="unknown"),
            dict(base, target="offline"),
            dict(base, target="restart"),
            dict(base, project=[]),
        ]:
            with self.assertRaises(site_control.Refused):
                self.send(payload)
        self.inspect.assert_not_called()
        p = self.plan()
        with self.assertRaises(site_control.Refused):
            self.send(dict(p, project="portal"))
        self.approve.assert_not_called()
        self.change.assert_not_called()

    def test_disabled_unknown_sensor_and_mismatched_deployment(self):
        self.projects.hosting.enabled = False
        with self.assertRaises(site_control.Refused):
            self.plan()
        self.projects.hosting.enabled = True
        self.projects.hosting.record("shop", "unknown", "timeout")
        with self.assertRaises(site_control.Refused):
            self.plan()
        self.projects.hosting.record("shop", "offline", "missing")
        self.record["status"] = "online"
        with self.assertRaises(site_control.Refused):
            self.plan()
        self.record["status"] = "offline"
        self.pair.return_value = "unconfigured"
        with self.assertRaises(site_control.Refused):
            self.plan()
        self.change.assert_not_called()

    def test_authorization_and_session_rechecked(self):
        p = self.plan()
        self.approve.side_effect = touch.Refused("private")
        with self.assertRaisesRegex(site_control.Refused, "Touch ID"):
            self.send(p)
        with self.assertRaises(site_control.Refused):
            self.send(p)
        self.approve.side_effect = lambda *args: setattr(self, "present", False)
        with self.assertRaises(site_control.Refused):
            self.send(self.plan())
        self.change.assert_not_called()

    def test_emergency_stop_and_identity_change_during_review(self):
        p = self.plan()
        from orchestration import act

        self.assertTrue(
            act(self.root, dict(action="emergency-stop", actor="operator", reason="test"))["ok"]
        )
        with self.assertRaisesRegex(site_control.Refused, "Emergency"):
            self.send(p)
        self.assertTrue(
            act(
                self.root,
                dict(action="reset-emergency-stop", actor="operator", reason="test", controls_version=1),
            )["ok"]
        )
        p = self.plan()
        self.approve.side_effect = lambda *args: self.record.update(deployment="b" * 24)
        with self.assertRaisesRegex(site_control.Refused, "changed"):
            self.send(p)
        p = self.plan()
        self.path.unlink()
        with self.assertRaises(site_control.Refused):
            self.send(p)
        self.change.assert_not_called()

    def test_parallel_change_and_write_failure_fail_closed(self):
        p = self.plan()
        self.manager.serial.acquire()
        try:
            with self.assertRaises(site_control.Refused):
                self.send(p)
        finally:
            self.manager.serial.release()
        with patch.object(servers, "_write", side_effect=OSError("private")):
            with self.assertRaisesRegex(site_control.Refused, "No change"):
                self.send(p)
        self.change.assert_not_called()

    def test_ambiguous_dispatch_is_recorded_once_never_retried(self):
        self.change.side_effect = subprocess.TimeoutExpired("private", 1)
        p = self.plan()
        result = self.send(p)
        self.assertEqual(result["result"], "unverified")
        self.assertEqual(result["site"]["status"], "unknown")
        self.assertNotIn("private", str(result))
        self.assertEqual(self.manager._history()[-1]["result"], "unverified")
        with self.assertRaises(site_control.Refused):
            self.send(p)
        self.change.assert_called_once()

    def test_outstanding_change_survives_refresh_restart_and_history_limit(self):
        self.change.side_effect = subprocess.TimeoutExpired("fiction", 1)
        self.send(self.plan())
        self.projects.hosting._refresh(["shop"], self.projects.hosting.revision)
        self.manager = site_control.SiteControl(self.projects)
        rows = self.manager._history()
        self.manager._save(
            rows
            + [dict(rows[0], project="portal", event=f"{i:032x}", result="verified") for i in range(120)]
        )
        self.assertEqual(self.projects.site_status()["sites"]["shop"]["outstanding"], "online")
        with self.assertRaisesRegex(site_control.Refused, "outstanding"):
            self.plan()
        review = self.send(dict(action="resolve", project="shop"))
        payload = dict(action="confirm", ticket=review["ticket"], phrase=review["phrase"])
        self.assertEqual(self.send(payload)["result"], "reconciled")
        self.assertNotIn("outstanding", self.projects.site_status()["sites"]["shop"])
        self.assertEqual(self.manager._history()[-1]["result"], "reconciled")
        self.change.assert_called_once()
        with self.assertRaises(site_control.Refused):
            self.send(payload)
        self.plan()

    def test_crash_after_dispatch_and_resolution_change(self):
        save = self.manager._save

        def fail_final(rows):
            if rows[-1]["result"] == "pending":
                save(rows)
            else:
                raise OSError()

        with (
            patch.object(self.manager, "_save", side_effect=fail_final),
            self.assertRaises(site_control.Refused),
        ):
            self.send(self.plan())
        self.assertEqual(self.manager._history()[0]["result"], "pending")
        review = self.send(dict(action="resolve", project="shop"))
        self.record["deployment"] = "d" * 24
        with self.assertRaises(site_control.Refused):
            self.send(dict(action="confirm", ticket=review["ticket"], phrase=review["phrase"]))
        self.change.assert_called_once()

    def test_verification_retries_only_observations(self):
        self.probe.side_effect = [("offline", "404"), ("unknown", "timeout"), ("online", "200")]
        self.assertEqual(self.send(self.plan())["result"], "verified")
        self.assertEqual(self.probe.call_count, 3)
        self.change.assert_called_once()
        self.probe.side_effect = None
        self.probe.return_value = ("online", "200")
        self.assertEqual(self.send(self.plan("offline"))["result"], "unverified")
        self.assertEqual(self.change.call_count, 2)

    def test_separate_reviews_of_same_state_cannot_replay_after_roundtrip(self):
        older = self.plan()
        original = self.session
        self.session = {}
        self.send(self.plan())
        self.send(self.plan("offline"))
        with self.assertRaisesRegex(site_control.Refused, "Another change"):
            self.send(older, original)
        self.assertEqual(self.approve.call_count, 2)

    def test_status_expiry_and_stale_identity_block_prior_to_approval(self):
        p = self.plan()
        # A previously observed site may expire while the review remains open.
        self.projects.hosting.results["shop"] = ("offline", "404", int(time.time()) - hosting.EXPIRY - 1)
        with self.assertRaisesRegex(site_control.Refused, "expired"):
            self.send(p)
        self.approve.assert_not_called()

    def test_release_during_confirmation_aborts_before_change(self):
        p = self.plan()

        def invalid(*args):
            self.present = False
            return self.record.copy()

        self.inspect.side_effect = invalid
        with self.assertRaisesRegex(site_control.Refused, "expired"):
            self.send(p)
        self.change.assert_not_called()

    def test_prechange_batch_cannot_overwrite_verification(self):
        h = self.projects.hosting
        started = h.revision
        h.record("shop", "online", "200")
        self.probe.side_effect = None
        self.probe.return_value = ("offline", "404")
        h._refresh(["shop", "portal"], started)
        self.assertEqual(h.snapshot(["shop"])["sites"]["shop"]["status"], "online")
        self.assertEqual(h.snapshot(["portal"])["sites"]["portal"]["status"], "offline")


class ProviderTests(unittest.TestCase):
    def setUp(self):
        from tests.connections import install

        install(self)

    def test_docker_fails_closed_for_wrong_service_restart_policy_or_identity(self):
        record = (
            "a" * 64
            + " /sample-stack-api-1 sample-stack api unless-stopped false running 0 false t1 t2 healthy"
        )
        with patch.object(site_services, "docker", return_value=record) as call:
            rows = site_services.observe("database")
            for before, after in [
                (" api ", " caddy "),
                ("unless-stopped", "always"),
                ("false", "true"),
                ("t1", "t3"),
                ("healthy", "unhealthy"),
                ("a" * 64, "b" * 64),
            ]:
                call.return_value = record.replace(before, after)
                with self.assertRaises(ValueError):
                    site_services.operate("database", "offline", rows)
            self.assertTrue(all(c.args[0] == "inspect" for c in call.call_args_list))

    def test_docker_exact_entrypoints_both_directions(self):
        for key, services in site_services.SERVICES.items():
            state = "running"

            def docker(*args, **kwargs):
                nonlocal state
                if args[0] == "inspect":
                    i = next(
                        i for i, (project, svc) in enumerate(services) if args[-1] == f"{project}-{svc}-1"
                    )
                    project, svc = services[i]
                    return (
                        str(i + 1) * 64
                        + f" /{args[-1]} {project} {svc} unless-stopped false {state} 0 false t1 t2 healthy"
                    )
                ids = [str(i + 1) * 64 for i in range(len(services))]
                if state == "running":
                    self.assertEqual(args, ("stop", "--timeout=-1", *reversed(ids)))
                    state = "exited"
                else:
                    self.assertEqual(args, ("start", *ids))
                    state = "running"

            with patch.object(site_services, "docker", side_effect=docker):
                rows = site_services.observe(key)
                stopped = site_services.operate(key, "offline", rows)
                self.assertEqual(site_services.operate(key, "online", stopped), rows)
