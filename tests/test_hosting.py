"""Public site checks use only fixtures and local temporary inventories."""

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from console import hosting
from console.projects import Projects
from console.server import clean
from tests.test_projects import seed


class SiteChecks(unittest.TestCase):
    def setUp(self):
        from tests.connections import install

        install(self)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "console"
        self.root.mkdir()
        self.projects = Projects(self.root, clean)
        self.sites = self.projects.hosting
        self.sites.enabled = True

    def finish(self):
        deadline = time.monotonic() + 3
        while self.sites.running:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.005)

    def test_https_is_bounded_and_only_matching_titles_are_online(self):
        with patch("console.hosting.subprocess.run") as run:
            for code, title, status in [
                (200, "SHOP · Sample", "online"),
                (200, "Sign in", "unknown"),
                (200, "", "unknown"),
                (302, "Shop", "unknown"),
                (401, "Shop", "unknown"),
                (403, "Shop", "unknown"),
                (404, "Shop", "offline"),
                (410, "Shop", "offline"),
                (429, "Shop", "unknown"),
                (503, "Shop", "offline"),
                (0, "Shop", "unknown"),
            ]:
                run.return_value.stdout = f"<TITLE>{title}</TITLE> private-data\n{code}".encode()
                result = hosting.check("shop")
                self.assertEqual(status, result[0])
                self.assertNotIn("private-data", str(result))
            args = run.call_args.args[0]
            self.assertEqual(args[-1], "https://demo-store.invalid/")
            self.assertEqual(args[1], "-q")
            self.assertNotIn("--location", args)
            self.assertNotIn("--insecure", args)
            self.assertIn("--max-filesize", args)
            self.assertLessEqual(run.call_args.kwargs["timeout"], 10)
            run.return_value.stdout = b"<title>Caf&eacute; workspace</title>\n200"
            self.assertEqual(hosting.check("database")[0], "online")
            for error in [
                subprocess.TimeoutExpired("private", 1),
                OSError("private"),
                subprocess.CalledProcessError(60, "private"),
            ]:
                run.side_effect = error
                status, reason = hosting.check("portal")
                self.assertEqual(status, "unknown")
                self.assertNotIn("private", reason)

    def test_iterable_keys_are_retained_and_duplicate_probes_are_coalesced(self):
        entered, release = threading.Event(), threading.Event()

        def probe(key):
            entered.set()
            release.wait(3)
            return "offline", "HTTP 404"

        with patch("console.hosting.check", side_effect=probe) as check:
            try:
                info = self.sites.snapshot(iter(("shop", "sample-lib", "shop")), start=True)
                self.assertEqual(list(info["sites"]), ["shop", "sample-lib"])
                self.assertEqual(info["sites"]["sample-lib"]["status"], "github")
                self.assertTrue(entered.wait(2))
            finally:
                release.set()
                self.finish()
            check.assert_called_once_with("shop")
        self.assertEqual(self.sites.snapshot(iter(("shop",)))["sites"]["shop"]["status"], "offline")

    def test_github_does_not_infer_host_or_make_a_network_request(self):
        seed(self.root, ("sample-lib", "alpha", "automation", "messages", "beta"))
        with patch("console.hosting.subprocess.run") as run:
            info = self.projects.site_status(start=True)
            self.assertFalse(info["running"])
            self.assertEqual({site["status"] for site in info["sites"].values()}, {"github"})
            self.assertTrue(all("host" not in site for site in info["sites"].values()))
            run.assert_not_called()

    def test_one_batch_scoped_to_inventory_no_blocking_read_or_duplicate(self):
        seed(self.root, ("shop", "sample-lib"))
        entered, release = threading.Event(), threading.Event()

        def probe(key):
            entered.set()
            release.wait(3)
            return "offline", "HTTP 404"

        with patch("console.hosting.check", side_effect=probe) as check:
            try:
                self.assertTrue(self.projects.site_status(start=True)["running"])
                self.assertTrue(entered.wait(2))
                for _ in range(10):
                    self.assertTrue(self.projects.site_status(start=True)["running"])
                pending = self.projects.encode(lambda: self.projects.workspace({}))
                self.assertTrue(json.loads(pending)["hosting"]["running"])
            finally:
                release.set()
                self.finish()
            result = self.projects.site_status(start=True)
            self.assertFalse(result["running"])
            check.assert_called_once_with("shop")
        payload = json.loads(self.projects.encode(lambda: self.projects.workspace({})))
        self.assertEqual(payload["hosting"], result)
        self.assertEqual(result["sites"]["shop"]["status"], "offline")
        self.assertFalse(payload["catalog"]["projects"]["shop"]["qualified"])
        seed(self.root, ("sample-lib",))
        self.assertEqual(list(self.projects.site_status()["sites"]), ["sample-lib"])

    def test_expiry_and_backwards_clock_invalidate_cached_results(self):
        seed(self.root, ("sample",))
        now = int(time.time())
        self.sites.results["sample"] = ("online", "HTTP 200", now)
        for offset, expected in [
            (0, "online"),
            (hosting.EXPIRY - 1, "online"),
            (hosting.EXPIRY, "unknown"),
            (-2, "unknown"),
        ]:
            with patch("time.time", return_value=now + offset):
                raw = self.projects.encode(lambda: self.projects.workspace({}))
                self.assertEqual(json.loads(raw)["hosting"]["sites"]["sample"]["status"], expected)

    def test_no_targets_on_bad_inventory_and_switches_disable_checks(self):
        with patch("console.hosting.subprocess.run") as run:
            self.assertFalse(self.projects.site_status(start=True)["running"])
            seed(self.root, ("portal",))
            for var in ["EDEN_SYNC_ENABLED", "EDEN_HOSTING_ENABLED"]:
                with patch.dict(os.environ, {var: "0"}):
                    info = hosting.Hosting().snapshot(["portal"], start=True)
                    self.assertFalse(info["enabled"])
                    self.assertFalse(info["running"])
                    self.assertEqual(info["sites"]["portal"]["status"], "unknown")
            path = self.root / ".local/catalog.json"
            path.write_text("invalid")
            self.assertEqual(self.projects.site_status(start=True)["sites"], {})
            run.assert_not_called()

    def test_failed_probe_replaces_success_without_affecting_other_sites(self):
        seed(self.root, ("portal", "shop"))
        now = int(time.time())
        self.sites.results["portal"] = ("online", "HTTP 200", now)

        def response(args, **kwargs):
            if "portal." in args[-1]:
                raise OSError("network")
            return subprocess.CompletedProcess(args, 0, b"missing\n404")

        with patch("console.hosting.subprocess.run", side_effect=response):
            self.projects.site_status(start=True)
            self.finish()
        sites = self.projects.site_status()["sites"]
        self.assertEqual(sites["portal"]["status"], "unknown")
        self.assertEqual(sites["shop"]["status"], "offline")
