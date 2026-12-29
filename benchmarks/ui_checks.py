"""Run repository browser checks on disposable fixtures, without an operator console.

Run from the root of a trusted Eden checkout. Requires the pinned Playwright package and Chromium.
No connection profiles, operator records, or evidence from the checkout are read or modified.
"""

import argparse
import json
from contextlib import ExitStack
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch


def copy_source(root):
    packages = (
        "adapters",
        "console",
        "coordinator",
        "deploy",
        "orchestration",
        "pilot",
        "tests",
        "verifier",
        "worker",
    )
    paths = [
        Path(p)
        for p in (
            "coordinator/schema.sql",
            "policies/example.json",
            "pilot/example.patch",
            "docs/response.md",
            "receiver/testdata/observations.json",
        )
    ]
    for package in packages:
        paths.extend(Path(package).glob("*.py"))
    paths.extend(Path("console/static").glob("*"))
    paths.extend(Path("console").glob("*-check.cjs"))
    for source in paths:
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"Expected a regular source file at {source}")
        dest = root / source
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)


def observation_views(root, now):
    """Render the native receiver corpus through the real host projection at the browser clock."""
    from deploy import servers

    rows = []
    for case in json.loads((root / "receiver/testdata/observations.json").read_bytes()):
        sample = case["snapshot"]
        try:
            snap = servers._validate_observation(sample, offline=True, current_time=case["now"])
        except ValueError:
            assert case["health"] == "invalid"
            continue
        profile = dict(kind="paired", id=case["name"], label=case["name"], include_labels=False)
        host = servers.host_view(profile, snap, None, [], {"status": "live"}, now=case["now"])
        assert case["health"] == host["health"]
        delta = now - case["now"]
        host["at"] += delta
        for reading in host.get("samples", []):
            reading["at"] += delta
        rows.append(dict(host=host, expected=case["health"]))
    (root / ".local/observation-views.json").write_text(json.dumps(rows, allow_nan=False))


def fixtures(root, *, empty_evidence=False):
    from console import server
    from deploy import servers, sync
    from tests.test_sync import dashboard, OptionalFleetSyncTests

    if Path(server.__file__).resolve().parents[1] != root:
        raise RuntimeError("The test console must run from the temporary project")
    at = int(time.time())
    host = dashboard(at)
    host["started_at"] = at - 576 * 300
    host["samples"] = [dict(host["samples"][-1], at=at - n * 300) for n in range(576, -1, -1)]
    host["canary"].update(count=577, elapsed=576 * 300)
    host["fleet"] = OptionalFleetSyncTests().fleet(at)
    servers.write_record(root / ".local/coordinator/live.json", sync.validate(host, at))
    observation_views(root, at)
    if empty_evidence:
        return
    from tests.console_fixtures import make_trial

    make_trial(root, "1" * 32, at)
    make_trial(root, "2" * 32, at)
    assert server.Evidence(root).state()["integrity"]["verified"]


def run(root, playwright, suites, empty_evidence):
    sys.path.insert(0, str(root))
    fixtures(root, empty_evidence=empty_evidence)
    from console import server

    failures = 0
    with ExitStack() as cleanup:
        console = cleanup.enter_context(server.ConsoleServer(root, port=0))
        ctl = cleanup.enter_context(server.OperatorSocket(console))
        # The view check expects the server menu. Only its displayed availability is simulated.
        # No sync loop runs, mutating setup is disabled and no provider is registered.
        cleanup.enter_context(
            patch.object(
                server,
                "capabilities",
                return_value={"vendor": None, "pairing": False, "hostinger": False, "enabled": True},
            )
        )
        for service in (console, ctl):
            threading.Thread(target=service.serve_forever, daemon=True).start()
            cleanup.callback(service.shutdown)
        for test in suites:
            print(f"Running {test} with synthetic records", flush=True)
            if test == "projects":
                from tests.test_projects import Fixtures, seed
                from adapters import catalog

                from tests.connections import fixtures as connections

                cleanup.enter_context(connections())
                seed(root, ("sample", "shop", "portal", "sample-lib"), count=42)
                console.projects.hosting.enabled = True
                from console import site_control

                simulated = {
                    "shop": ("offline", "HTTP 404 · Homepage unavailable"),
                    "portal": ("unknown", "Project title unverified"),
                    "sample": ("online", "HTTP 200 · Project title verified"),
                }

                def inspect_site(project, key):
                    assert project == root and key == "shop"
                    return dict(status=simulated[key][0], id="fictional", deployment="a" * 24)

                changes = []

                def change_site(project, key, target, binding):
                    assert project == root and key == "shop" and binding["id"] == "fictional"
                    simulated[key] = (target, "Synthetic " + target)
                    changes.append(target)
                    if len(changes) == 3:
                        raise TimeoutError("simulated loss of the provider acknowledgement")

                cleanup.enter_context(patch("console.hosting.check", side_effect=simulated.__getitem__))
                cleanup.enter_context(patch.dict(site_control.REPOSITORIES, shop=12))
                cleanup.enter_context(patch("console.site_provider.inspect", side_effect=inspect_site))
                cleanup.enter_context(patch("console.site_provider.change", side_effect=change_site))
                cleanup.enter_context(patch("console.touch.status", return_value="paired"))
                cleanup.enter_context(patch("console.touch.authorize"))
                cleanup.enter_context(patch.object(catalog, "GhTransport", Fixtures))
                console.projects.sync.enabled = True
                console.projects.sync.info["state"] = "idle"
            timeout = 900 if test == "endurance" else 220
            try:
                result = subprocess.run(
                    ["node", f"console/{test}-check.cjs", str(playwright)],
                    cwd=root,
                    env=dict(os.environ, EDEN_FIXTURE_EVIDENCE="empty" if empty_evidence else "present"),
                    capture_output=True,
                    timeout=timeout,
                )
            except subprocess.TimeoutExpired:
                print(f"{test} timed out after {timeout} seconds", flush=True)
                failures += 1
                continue
            info = (result.stdout + result.stderr).decode(errors="replace")
            print(re.sub(r"#token=[A-Za-z0-9_-]+", "[private]", info).strip(), flush=True)
            failures += int(result.returncode != 0)
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--playwright", type=Path, default=Path("pilot/node_modules/playwright"))
    suites = ("browser", "view", "setup", "threats", "projects", "keyboard")
    optional = ("endurance",) if Path("console/endurance-check.cjs").is_file() else ()
    parser.add_argument("--suite", choices=suites + optional, action="append")
    parser.add_argument("--empty-evidence", action="store_true")
    args = parser.parse_args()
    playwright = args.playwright.resolve(strict=True)
    os.umask(0o077)
    os.environ.pop("EDEN_CONNECTIONS", None)
    os.environ["EDEN_SYNC_ENABLED"] = "0"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    with tempfile.TemporaryDirectory(prefix="eden-ui-", dir="/tmp") as name:
        project = Path(name).resolve()
        copy_source(project)
        sys.exit(run(project, playwright, args.suite or suites, args.empty_evidence))
