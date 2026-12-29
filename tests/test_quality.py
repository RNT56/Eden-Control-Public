"""Source and release checks that require neither the network nor operator state."""

import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]


class QualityContracts(unittest.TestCase):
    def test_release_review_preserves_unknowns_and_omits_external_references(self):
        from benchmarks.release_report import build
        from coordinator.runtime import Coordinator

        run = dict(
            schema="eden.quality/v1",
            revision="d" * 40,
            manifest_sha256="b" * 64,
            dirty=True,
            passed=False,
            mode="integration",
            results=[dict(name="browser", status="failed")],
        )
        with tempfile.TemporaryDirectory() as work:
            database = Path(work) / "state.db"
            c = Coordinator(database)
            c.db.execute("INSERT INTO events(op,at,ref) VALUES('private',10,'fixture-only')")
            c.db.execute(
                "INSERT INTO outbox(op,effect,status,at) VALUES('private','notify','reconcile',20)"
            )
            c.close()
            before = database.read_bytes()
            summary = build(
                run, now=40, database=database, sites=[dict(at=15, result="pending", event="fixture-only")]
            )
            self.assertEqual(summary["coordinator"]["oldest_open_seconds"], 30)
            self.assertEqual(summary["sites"]["oldest_open_seconds"], 25)
            self.assertEqual(summary["failed_checks"], 1)
            self.assertIsNone(summary["alert_delivery"])
            self.assertIsNone(summary["independent_recovery"])
            self.assertNotIn("fixture-only", json.dumps(summary))
            self.assertEqual(database.read_bytes(), before)
            with self.assertRaises(ValueError):
                build(run, now=40, recovery=dict(schema="eden.backup/v2", stored=True))
            with self.assertRaises(ValueError):
                build(run, now=5, database=database)

    def test_pinned_assets(self):
        for path, expected in {
            "console/static/three.module.js": "76dea8151bc9352aef3528b4262e249b2604f62543828328db978d060d61a495",
            "console/static/RoundedBoxGeometry.js": "51b16ddfe4139c15eddf219a44d1e1fc05335e5b155493beee2502bdc4071447",
            "console/static/three.LICENSE": "852e0e8699169bf9f6fdc6bda3e682d078dcbc738b5d33e74df594721bff271d",
            "verifier/records.py": "40540c7d450fec849e09b03b75828dc1bd71ab0ef2ad362807d225b8adfe3331",
        }.items():
            self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), expected, path)

        helper = (ROOT / "console/static/RoundedBoxGeometry.js").read_bytes()
        original = helper.replace(b"from './three.module.js';", b"from 'three';")
        self.assertEqual(
            hashlib.sha256(original).hexdigest(),
            "d20aeaf7077c459a8d952d215738d7b44fba028440bb862d84b622a34f0c80bb",
        )

    def test_documentation_targets_and_manifests(self):
        for path in [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]:
            text = re.sub(r"```.*?```", "", path.read_text(), flags=re.S)
            for url in re.findall(r"\]\(([^ )]+)\)", text):
                if url.startswith(("#", "https://", "http://", "mailto:")):
                    continue
                target = path.parent / unquote(url.partition("#")[0])
                self.assertTrue(target.exists(), f"{path.name} references missing {url}")
        for folder in ("pilot", "policies", "policies/legal"):
            for path in (ROOT / folder).glob("*.json"):
                self.assertIsInstance(json.loads(path.read_text()), (list, dict))

    def test_coordinator_image_file_allowlist_is_self_contained(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            for line in (ROOT / "deploy/Dockerfile").read_text().splitlines():
                if not line.startswith("COPY "):
                    continue
                parts = line.split()
                for path in parts[1:-1]:
                    if path.startswith("--"):
                        continue
                    target = folder / parts[-1].removeprefix("/app/") / Path(path).name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(ROOT / path, target)
            # -S removes third-party packages. Only the files shipped in the CLI image are importable.
            command = [
                sys.executable,
                "-S",
                "-m",
                "coordinator",
                "--db",
                str(folder / "fixture.db"),
                "status",
            ]
            result = subprocess.run(
                command, cwd=folder, env={"EDEN_READ_ONLY": "1"}, capture_output=True, timeout=10
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            response = json.loads(result.stdout)
            self.assertEqual(response["publication"], "disabled")
            self.assertEqual(response["admission"], "disabled")
            from quality import IMAGE_SMOKE

            script = IMAGE_SMOKE.replace("/tmp/eden.db", str(folder / "eden.db"))
            subprocess.run([sys.executable, "-S", "-c", script], cwd=folder, check=True, timeout=10)
