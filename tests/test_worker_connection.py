import base64
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

from worker import CommandRegistry, IsolationUnavailable, PolicyError, executable_digest, run_isolated
from worker.connection import (
    ConnectionSpec,
    RemoteVMBackend,
    SSHTransport,
    canonical,
    capabilities,
    rehearse_offline,
    source_archive,
)
from worker.guest_runner import extract_source
from worker.provisioning import render_launchers
from worker.supervisor import LibvirtDriver, Supervisor, SupervisorConfig, reap_expired


def sha(data):
    return hashlib.sha256(data).hexdigest()


class WorkerConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        (self.workspace / "fixture.txt").write_text("synthetic fixture\n")
        self.python = str(Path(sys.executable).resolve())
        self.profile = {
            "argv": [self.python, "-I", "-c", "print('synthetic fixture')"],
            "cwd": ".",
            "tool_version": sys.version.split()[0],
            "executable_sha256": executable_digest(self.python),
            "timeout_seconds": 10,
            "max_output_bytes": 4096,
            "network": "denied",
            "capabilities": [],
            "environment": {},
        }
        self.registry_path = self.root / "registry.json"
        data = canonical(
            {"schema": "eden.commands/v1", "version": "fixture-v1", "profiles": {"fixture": self.profile}}
        )
        self.registry_path.write_bytes(data)
        self.registry = CommandRegistry.load(self.registry_path, sha(data))
        self.binding = {
            "project": "fixture",
            "task": "fictional-task",
            "attempt": "a" * 32,
            "run": "b" * 32,
            "base": "c" * 40,
            "candidate": "d" * 40,
            "policy_digest": "e" * 64,
        }
        self.hosts = self.root / "dedicated_known_hosts"
        self.hosts.write_text(
            "worker.example.invalid ssh-ed25519 " + base64.b64encode(b"fictional-key" * 8).decode() + "\n"
        )
        self.identity = self.root / "dedicated_identity"
        self.identity.write_text("fictional identity, never used for a real connection\n")
        self.identity.chmod(0o600)
        self.evidence = self.root / "independent-evidence.json"
        self.evidence.write_text('{"fixture":"operator qualification structure only"}\n')
        self.qualification = {
            "schema": "eden.worker-qualification/v1",
            "mode": "external-vm",
            "decision": "accept",
            "connection_id": "dedicated-fixture",
            "supervisor_digest": "1" * 64,
            "supervisor_config_digest": "4" * 64,
            "image_digest": "2" * 64,
            "guest_runner_digest": "3" * 64,
            "created": time.time() - 10,
            "expires": time.time() + 3600,
            "operator": "fictional-independent-operator",
            "checks": {
                name: True
                for name in (
                    "dedicated-external-host",
                    "unprivileged-supervisor",
                    "positive",
                    "negative-control",
                    "wrong-revision",
                    "timeout",
                    "cancellation",
                    "network-denied",
                    "no-host-mounts",
                    "no-agent",
                    "teardown",
                    "lost-connection-recovery",
                )
            },
            "evidence": [{"path": str(self.evidence), "sha256": executable_digest(self.evidence)}],
        }
        self.qualification_path = self.root / "qualification.json"
        self.connection_path = self.root / "connection.json"
        self.connection = {
            "schema": "eden.worker-connection/v1",
            "enabled": True,
            "synthetic_only": True,
            "driver": "libvirt-qemu-guest-agent-v1",
            "host": "worker.example.invalid",
            "user": "eden-worker",
            "port": 22,
            "ssh": "/usr/bin/ssh",
            "ssh_sha256": executable_digest("/usr/bin/ssh"),
            "known_hosts": str(self.hosts),
            "known_hosts_sha256": executable_digest(self.hosts),
            "identity": str(self.identity),
            "qualification_file": str(self.qualification_path),
            "qualification_sha256": "0" * 64,
            "connection_id": "dedicated-fixture",
            "supervisor_digest": "1" * 64,
            "supervisor_config_digest": "4" * 64,
            "image_digest": "2" * 64,
            "guest_runner_digest": "3" * 64,
            "limits": {"memory_mib": 1024, "vcpus": 1, "disk_mib": 2048},
        }

    def tearDown(self):
        self.temporary.cleanup()

    def spec(self):
        self.qualification_path.write_bytes(canonical(self.qualification))
        self.connection["qualification_sha256"] = executable_digest(self.qualification_path)
        self.connection_path.write_bytes(canonical(self.connection))
        return ConnectionSpec.load(self.connection_path, executable_digest(self.connection_path))

    def fake_transport(self, *, change=None, fail=False, bad_cleanup=False):
        owner = self

        class FixtureTransport:
            requests = []

            def request(inner, request, timeout):
                inner.requests.append(request)
                if fail and request["operation"] == "run":
                    raise TimeoutError("fictional lost connection")
                response = {
                    key: request[key]
                    for key in (
                        "schema",
                        "operation",
                        "job",
                        "nonce",
                        "connection_id",
                        "supervisor_digest",
                        "supervisor_config_digest",
                    )
                }
                if request["operation"] == "run":
                    # A trusted static result fixture, never execution of request code.
                    text = "synthetic fixture\n"
                    response["result"] = {
                        "binding": owner.binding,
                        "source_sha256": request["source_sha256"],
                        "profile": "fixture",
                        "registry_digest": owner.registry.digest,
                        "image_digest": "2" * 64,
                        "guest_runner_digest": "3" * 64,
                        "output": text,
                        "output_sha256": sha(text.encode()),
                        "exit_code": 0,
                        "reason": "completed",
                        "result": "pass",
                        "boundary": "external-libvirt-vm",
                    }
                    if change:
                        change(response)
                response["cleanup"] = {
                    "job": request["job"],
                    "cleanup": "failed" if bad_cleanup else "confirmed",
                    "remaining_resources": ["fictional-orphan"] if bad_cleanup else [],
                }
                return response

        return FixtureTransport()

    def test_metadata_never_contacts_an_endpoint(self):
        with patch.object(SSHTransport, "request", side_effect=AssertionError("must not connect")):
            self.assertFalse(capabilities()["external_vm_available"])
            self.assertFalse(capabilities()["automatic_dispatch"])
            spec = self.spec()
            self.assertEqual("dedicated-fixture", spec.value["connection_id"])

    def test_offline_expired_wrong_pin_and_missing_evidence_block(self):
        self.qualification["mode"] = "offline-fixture"
        with self.assertRaises(IsolationUnavailable):
            self.spec()
        self.qualification["mode"] = "external-vm"
        self.qualification["expires"] = time.time() - 1
        with self.assertRaises(IsolationUnavailable):
            self.spec()
        self.qualification["expires"] = time.time() + 3600
        self.qualification["checks"]["dedicated-external-host"] = False
        with self.assertRaises(IsolationUnavailable):
            self.spec()
        self.qualification["checks"]["dedicated-external-host"] = True
        self.evidence.write_text("changed evidence")
        with self.assertRaises(PolicyError):
            self.spec()

    def test_dedicated_identity_and_exact_host_pin_required(self):
        self.connection["user"] = "root"
        with self.assertRaises(PolicyError):
            self.spec()
        self.connection["user"] = "eden-worker"
        self.hosts.write_text("*.example.invalid ssh-ed25519 " + base64.b64encode(b"x" * 64).decode())
        self.connection["known_hosts_sha256"] = executable_digest(self.hosts)
        with self.assertRaises(PolicyError):
            self.spec()
        self.hosts.write_text("worker.example.invalid ssh-ed25519 " + base64.b64encode(b"x" * 64).decode())
        self.connection["known_hosts_sha256"] = executable_digest(self.hosts)
        self.identity.chmod(0o644)
        with self.assertRaises(PolicyError):
            self.spec()

    def test_source_export_is_deterministic_and_rejects_host_material(self):
        first = source_archive(self.workspace)
        os.utime(self.workspace / "fixture.txt", (10, 10))
        self.assertEqual(first, source_archive(self.workspace))
        (self.workspace / ".env").write_text("fictional secret")
        with self.assertRaises(PolicyError):
            source_archive(self.workspace)
        (self.workspace / ".env").unlink()
        (self.workspace / "link").symlink_to(self.evidence)
        with self.assertRaises(PolicyError):
            source_archive(self.workspace)

    def test_remote_protocol_is_bound_to_attempt_and_cleanup(self):
        transport = self.fake_transport()
        backend = RemoteVMBackend(
            self.spec(),
            self.binding,
            source_digest=sha(source_archive(self.workspace)),
            transport=transport,
        )
        result = run_isolated(self.registry, "fixture", self.workspace, backend=backend)
        self.assertEqual("pass", result["result"])
        self.assertEqual("confirmed", result["cleanup"])
        self.assertEqual(["run", "cleanup"], [v["operation"] for v in transport.requests])
        with self.assertRaises(PolicyError):
            backend.execute(
                profile_id="fixture",
                registry_digest=self.registry.digest,
                profile=self.profile,
                workspace=self.workspace,
                timeout_seconds=10,
            )

    def test_wrong_nonce_and_wrong_revision_are_rejected_after_cleanup(self):
        for change in (
            lambda response: response.update(nonce="f" * 32),
            lambda response: response["result"].update(binding={**self.binding, "candidate": "0" * 40}),
        ):
            transport = self.fake_transport(change=change)
            backend = RemoteVMBackend(
                self.spec(),
                self.binding,
                source_digest=sha(source_archive(self.workspace)),
                transport=transport,
            )
            with self.assertRaises(PolicyError):
                run_isolated(self.registry, "fixture", self.workspace, backend=backend)
            self.assertEqual("cleanup", transport.requests[-1]["operation"])

    def test_lost_connection_reconciles_cleanup_without_resubmission(self):
        transport = self.fake_transport(fail=True)
        backend = RemoteVMBackend(
            self.spec(),
            self.binding,
            source_digest=sha(source_archive(self.workspace)),
            transport=transport,
        )
        with self.assertRaises(TimeoutError):
            run_isolated(self.registry, "fixture", self.workspace, backend=backend)
        self.assertEqual(["run", "cleanup"], [v["operation"] for v in transport.requests])
        with self.assertRaises(PolicyError):
            backend.execute(
                profile_id="fixture",
                registry_digest=self.registry.digest,
                profile=self.profile,
                workspace=self.workspace,
                timeout_seconds=10,
            )

    def test_candidate_export_change_blocks_dispatch(self):
        transport = self.fake_transport()
        backend = RemoteVMBackend(
            self.spec(),
            self.binding,
            source_digest=sha(source_archive(self.workspace)),
            transport=transport,
        )
        (self.workspace / "fixture.txt").write_text("changed candidate contents\n")
        with self.assertRaises(PolicyError):
            run_isolated(self.registry, "fixture", self.workspace, backend=backend)
        self.assertEqual(["cleanup"], [request["operation"] for request in transport.requests])

    def test_expired_qualification_object_cannot_start_a_job(self):
        spec = self.spec()
        transport = self.fake_transport()
        backend = RemoteVMBackend(
            spec, self.binding, source_digest=sha(source_archive(self.workspace)), transport=transport
        )
        with patch("worker.connection.time.time", return_value=spec.qualification["expires"] + 1):
            with self.assertRaises(IsolationUnavailable):
                run_isolated(self.registry, "fixture", self.workspace, backend=backend)
        self.assertEqual(["cleanup"], [request["operation"] for request in transport.requests])

    def test_orphan_blocks_an_otherwise_successful_guest_result(self):
        backend = RemoteVMBackend(
            self.spec(),
            self.binding,
            source_digest=sha(source_archive(self.workspace)),
            transport=self.fake_transport(bad_cleanup=True),
        )
        with self.assertRaises(IsolationUnavailable):
            run_isolated(self.registry, "fixture", self.workspace, backend=backend)

    def test_guest_output_digest_and_nonzero_semantics_are_enforced(self):
        changes = [
            lambda response: response["result"].update(output_sha256="0" * 64),
            lambda response: response["result"].update(exit_code=1, result="pass"),
        ]
        for change in changes:
            backend = RemoteVMBackend(
                self.spec(),
                self.binding,
                source_digest=sha(source_archive(self.workspace)),
                transport=self.fake_transport(change=change),
            )
            with self.assertRaises(PolicyError):
                run_isolated(self.registry, "fixture", self.workspace, backend=backend)

    def test_ssh_uses_fixed_remote_command_no_forwarding_or_inherited_env(self):
        spec = self.spec()
        captured = {}

        class Process:
            returncode = 0

            def __init__(inner, argv, **kwargs):
                captured.update(argv=argv, **kwargs)
                kwargs["stdout"].write(b'{"fixture": true}')

            def poll(inner):
                return 0

            def wait(inner, timeout):
                return 0

        with patch("worker.connection.subprocess.Popen", Process):
            self.assertEqual({"fixture": True}, SSHTransport(spec).request({"operation": "fixture"}, 1))
        self.assertEqual("/usr/local/libexec/eden-worker-supervisor", captured["argv"][-1])
        self.assertIn("ForwardAgent=no", captured["argv"])
        self.assertIn("ClearAllForwardings=yes", captured["argv"])
        self.assertIn("StrictHostKeyChecking=yes", captured["argv"])
        self.assertFalse(captured["shell"])
        self.assertNotIn("SSH_AUTH_SOCK", captured["env"])

    def test_libvirt_xml_contains_only_owned_disk_and_guest_agent(self):
        config = SupervisorConfig(
            {
                "state_root": str(self.root),
                "qemu_system": "/usr/bin/qemu-system-x86_64",
                "limits": {"memory_mib": 1024, "vcpus": 1, "disk_mib": 2048},
            }
        )
        driver = LibvirtDriver(config, "a" * 32)
        import xml.etree.ElementTree as ET

        xml = ET.fromstring(driver.domain_xml())
        self.assertEqual("eden-" + "a" * 32, xml.findtext("name"))
        for forbidden in ("interface", "filesystem", "hostdev", "graphics", "console"):
            self.assertIsNone(xml.find("devices/" + forbidden))
        self.assertEqual("1024", xml.findtext("memory"))
        self.assertTrue(xml.find("devices/disk/source").attrib["file"].startswith(str(driver.resources)))
        driver.validate_live_xml(driver.domain_xml())
        ET.SubElement(xml.find("devices"), "interface", type="network")
        with self.assertRaises(IsolationUnavailable):
            driver.validate_live_xml(ET.tostring(xml))

    def test_cancelled_lifecycle_cannot_recreate_vm(self):
        config = SupervisorConfig({"state_root": str(self.root)})
        driver = LibvirtDriver(config, "f" * 32)
        with (
            patch.object(driver, "domains", return_value=[]),
            patch.object(driver, "_cmd", side_effect=AssertionError("must not create")),
        ):
            self.assertEqual("confirmed", driver.cleanup()["cleanup"])
            with self.assertRaises(IsolationUnavailable):
                driver.provision()

    def test_marker_write_failures_preserve_exclusive_identity(self):
        from worker.supervisor import _publish

        marker = self.root / "started.json"
        record = {"started": 1, "deadline": 2}
        for name in ["fsync", "link"]:
            with (
                self.subTest(name=name),
                patch("worker.supervisor.os." + name, side_effect=OSError()),
                self.assertRaises(OSError),
            ):
                _publish(marker, record)
            self.assertFalse(marker.exists())
            self.assertFalse(list(self.root.glob(".writing-*")))
        # Directory sync can fail after publication. The complete marker still blocks replay.
        with patch("worker.supervisor.os.fsync", side_effect=[None, OSError()]), self.assertRaises(OSError):
            _publish(marker, record)
        with self.assertRaises(FileExistsError):
            _publish(marker, dict(record, deadline=3))
        self.assertEqual(json.loads(marker.read_bytes()), record)
        with patch("worker.supervisor.os.replace", side_effect=OSError()), self.assertRaises(OSError):
            _publish(marker, dict(record, deadline=4), replace=True)
        self.assertEqual(json.loads(marker.read_bytes()), record)

    def test_external_launch_files_use_fixed_protected_config(self):
        files = render_launchers("a" * 64)
        self.assertIn("/etc/eden-worker/config.json", files["eden-worker-supervisor"])
        self.assertIn("OnUnitActiveSec=30s", files["eden-worker-reaper.timer"])
        self.assertNotIn("SSH_ORIGINAL_COMMAND", files["eden-worker-supervisor"])
        with self.assertRaises(PolicyError):
            render_launchers("issue text or shell command")

    def supervisor_fixture(self, *, fail=False):
        owner = self
        state = self.root / "supervisor-state"
        state.mkdir(mode=0o700, exist_ok=True)
        config = SupervisorConfig(
            {
                "state_root": str(state),
                "registry_file": str(self.registry_path),
                "registry_file_sha256": self.registry.digest,
                "connection_id": "dedicated-fixture",
                "supervisor_digest": "1" * 64,
                "config_digest": "4" * 64,
                "image_sha256": "2" * 64,
                "guest_runner_digest": "3" * 64,
                "limits": self.connection["limits"],
            }
        )
        created = []

        class Driver:
            def __init__(inner, config, job):
                inner.directory = state / job
                inner.directory.mkdir(mode=0o700, exist_ok=True)
                inner.job = job
                inner.cleaned = False
                created.append(inner)

            @contextmanager
            def lock(inner):
                yield

            def provision(inner, deadline=None):
                pass

            def execute(inner, request, deadline):
                if fail:
                    raise TimeoutError("fictional guest timeout")
                return {"binding": owner.binding, "source_sha256": request["source_sha256"]}

            def cleanup(inner):
                inner.cleaned = True
                return {"job": inner.job, "cleanup": "confirmed", "remaining_resources": []}

        source = source_archive(self.workspace)
        request = {
            "schema": "eden.worker-rpc/v1",
            "operation": "run",
            "job": self.binding["attempt"],
            "nonce": "0" * 32,
            "connection_id": "dedicated-fixture",
            "supervisor_digest": "1" * 64,
            "supervisor_config_digest": "4" * 64,
            "binding": self.binding,
            "profile_id": "fixture",
            "registry_digest": self.registry.digest,
            "profile": self.profile,
            "source_sha256": sha(source),
            "source": base64.b64encode(source).decode(),
            "image_digest": "2" * 64,
            "guest_runner_digest": "3" * 64,
            "limits": self.connection["limits"],
            "timeout_seconds": 10,
            "deadline": time.time() + 10,
        }
        return Supervisor(config, driver_factory=Driver), request, created, config, Driver

    def test_supervisor_durable_run_identity_prevents_duplicate_compute(self):
        supervisor, request, drivers, _, _ = self.supervisor_fixture()
        self.assertEqual("confirmed", supervisor.handle(request)["cleanup"]["cleanup"])
        with self.assertRaises(FileExistsError):
            supervisor.handle(request)
        self.assertTrue(drivers[0].cleaned)

    def test_supervisor_protects_registry_and_tears_down_on_failure(self):
        supervisor, request, drivers, _, _ = self.supervisor_fixture(fail=True)
        request["profile"] = {**self.profile, "argv": ["/bin/sh", "-c", "untrusted input"]}
        with self.assertRaises(PolicyError):
            supervisor.handle(request)
        self.assertFalse((drivers[0].directory / "started.json").exists())
        request["profile"] = self.profile
        with self.assertRaises(TimeoutError):
            supervisor.handle(request)
        self.assertTrue(drivers[-1].cleaned)

    def test_reaper_removes_only_expired_owned_attempts(self):
        supervisor, request, drivers, config, factory = self.supervisor_fixture()
        supervisor.handle(request)
        marker = drivers[0].directory / "started.json"
        record = json.loads(marker.read_bytes())
        self.assertEqual([], reap_expired(config, now=record["deadline"] - 1, driver_factory=factory))
        self.assertEqual(
            "confirmed",
            reap_expired(config, now=record["deadline"] + 1, driver_factory=factory)[0]["cleanup"],
        )

    def test_reaper_isolates_broken_markers_and_driver_errors_and_skips_cleaned(self):
        _, _, _, config, _ = self.supervisor_fixture()
        root = Path(config.value["state_root"])
        for name in "abcd":
            d = root / (name * 32)
            d.mkdir(mode=0o700)
            (d / "started.json").write_text("{" if name == "a" else '{"deadline":1}')
        (d / "finished.json").write_text(
            json.dumps(dict(job=d.name, cleanup="confirmed", remaining_resources=[]))
        )
        calls = []

        class Driver:
            def __init__(inner, config, job):
                inner.job = job

            def cleanup(inner):
                calls.append(inner.job)
                if inner.job.startswith("b"):
                    raise OSError("fixture")
                return dict(job=inner.job, cleanup="confirmed")

        results = reap_expired(config, now=2, driver_factory=Driver)
        self.assertEqual(calls, ["b" * 32, "c" * 32])
        self.assertEqual([r["cleanup"] for r in results], ["failed", "failed", "confirmed"])
        self.assertEqual((root / ("a" * 32) / "started.json").read_text(), "{")

        # A tiny sweep still advances over repeated failures. Completed jobs never run.
        calls.clear()
        for _ in range(4):
            reap_expired(config, now=2, driver_factory=Driver, budget=0)
        self.assertEqual(calls, ["b" * 32, "c" * 32])

    def test_guest_archive_rejects_traversal_and_links_before_execution(self):
        for name, kind in (("../escape", tarfile.REGTYPE), ("link", tarfile.SYMTYPE)):
            output = io.BytesIO()
            with tarfile.open(fileobj=output, mode="w") as archive:
                member = tarfile.TarInfo(name)
                member.type = kind
                member.linkname = "/etc/passwd"
                archive.addfile(member)
            with self.assertRaises(ValueError):
                extract_source(output.getvalue(), self.root / ("guest-" + str(len(name))))

    def test_offline_rehearsal_runs_trusted_fixture_and_cannot_qualify_vm(self):
        fixture_profile = {**self.profile, "network": "trusted-fixture"}
        data = canonical(
            {
                "schema": "eden.commands/v1",
                "version": "fixture-v1",
                "profiles": {"fixture": fixture_profile},
            }
        )
        fixture_registry = CommandRegistry(json.loads(data), sha(data))
        output = self.root / "offline-report.json"
        report = rehearse_offline(fixture_registry, "fixture", self.workspace, output)
        self.assertEqual("pass", report["result"]["result"])
        self.assertEqual("offline-fixture", report["mode"])
        self.assertFalse(report["qualified"])
        self.assertEqual("incomplete", report["decision"])
        self.assertEqual(0, output.stat().st_mode & 0o077)
        self.assertEqual("confirmed", report["result"]["cleanup"])


if __name__ == "__main__":
    unittest.main()
