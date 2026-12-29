"""Private project inventory and memory. No real GitHub or operator records."""

import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from adapters import catalog
from console.projects import Projects, health, read_catalog
from console.server import clean
from orchestration import act
from tests.test_catalog import Transport


class Fixtures(Transport):
    def __init__(self, **_):
        super().__init__()

    def get(self, project, suffix="", *, jq=None):
        data = super().get(project, suffix, jq=jq)
        if suffix == "":
            data.update(full_name=catalog.PROJECTS[project][0])
        return data


def seed(root, projects=("sample", "shop", "portal"), count=0):
    data = catalog.collect_catalog(
        Fixtures(), projects=projects, siblings=root.parent, now=int(time.time()) - 7200
    )
    catalog.write_catalog(data, root=root)
    for i in range(count):
        result = act(
            root,
            dict(
                action="propose-lesson",
                actor="tester",
                repository=catalog.PROJECTS["sample"][0],
                kind="memory",
                text=f"Trial {i} · Café retry",
            ),
        )
        assert result["ok"]
    return data


class ProjectsTests(unittest.TestCase):
    def setUp(self):
        from tests.connections import install

        install(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "console"
        self.root.mkdir()
        self.projects = Projects(self.root, clean)
        self.sync = self.projects.sync
        self.sync.enabled = True
        self.sync.info["state"] = "idle"

    def finish(self):
        start = time.monotonic()
        while self.sync.status()["state"] == "running":
            self.assertLess(time.monotonic() - start, 3)
            time.sleep(0.005)
        return self.sync.status()["state"]

    def test_selective_auto_sync_and_single_flight(self):
        seed(self.root, ("sample",))
        started = threading.Event()
        release = threading.Event()
        transport = Fixtures()

        def collect(*args, **kw):
            started.set()
            release.wait(2)
            return transport

        with patch.object(catalog, "GhTransport", side_effect=collect) as factory:
            self.assertEqual(self.sync.start(automatic=True)["state"], "running")
            self.assertTrue(started.wait(1))
            for _ in range(5):
                self.assertEqual(self.sync.start()["state"], "running")
            release.set()
            self.assertEqual(self.finish(), "current")
            self.sync.start()
            self.assertEqual(factory.call_count, 1)
        self.assertEqual({c[0] for c in transport.calls}, {"sample"})
        self.assertEqual(set(read_catalog(self.root)["projects"]), {"sample"})

    def test_offline_empty_fresh_and_corrupt_inventory(self):
        with patch.object(catalog, "GhTransport", side_effect=AssertionError):
            self.assertEqual(self.sync.start(automatic=True)["state"], "idle")
            data = seed(self.root)
            self.sync.enabled = False
            self.sync.start()
            self.sync.enabled = True
            data["generated_at"] = int(time.time())
            path = catalog.write_catalog(data, root=self.root)
            self.sync.start(automatic=True)
            data["projects"]["shop"]["repository"] = "example/another"
            path.write_text(json.dumps(data))
            self.assertEqual(self.sync.start()["state"], "invalid")
            self.assertEqual(self.projects.workspace({})["catalog"], {})

    def test_partial_refresh_retains_evidence_and_age_and_recovery(self):
        old = seed(self.root)
        original = catalog.inventory_project

        def read(project, *args, **kwargs):
            if project == "shop":
                raise OSError()
            return original(project, Fixtures(), siblings=self.root)

        with patch.object(catalog, "inventory_project", side_effect=read):
            self.sync.start()
            self.assertEqual(self.finish(), "partial")
        views = self.projects.workspace({})["catalog"]["projects"]
        self.assertTrue(views["portal"]["inventory_complete"])
        stale = views["shop"]
        self.assertEqual(stale["workflows"], old["projects"]["shop"]["workflows"])
        self.assertEqual(stale["observed_at"], old["generated_at"])
        self.assertEqual(stale["health"]["score"], 0)
        self.assertIsNone(stale["branch_protected"])
        with patch.object(catalog, "GhTransport", Fixtures):
            self.sync.info["retry_at"] = 0
            self.sync.start()
            self.assertEqual(self.finish(), "current")
        self.assertTrue(read_catalog(self.root)["projects"]["shop"]["inventory_complete"])

    def test_failed_or_superseded_job_does_not_replace_cache(self):
        old = seed(self.root)
        with patch.object(catalog, "inventory_project", side_effect=OSError):
            self.sync.start()
            self.assertEqual(self.finish(), "failed")
        self.assertEqual(read_catalog(self.root), old)
        self.sync.info["retry_at"] = 0
        new = dict(old, projects={"portal": old["projects"]["portal"]})

        def change(**kwargs):
            catalog.write_catalog(new, root=self.root)
            return Fixtures()

        with patch.object(catalog, "GhTransport", side_effect=change):
            self.sync.start()
            self.assertEqual(self.finish(), "failed")
        self.assertEqual(read_catalog(self.root), new)

    def test_repository_identity_change_and_deadline(self):
        seed(self.root, ("portal",))
        transport = Fixtures()
        transport.values[""]["id"] = 2453
        with patch.object(catalog, "GhTransport", return_value=transport):
            self.sync.start()
            self.assertEqual(self.finish(), "failed")
        with self.assertRaises(catalog.CatalogError):
            catalog.GhTransport(executor=lambda *a, **k: self.fail("unexpected read"), deadline=0).get(
                "portal"
            )

    def test_dependency_sources_and_symlinks(self):
        data = seed(self.root)
        flow = b"on: push\njobs:\n  one:\n    uses: example/portal/.github/workflows/ci.yml@main\n"
        data["projects"]["shop"]["workflows"][0].update(catalog._workflow_summary(flow))
        catalog.write_catalog(data, root=self.root)
        for folder in ("sample-web", "portal"):
            path = self.root.parent / folder
            path.mkdir()
            (path / "package.json").write_text(
                json.dumps(
                    {"dependencies": {"shared": "file:../portal", "other": "https://private.invalid/key"}}
                )
            )
        rows = self.projects.workspace({})["catalog"]["projects"]
        self.assertIn(["portal", "Workflow"], rows["shop"]["dependencies"]["outgoing"])
        self.assertIn(["sample", "package.json"], rows["portal"]["dependencies"]["incoming"])
        self.assertIn(["portal", ["other", "shared"]], rows["sample"]["dependencies"]["shared"])
        self.assertNotIn("private.invalid", json.dumps(rows))
        path.rename(self.root.parent / "other")
        path.symlink_to(self.root.parent / "other")
        self.assertIsNone(
            self.projects.workspace({})["catalog"]["projects"]["portal"]["dependencies"]["package_count"]
        )

    def test_recorded_links_persist_and_reject_stale_mutations(self):
        seed(self.root)
        payload = dict(action="add-dependency", source="shop", target="portal", actor="tester", version=0)
        for key in ["unknown", "shop"]:
            self.assertFalse(act(self.root, dict(payload, target=key))["ok"])
        self.assertTrue(act(self.root, payload)["ok"])
        self.assertFalse(act(self.root, payload)["ok"])
        rows = Projects(self.root, clean).workspace({})["catalog"]["projects"]
        self.assertIn(["shop", "Operator"], rows["portal"]["dependencies"]["incoming"])
        payload.update(action="remove-dependency")
        self.assertFalse(act(self.root, payload)["ok"])
        self.assertTrue(act(self.root, dict(payload, version=1))["ok"])
        self.assertFalse(
            self.projects.workspace({})["catalog"]["projects"]["portal"]["dependencies"]["incoming"]
        )

    def test_memory_paging_search_invalidation_and_review(self):
        seed(self.root, count=26)
        q = {"project": ["sample"]}
        page = self.projects.memory(q)
        self.assertEqual(len(page["items"]), 20)
        self.assertEqual(page["total"], 26)
        self.assertEqual(self.projects.memory({"project": ["portal"]})["total"], 0)
        self.assertEqual(len(self.projects.memory(dict(q, offset=["20"]))["items"]), 6)
        self.assertEqual(self.projects.memory(dict(q, q=["CaFÉ 25"]))["total"], 1)
        lesson = page["items"][0]
        self.assertTrue(
            act(
                self.root,
                dict(action="review-lesson", actor="alice", lesson_id=lesson["id"], decision="accept"),
            )["ok"]
        )
        self.assertEqual(self.projects.memory(dict(q, status=["accepted"]))["total"], 1)
        state = self.projects.workspace({})
        self.assertEqual(state["catalog"]["projects"]["sample"]["memory"]["accepted"], 1)
        self.assertNotIn("lessons", state["control"])
        for bad in [
            dict(q, offset=["-1"]),
            dict(q, q=["x" * 161]),
            dict(q, status=["unknown"]),
            dict(q, project=["shop", "portal"]),
        ]:
            with self.assertRaises(ValueError):
                self.projects.memory(bad)
        (self.root / ".local/orchestration.sqlite3").chmod(0o644)
        with self.assertRaises(ValueError):
            self.projects.memory(q)

    def test_score_explains_every_point_without_granting_qualification(self):
        row = seed(self.root)["projects"]["portal"]
        row.update(branch_protected=True, pause_findings=[], blockers=[])
        self.assertEqual(health(row, True)["score"], 100)
        self.assertEqual(health(row, False)["score"], 80)
        self.assertFalse(row["qualified"])
        self.assertEqual(health(dict(row, inventory_complete=False), True)["score"], 0)

    def test_project_response_reused_until_expiry_and_state_changes(self):
        data = seed(self.root, ("sample",))
        now = int(time.time())
        data["generated_at"] = now
        path = catalog.write_catalog(data, root=self.root)

        def build():
            return self.projects.workspace({})

        with patch("time.time", return_value=now):
            first = self.projects.encode(build)
            self.assertIs(first, self.projects.encode(lambda: self.fail("duplicate projection")))
        with patch("time.time", return_value=now + 3600):
            self.assertNotEqual(first, self.projects.encode(build))
        act(
            self.root,
            dict(
                action="propose-lesson",
                actor="tester",
                repository=catalog.PROJECTS["sample"][0],
                kind="memory",
                text="local only",
            ),
        )
        raw = self.projects.encode(build)
        self.assertEqual(json.loads(raw)["catalog"]["projects"]["sample"]["memory"], {"pending": 1})
        self.assertNotIn(b"local only", raw)
        path.chmod(0o644)
        self.assertEqual(json.loads(self.projects.encode(build))["catalog"], {})

    def test_search_across_selected_projects_obeys_subset_and_redacts(self):
        data = seed(self.root, count=1)
        for key in ["portal", "messages"]:
            result = act(
                self.root,
                dict(
                    action="propose-lesson",
                    actor="tester",
                    repository=catalog.PROJECTS[key][0],
                    kind="policy",
                    text="Bearer abcdefghijklmnop",
                ),
                include_snapshot=False,
            )
            self.assertTrue(result["ok"])
            self.assertNotIn("snapshot", result)
        page = self.projects.memory({"project": ["all"]})
        self.assertEqual(page["total"], 2)
        self.assertNotIn("abcdefghijklmnop", json.dumps(page))
        self.assertEqual(self.projects.memory({"project": ["all"], "q": ["portal"]})["total"], 1)
        del data["projects"]["portal"]
        catalog.write_catalog(data, root=self.root)
        self.assertEqual(self.projects.memory({"project": ["all"]})["total"], 1)
        with self.assertRaises(ValueError):
            self.projects.memory({"project": ["portal"]})

    def test_automatic_retry_only_reads_failed_repositories(self):
        data = seed(self.root)
        now = int(time.time())
        data.update(generated_at=now - 310, sync_failed=["portal"])
        data["projects"]["portal"].update(refresh_failed=True, inventory_complete=False)
        catalog.write_catalog(data, root=self.root)
        transport = Fixtures()
        with patch.object(catalog, "GhTransport", return_value=transport):
            self.sync.start(automatic=True)
            self.assertEqual(self.finish(), "current")
        self.assertEqual({key for key, _, _ in transport.calls}, {"portal"})
        self.assertEqual(read_catalog(self.root)["projects"]["sample"]["observed_at"], now - 310)
