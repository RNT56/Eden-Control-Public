import copy
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from worker.desktop import (
    CONTEXT,
    MEMORY,
    NEGATIVE,
    PIDS,
    POSITIVE,
    POSITIVE_CHECKS,
    TMPFS,
    run_selftest,
)


IMAGE = "sha256:" + "a" * 64


class Docker:
    def __init__(self):
        self.calls, self.containers = [], {}
        self.endpoint = "unix://" + str(Path.home() / ".docker/run/docker.sock")
        self.image = IMAGE
        self.mutate = None
        self.timeout = False
        self.bad_negative = False
        self.fail_remove = False

    def __call__(self, command, **options):
        self.calls.append((command, options))
        assert command[1:3] == ["--context", "desktop-linux"]
        args = command[3:]
        code = 0
        if args[:2] == ["context", "inspect"]:
            data = [
                {
                    "Name": CONTEXT,
                    "Endpoints": {"docker": {"Host": self.endpoint, "SkipTLSVerify": False}},
                    "TLSMaterial": {},
                }
            ]
        elif args[0] == "info":
            data = {"OSType": "linux", "OperatingSystem": "Docker Desktop", "Name": "docker-desktop"}
        elif args[:2] == ["image", "inspect"]:
            data = [
                {
                    "Id": self.image,
                    "Os": "linux",
                    "Architecture": "amd64",
                    "Config": {"Env": ["PATH=/usr/bin:/bin"]},
                }
            ]
        elif args[0] == "create":
            name = args[args.index("--name") + 1]
            labels = dict(
                args[index + 1].split("=", 1) for index, value in enumerate(args) if value == "--label"
            )
            environment = ["PATH=/usr/bin:/bin"] + [
                args[index + 1] for index, value in enumerate(args) if value == "--env"
            ]
            kind = labels["org.eden.fixture"]
            identity = ("1" if kind == "positive" else "2") * 64
            data = identity
            self.containers[name] = {
                "Id": identity,
                "Image": IMAGE,
                "Config": {
                    "User": "10001:10001",
                    "Entrypoint": ["python3"],
                    "Cmd": ["-I", "-B", "-c", POSITIVE if kind == "positive" else NEGATIVE],
                    "WorkingDir": "/app",
                    "Labels": labels,
                    "Env": environment,
                },
                "Mounts": [],
                "State": {"Status": "created"},
                "HostConfig": {
                    "NetworkMode": "none",
                    "Binds": None,
                    "VolumesFrom": None,
                    "Tmpfs": {"/state": TMPFS},
                    "ReadonlyRootfs": True,
                    "Privileged": False,
                    "CapDrop": ["ALL"],
                    "CapAdd": None,
                    "SecurityOpt": ["no-new-privileges"],
                    "Memory": MEMORY,
                    "MemorySwap": MEMORY,
                    "NanoCpus": 500000000,
                    "PidsLimit": PIDS,
                    "Ulimits": [
                        {"Name": "nofile", "Soft": 64, "Hard": 64},
                        {"Name": "core", "Soft": 0, "Hard": 0},
                        {"Name": "fsize", "Soft": 16777216, "Hard": 16777216},
                    ],
                    "IpcMode": "none",
                    "PidMode": "",
                    "UTSMode": "",
                    "CgroupnsMode": "private",
                    "Devices": [],
                    "DeviceRequests": [],
                    "PortBindings": {},
                    "PublishAllPorts": False,
                    "RestartPolicy": {"Name": "no"},
                    "LogConfig": {"Type": "none"},
                },
            }
        elif args[:2] == ["container", "inspect"]:
            if args[2] not in self.containers:
                data, code = [], 1
            else:
                value = copy.deepcopy(self.containers[args[2]])
                if self.mutate:
                    self.mutate(value)
                data = [value]
        elif args[:2] == ["start", "--attach"]:
            if self.timeout:
                raise subprocess.TimeoutExpired(command, 45)
            value = self.containers[args[2]]
            kind = value["Config"]["Labels"]["org.eden.fixture"]
            value["State"] = {
                "Status": "exited",
                "Running": False,
                "OOMKilled": False,
                "Error": "",
                "ExitCode": 0 if kind == "positive" or self.bad_negative else 1,
            }
            data = {
                "schema": "eden.desktop-fixture/v1",
                "kind": kind,
                "decision": "accept" if kind == "positive" else "reject",
                "checks": {
                    key: True
                    for key in (POSITIVE_CHECKS if kind == "positive" else {"negative-proof-rejected"})
                },
            }
            if kind == "negative":
                code = 1
        elif args[:2] == ["rm", "--force"]:
            if self.fail_remove:
                code = 1
            else:
                del self.containers[args[2]]
            data = ""
        elif args[0] == "ps":
            data = "\n".join(value["Id"] for value in self.containers.values())
        else:
            raise AssertionError("Unexpected Docker command " + repr(args))
        raw = data.encode() if isinstance(data, str) else json.dumps(data).encode()
        return subprocess.CompletedProcess(command, code, stdout=raw, stderr=b"")


