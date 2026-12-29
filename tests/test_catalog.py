import base64
import copy
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

from adapters.catalog import (
    CatalogError,
    GhTransport,
    _workflow_summary,
    collect_catalog,
    inventory_project,
    local_pause_findings,
    prepare_issue,
    write_catalog,
)


SHA = "a" * 40
WORKFLOW = b"name: Synthetic\non:\n  workflow_dispatch:\njobs:\n  test:\n    if: false\n"


class Transport:
    def __init__(self):
        self.calls = []
        self.values = {
            "": {
                "id": 12,
                "full_name": "example/sample-web",
                "visibility": "private",
                "default_branch": "main",
                "archived": False,
                "disabled": False,
            },
            "/branches/main": {"name": "main", "protected": False, "commit": {"sha": SHA}},
            "/commits/" + SHA: {"sha": SHA},
            "/actions/workflows?per_page=100": {
                "total_count": 1,
                "workflows": [
                    {"id": 2, "name": "Synthetic", "path": ".github/workflows/test.yml", "state": "active"}
                ],
            },
            "/contents/.github/workflows/test.yml?ref=" + SHA: {
                "encoding": "base64",
                "content": base64.b64encode(WORKFLOW).decode(),
                "size": len(WORKFLOW),
            },
            "/issues?state=open&per_page=100": [
                {"number": 5, "labels": ["test"], "is_pull": False},
                {"number": 6, "labels": [], "is_pull": True},
            ],
            "/issues/5": {
                "number": 5,
                "title": "Private issue",
                "body": "Private instructions $(never)",
                "state": "open",
                "pull_request": None,
            },
        }

    def get(self, project, suffix="", *, jq=None):
        self.calls.append((project, suffix, jq))
        value = self.values[suffix]
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        from tests.connections import install

        install(self)

    def test_inventory_records_pauses_and_never_qualifies(self):
        with tempfile.TemporaryDirectory() as root:
            record = inventory_project("sample", Transport(), siblings=Path(root))
        self.assertTrue(record["inventory_complete"])
        self.assertFalse(record["qualified"])
        self.assertEqual(record["readiness"], "blocked")
        self.assertEqual(record["open_issues"], [{"number": 5, "labels": ["test"]}])
        self.assertEqual(record["workflows"][0]["triggers"], ["workflow_dispatch"])
        self.assertIn("recorded-pauses-require-project-review", record["blockers"])
        self.assertNotIn("Private issue", json.dumps(record))

    def test_unavailable_metadata_is_a_blocker(self):
        transport = Transport()
        transport.values[""] = CatalogError("private error details")
        with tempfile.TemporaryDirectory() as root:
            result = inventory_project("sample", transport, siblings=Path(root))
        self.assertFalse(result["inventory_complete"])
        self.assertIn("github-metadata-unavailable-or-incomplete", result["blockers"])
        self.assertNotIn("private error", json.dumps(result))

    def test_pagination_cannot_silently_truncate(self):
        for key, value in (
            ("/issues?state=open&per_page=100", [{}] * 100),
            ("/actions/workflows?per_page=100", {"total_count": 101, "workflows": []}),
        ):
            transport = Transport()
            transport.values[key] = value
            with tempfile.TemporaryDirectory() as root:
                result = inventory_project("sample", transport, siblings=Path(root))
            self.assertFalse(result["inventory_complete"])

    def test_fixed_get_transport_has_no_shell_or_debug_output(self):
        captured = []

        def execute(command, **kwargs):
            captured.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, stdout=b'{"id":12}', stderr=b"sensitive unused")

        transport = GhTransport(executor=execute)
        self.assertEqual(transport.get("sample"), {"id": 12})
        command, options = captured[0]
        self.assertEqual(
            command[:7],
            ["gh", "api", "--hostname", "github.com", "--method", "GET", "repos/example/sample-web"],
        )
        self.assertFalse(options["shell"])
        self.assertEqual(options["timeout"], 30)
        self.assertNotIn("GH_DEBUG", options["env"])
        for project, suffix in (
            ("unknown", ""),
            ("sample", "/issues/5/comments"),
            ("sample", "/../../user"),
            ("sample", "https://other.invalid"),
        ):
            with self.assertRaises(CatalogError):
                transport.get(project, suffix)

    def test_transport_timeout_and_large_response_fail_closed(self):
        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired("gh", 30)

        with self.assertRaises(CatalogError):
            GhTransport(executor=timeout).get("sample")
        with self.assertRaises(CatalogError):
            GhTransport(
                executor=lambda command, **kwargs: subprocess.CompletedProcess(
                    command, 0, stdout=b"x" * ((2 << 20) + 1), stderr=b""
                )
            ).get("sample")

    def test_cache_is_private_atomic_and_confined(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            catalog = collect_catalog(Transport(), projects=["sample"], siblings=root, now=1000)
            path = write_catalog(catalog, root=root)
            self.assertEqual(path, root / ".local/catalog.json")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(json.loads(path.read_text())["generated_at"], 1000)
            write_catalog(catalog, root=root)
            with self.assertRaises(CatalogError):
                write_catalog(catalog, root / "elsewhere.json", root=root)
            link = root / ".local/linked.json"
            link.symlink_to(root / "outside.json")
            with self.assertRaises(CatalogError):
                write_catalog(catalog, link, root=root)

    def test_local_pause_facts_include_paths_without_source_text(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "database"
            source.mkdir()
            (source / "AGENTS.md").write_text(
                "iOS CI is paused while synthetic checks are prepared.\nPrivate operator fact\nNo secrets, disabled checks or silent fallbacks.\n"
            )
            findings = local_pause_findings("database", siblings=root)
            self.assertEqual(
                findings, [{"path": "AGENTS.md", "line": 1, "category": "documented-ci-pause"}]
            )
            self.assertNotIn("Private operator", json.dumps(findings))

    def test_nested_descriptions_comments_and_unknown_events(self):
        summary = _workflow_summary(
            b"'on':\n  workflow_dispatch: # push\n    inputs:\n      mode:\n        description: push\n"
        )
        self.assertEqual(summary["triggers"], ["workflow_dispatch"])
        self.assertEqual(summary["pause_findings"][0]["category"], "manual-trigger-only")
        for raw in (
            b"on: [push, something_else]",
            b"on: *alias",
            b"on: {push: {}}",
            b"on: push\non: release",
        ):
            self.assertEqual(_workflow_summary(raw)["trigger_inventory"], "unknown")
        self.assertEqual(
            _workflow_summary(b"on:\n  - push\n  - 'release'")["triggers"], ["push", "release"]
        )

    def test_workflow_inventory_is_conservative(self):
        summary = _workflow_summary(b"on: [push, pull_request]\njobs: {}\n")
        self.assertEqual(summary["triggers"], ["pull_request", "push"])
        self.assertEqual(_workflow_summary(b"name: unknown\n")["trigger_inventory"], "unknown")

    def test_selected_issue_snapshot_is_private_and_requires_fresh_base(self):
        policy = {
            "repository": "example/sample-web",
            "repository_id": 12,
            "issues": [5],
            "base_sha": SHA,
            "version": "v1",
            "allowed_paths": ["tests/*"],
        }
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "snapshot.json"
            result = prepare_issue("sample", 5, policy, output, Transport())
            self.assertFalse(result["admitted"])
            self.assertEqual(result["status"], "operator-review-required")
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            self.assertNotIn("Private instructions", json.dumps(result))
            changed = Transport()
            changed.values["/branches/main"]["commit"]["sha"] = "b" * 40
            with self.assertRaises(ValueError):
                prepare_issue("sample", 5, policy, Path(temporary) / "stale.json", changed)
            with self.assertRaises(CatalogError):
                prepare_issue("sample", 6, policy, Path(temporary) / "wrong.json", Transport())


if __name__ == "__main__":
    unittest.main()
