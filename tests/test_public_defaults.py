"""Regression checks for a standalone source distribution."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from adapters import catalog, settings
from console import hosting, netlify, projects
from coordinator.runtime import DEFAULT_POLICY
from deploy import sync


class PublicDefaults(unittest.TestCase):
    def test_cli_starts_with_admission_and_publication_off(self):
        from coordinator.__main__ import main

        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {}, clear=True):
            output = io.StringIO()
            args = ["coordinator", "--db", str(Path(work) / "state.sqlite"), "status"]
            with patch("sys.argv", args), redirect_stdout(output):
                self.assertEqual(main(), 0)
            status = json.loads(output.getvalue())
            self.assertTrue(status["read_only"])
            self.assertEqual(status["admission"], "disabled")
            self.assertEqual(status["publication"], "disabled")

    def test_blank_install(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {}, clear=True):
            root = Path(work)
            self.assertEqual(settings.load(root), settings.Bindings())
            self.assertEqual(list(root.iterdir()), [])
            self.assertFalse(
                any(
                    (
                        catalog.PROJECTS,
                        hosting.SITES,
                        netlify.SITE_IDS,
                        settings.SERVICES,
                        settings.REPOSITORIES,
                        sync.COORDINATOR_IP,
                    )
                )
            )
            with patch("subprocess.Popen", side_effect=AssertionError("unexpected external call")):
                with self.assertRaises(sync.SyncError):
                    sync.refresh(root)
                self.assertFalse(hosting.Hosting().enabled)
                self.assertFalse(projects.Projects(root, lambda x: x).sync.enabled)
                with patch.object(netlify, "_login", side_effect=AssertionError("unexpected login")):
                    with self.assertRaises(netlify.Error):
                        netlify.inspect("demo")
            policy = json.loads(DEFAULT_POLICY.read_bytes())
            for key in ("authorized_actors", "issues", "reviewers", "runners"):
                self.assertEqual(policy[key], [])

    def test_private_settings_require_opt_in_and_permissions(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {}, clear=True):
            root = Path(work)
            file = root / ".local/connections.json"
            file.parent.mkdir(mode=0o700)
            file.write_text('{"projects":{"demo":{"repository":"example/demo"}}}')
            file.chmod(0o644)
            self.assertFalse(settings.load(root).projects)
            os.environ["EDEN_CONNECTIONS"] = "1"
            with self.assertRaises(ValueError):
                settings.load(root)
            file.chmod(0o600)
            self.assertEqual(settings.load(root).projects, {"demo": ("example/demo", None)})
            file.write_text('{"projects": {}, "projects": {}}')
            with self.assertRaises(ValueError):
                settings.load(root)
            target = root / "other"
            file.rename(target)
            file.symlink_to(target)
            with self.assertRaises(OSError):
                settings.load(root)

    def test_read_only_site_is_separate_from_controls(self):
        row = dict(
            repository="example/demo", site=dict(host="site.invalid", title="Example", provider="Other")
        )
        result = settings.parse({"projects": {"demo": row}})
        self.assertEqual(result.sites["demo"][1], "site.invalid")
        self.assertFalse(result.repositories)
        for change in (
            dict(folder="../other"),
            dict(repository="owner/../demo"),
            dict(token="ignored"),
            dict(site=dict(row["site"], host="site.invalid/path")),
        ):
            with self.assertRaises(ValueError):
                settings.parse({"projects": {"demo": {**row, **change}}})

    def test_changes_need_reviewed_bindings(self):
        data = {
            "projects": {
                "demo": {
                    "repository": "example/demo",
                    "site": {
                        "provider": "Hostinger VPS",
                        "host": "web.invalid",
                        "title": "Example",
                        "control": {"repository_id": 25, "services": [["example", "web"]]},
                    },
                }
            }
        }
        with self.assertRaises(ValueError):
            settings.parse(data)
        data["coordinator_ip"] = "192.0.2.1"
        result = settings.parse(data)
        self.assertEqual(result.services, {"demo": (("example", "web"),)})
        self.assertEqual(result.repositories, {"demo": 25})
        for ip in ("", "user@host", "192.0.2.1 -oOption"):
            with self.assertRaises(ValueError):
                settings.parse(dict(data, coordinator_ip=ip))


class CoordinatorBindingsTests(unittest.TestCase):
    def test_explicit_account_and_dashboard(self):
        value = settings.parse(
            dict(
                coordinator_ip="192.0.2.1",
                coordinator_user="observer",
                coordinator_dashboard="/srv/app/dashboard.json",
            )
        )
        self.assertEqual(value.coordinator_user, "observer")
        self.assertEqual(value.coordinator_dashboard, "/srv/app/dashboard.json")
        for user in ["root", "", "user@host", "-option", "user; command", "name\n"]:
            with self.subTest(user=user), self.assertRaises(ValueError):
                settings.parse(dict(coordinator_user=user))
        for path in ["relative", "", "/srv/../private", "/srv//file", "/srv/data\n"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                settings.parse(dict(coordinator_dashboard=path))
