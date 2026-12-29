import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

from worker import (
    CommandRegistry,
    DisposableWorkspace,
    IsolationUnavailable,
    PolicyError,
    executable_digest,
    run_isolated,
    run_profile,
)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.work = self.root / "workspace"
        self.work.mkdir()
        self.python = str(Path(sys.executable).resolve())

    def tearDown(self):
        self.temporary.cleanup()

    def registry(self, code, **changes):
        profile = {
            "argv": [self.python, "-I", "-c", code],
            "cwd": ".",
            "tool_version": sys.version.split()[0],
            "executable_sha256": executable_digest(self.python),
            "timeout_seconds": 3,
            "max_output_bytes": 4096,
            "network": "trusted-fixture",
            "capabilities": [],
            "environment": {},
        }
        profile.update(changes)
        data = {"schema": "eden.commands/v1", "version": "fixture-v1", "profiles": {"fixture": profile}}
        content = json.dumps(data).encode()
        path = self.root / "registry.json"
        path.write_bytes(content)
        return CommandRegistry.load(path, hashlib.sha256(content).hexdigest())

    def run_fixture(self, registry, **kwargs):
        return run_profile(registry, "fixture", self.work, trusted_fixture=True, **kwargs)

    def test_scrubs_parent_secrets_and_uses_unique_home(self):
        os.environ["EDEN_TEST_SECRET"] = "fictional-sentinel"
        try:
            result = self.run_fixture(self.registry("import os,json; print(json.dumps(dict(os.environ)))"))
        finally:
            del os.environ["EDEN_TEST_SECRET"]
        env = json.loads(result["output"])
        self.assertNotIn("EDEN_TEST_SECRET", env)
        self.assertNotIn("SSH_AUTH_SOCK", env)
        self.assertFalse(Path(env["HOME"]).exists())
        self.assertEqual("pass", result["result"])
        self.assertEqual("confirmed", result["cleanup"], result)

    def test_fixed_argv_has_no_issue_interpolation_or_shell(self):
        marker = self.work / "owned"
        literal = "$(touch owned); `touch owned`"
        registry = self.registry("import sys; print(sys.argv[1])")
        profile = registry._data["profiles"]["fixture"]
        profile["argv"].append(literal)
        result = self.run_fixture(registry)
        self.assertEqual(literal, result["output"].strip())
        self.assertFalse(marker.exists())

    def test_unknown_profile_and_tampered_pin_deny(self):
        registry = self.registry("pass")
        with self.assertRaises(PolicyError):
            run_profile(registry, "issue-supplied-command", self.work, trusted_fixture=True)
        registry._data["profiles"]["fixture"]["executable_sha256"] = "0" * 64
        with self.assertRaises(PolicyError):
            self.run_fixture(registry)
        with self.assertRaises(PolicyError):
            CommandRegistry.load(self.root / "registry.json", "0" * 64)

    def test_untrusted_or_unenforceable_network_denied(self):
        registry = self.registry("raise Exception('must not run')")
        with self.assertRaises(IsolationUnavailable):
            run_profile(registry, "fixture", self.work)
        with self.assertRaises(IsolationUnavailable):
            run_isolated(registry, "fixture", self.work)
        with self.assertRaises(IsolationUnavailable):
            self.run_fixture(self.registry("pass", network="denied"))
        with self.assertRaises(IsolationUnavailable):
            self.run_fixture(registry, granted_capabilities=["network"])

    def test_symlink_cwd_escape_denied(self):
        (self.work / "escape").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(PolicyError):
            self.run_fixture(self.registry("pass", cwd="escape"))

    def test_nonzero_and_output_budget_fail(self):
        failed = self.run_fixture(self.registry("raise SystemExit(7)"))
        self.assertEqual(7, failed["exit_code"])
        self.assertEqual("fail", failed["result"])
        result = self.run_fixture(self.registry("print('x' * 10000)", max_output_bytes=100))
        self.assertEqual("output-budget", result["reason"])
        self.assertEqual(100, len(result["output"]))
        self.assertEqual("fail", result["result"])

    def test_timeout_and_cancel_remove_process_group(self):
        code = "import os,time; print(os.getpid(), flush=True); time.sleep(20)"
        result = self.run_fixture(self.registry(code, timeout_seconds=1.5))
        self.assertEqual("timeout", result["reason"])
        self.assertEqual("confirmed", result["cleanup"], result)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(result["output"].strip()), 0)
        cancel = threading.Event()
        timer = threading.Timer(1.5, cancel.set)
        timer.start()
        try:
            result = self.run_fixture(self.registry(code), cancel_event=cancel)
        finally:
            timer.join()
        self.assertEqual("cancelled", result["reason"])
        self.assertEqual("confirmed", result["cleanup"], result)

    def test_repeated_profiles_have_independent_run_ids(self):
        registry = self.registry("print('ok')")
        first = self.run_fixture(registry)
        second = self.run_fixture(registry)
        self.assertNotEqual(first["run_id"], second["run_id"])

    def test_timeout_removes_a_running_listener(self):
        code = "import socket,time; s=socket.socket(); s.bind(('127.0.0.1',0)); s.listen(); print(s.getsockname()[1],flush=True); time.sleep(20)"
        result = self.run_fixture(self.registry(code, timeout_seconds=1.5))
        self.assertEqual("timeout", result["reason"])
        self.assertEqual("confirmed", result["cleanup"], result)
        import socket

        with socket.socket() as connection:
            connection.settimeout(0.3)
            self.assertNotEqual(0, connection.connect_ex(("127.0.0.1", int(result["output"].strip()))))

    def test_archive_has_no_git_metadata_and_cleanup(self):
        repo = self.root / "repository"
        repo.mkdir()
        environment = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.root),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        }

        def git(*args):
            return (
                subprocess.check_output(
                    ["/usr/bin/git", "-C", str(repo), *args], env=environment, stderr=subprocess.DEVNULL
                )
                .decode()
                .strip()
            )

        git("init")
        (repo / "fixture.txt").write_text("synthetic\n")
        git("add", "fixture.txt")
        git(
            "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "fixture"
        )
        base = git("rev-parse", "HEAD")
        with DisposableWorkspace.from_git(repo, base, root=self.root) as workspace:
            self.assertEqual("synthetic\n", (workspace.path / "fixture.txt").read_text())
            self.assertFalse((workspace.path / ".git").exists())
            path = workspace.path
        self.assertTrue(workspace.cleanup_confirmed)
        self.assertFalse(path.exists())
        (repo / "link").symlink_to("/etc/passwd")
        git("add", "link")
        git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-m",
            "link fixture",
        )
        with self.assertRaises(PolicyError):
            DisposableWorkspace.from_git(repo, git("rev-parse", "HEAD"), root=self.root)
        self.assertEqual([], list(self.root.glob("eden-attempt-*")))

    def test_vm_teardown_runs_on_failure_and_result_bound_to_registry(self):
        registry = self.registry("pass", network="denied")

        class Backend:
            qualified = True
            capabilities = frozenset(
                {
                    "disposable-vm",
                    "no-host-mounts",
                    "no-agent",
                    "no-production-routes",
                    "bounded-resources",
                    "network-denied",
                }
            )
            torn_down = False

            def execute(inner, **kwargs):
                raise RuntimeError("guest failure")

            def teardown(inner):
                inner.torn_down = True
                return {"cleanup": "confirmed", "remaining_resources": []}

        backend = Backend()
        with self.assertRaises(RuntimeError):
            run_isolated(registry, "fixture", self.work, backend=backend)
        self.assertTrue(backend.torn_down)


if __name__ == "__main__":
    unittest.main()