class DesktopTests(unittest.TestCase):
    def setUp(self):
        guard = patch("worker.desktop.IMAGE", IMAGE)
        guard.start()
        self.addCleanup(guard.stop)

    def execute(self, docker):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("worker.desktop.platform.system", return_value="Darwin"),
        ):
            path = Path(temporary) / "worker/desktop.json"
            report = run_selftest(path, executor=docker)
            self.assertEqual(json.loads(path.read_text()), report)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            self.assertFalse(report["qualified"])
            self.assertFalse(report["untrusted_candidate_execution"])
            self.assertFalse(report["supervised_promotion_credit"])
            self.assertEqual(report["vm_qualification_credit"], 0)
            return report

    def test_fixed_positive_and_real_negative_exits_and_cleanup(self):
        docker = Docker()
        report = self.execute(docker)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["fixtures"]["positive"]["exit_code"], 0)
        self.assertEqual(report["fixtures"]["negative"]["exit_code"], 1)
        self.assertEqual(report["fixtures"]["negative"]["decision"], "reject")
        self.assertEqual(report["cleanup"], "confirmed")
        self.assertEqual(docker.containers, {})
        for command, options in docker.calls:
            self.assertFalse(options["shell"])
            self.assertNotIn("DOCKER_HOST", options["env"])
            self.assertNotIn("GH_TOKEN", options["env"])
            self.assertNotIn("SSH_AUTH_SOCK", options["env"])
            if "create" in command:
                self.assertEqual(command[command.index("--pull") + 1], "never")
                self.assertEqual(command[command.index("--network") + 1], "none")
                self.assertNotIn("--volume", command)
                self.assertNotIn("--mount", command)
                self.assertNotIn("-v", command)

    def test_remote_and_non_desktop_endpoints_never_contact_a_daemon(self):
        for endpoint in ("ssh://production", "tcp://127.0.0.1:2375", "unix:///var/run/docker.sock"):
            with self.subTest(endpoint=endpoint):
                docker = Docker()
                docker.endpoint = endpoint
                report = self.execute(docker)
                self.assertEqual(report["status"], "blocked")
                self.assertEqual(len(docker.calls), 1)
                self.assertEqual(report["cleanup"], "confirmed")

    def test_wrong_local_image_never_creates_a_container(self):
        docker = Docker()
        docker.image = "sha256:" + "b" * 64
        report = self.execute(docker)
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(any("create" in command for command, _ in docker.calls))

    def test_host_mount_network_and_privilege_changes_are_denied_before_start(self):
        for field, value in (
            ("Binds", ["/:/host"]),
            ("NetworkMode", "host"),
            ("Privileged", True),
            ("Memory", 0),
            ("CapAdd", ["SYS_ADMIN"]),
            ("Tmpfs", {}),
            ("Ulimits", []),
        ):
            with self.subTest(field=field):
                docker = Docker()
                docker.mutate = lambda container: container["HostConfig"].update({field: value})
                report = self.execute(docker)
                self.assertEqual(report["status"], "blocked")
                self.assertFalse(any("start" in command for command, _ in docker.calls))
                self.assertEqual(report["cleanup"], "confirmed")
                self.assertEqual(docker.containers, {})

    def test_timeout_removes_owned_resources(self):
        docker = Docker()
        docker.timeout = True
        report = self.execute(docker)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["cleanup"], "confirmed")
        self.assertEqual(docker.containers, {})

    def test_negative_control_cannot_return_successful_exit(self):
        docker = Docker()
        docker.bad_negative = True
        report = self.execute(docker)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["reason"], "fixture-exit-code-differs")
        self.assertEqual(report["cleanup"], "confirmed")

    def test_cleanup_failure_cannot_report_success(self):
        docker = Docker()
        docker.fail_remove = True
        report = self.execute(docker)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["cleanup"], "failed")
        self.assertTrue(report["remaining"])

    def test_foreign_ownership_is_never_removed(self):
        docker = Docker()
        docker.mutate = lambda container: container["Config"]["Labels"].update(
            {"org.eden.desktop-selftest": "foreign"}
        )
        report = self.execute(docker)
        self.assertEqual(report["status"], "failed")
        self.assertFalse(any("rm" in command for command, _ in docker.calls))
        self.assertTrue(docker.containers)


if __name__ == "__main__":
    unittest.main()
