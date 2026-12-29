"""Local Docker Desktop self-test for fixed, trusted synthetic Eden fixtures only.

This worker deliberately accepts no candidate, source, task, profile or shell input.
It cannot qualify the VM worker or earn supervised project promotion credit.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
import time
from uuid import uuid4

CONTEXT = "desktop-linux"
IMAGE = os.environ.get("EDEN_DESKTOP_IMAGE", "")
ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / ".local/worker/desktop.json"
MEMORY = 128 * 1024 * 1024
PIDS = 32
TMPFS = "rw,noexec,nosuid,nodev,size=16m,mode=0700,uid=10001,gid=10001"
ENVIRONMENT = {
    "HOME": "/state",
    "TMPDIR": "/state",
    "TZ": "UTC",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUNBUFFERED": "1",
}

_PREFIX = """import sys
sys.path.insert(0, "/app")
import fcntl, json, os, socket, struct, time
from pathlib import Path
from coordinator.runtime import Coordinator
from verifier.evidence import Bundle, context, receipt, recheck, validate_receipt
assert os.getuid() == 10001 and os.getgid() == 10001
status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
assert int(status["CapEff"].strip(), 16) == 0
assert status["NoNewPrivs"].strip() == "1"
interfaces = sorted(name for _, name in socket.if_nameindex())
fallbacks = {"erspan0","gre0","gretap0","ip6_vti0","ip6gre0","ip6tnl0","ip_vti0","sit0","tunl0"}
assert "lo" in interfaces and set(interfaces) <= fallbacks | {"lo"}, "unexpected network interfaces " + repr(interfaces)
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
    for name in interfaces:
        flags = struct.unpack("H", fcntl.ioctl(probe.fileno(),0x8913,struct.pack("256s",name.encode()))[16:18])[0]
        assert name == "lo" or not flags & 1, "active external interface " + name
assert not Path("/proc/net/route").read_text().splitlines()[1:], "unexpected network route"
policy = {"repository":"synthetic/eden-selftest", "version":"desktop-fixture-v1", "base_sha":"a"*40,
          "authorized_actors":["fixture-operator"], "required_checks":{"fixture":["expected-state"]},
          "release_checks":{}}
now = int(time.time())
"""

POSITIVE = (
    _PREFIX
    + """checks = {"nonroot":True, "no-capabilities":True, "no-new-privileges":True, "no-network-interface":True}
coordinator = Coordinator("/state/fixture.sqlite3", policy=policy)
assert coordinator.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
initial = coordinator.controls()["admission"]
try:
    with coordinator.write():
        coordinator.db.execute("UPDATE controls SET admission=0 WHERE id=1")
        raise RuntimeError("deliberate synthetic rollback")
except RuntimeError:
    pass
assert coordinator.controls()["admission"] == initial
checks["sqlite-transaction-rollback"] = True
with coordinator.write():
    coordinator.db.execute("UPDATE controls SET heartbeat=17 WHERE id=1")
coordinator.close()
coordinator = Coordinator("/state/fixture.sqlite3", policy=policy)
assert coordinator.controls()["heartbeat"] == 17
checks["sqlite-reopen-persistence"] = True
try:
    coordinator.operator("unapproved-fixture-actor")
except ValueError:
    checks["unauthorized-actor-denied"] = True
else:
    raise AssertionError("unauthorized actor accepted")
coordinator.close()
readonly = Coordinator("/state/fixture.sqlite3", policy=policy, read_only=True)
try:
    with readonly.write():
        raise AssertionError("read-only write entered")
except ValueError:
    checks["read-only-write-denied"] = True
readonly.close()
binding = context(policy,"desktop-selftest","b"*40,"c"*64,started=now)
bundle = Bundle("/state/positive",binding,policy)
bundle.observe("fixture",runner="trusted-synthetic",exit_code=0,assertions={"expected-state":True},log=b"fixed synthetic positive",at=now)
verdict, proof = bundle.seal("confirmed",now=now)
assert verdict["decision"] == "accept"
assert recheck("/state/positive",proof,candidate="b"*40,attempt=binding["attempt"],now=now)["decision"] == "accept"
checks["positive-proof-retrieved"] = True
packet = receipt("/state/positive",proof,b"v"*32,candidate="b"*40,attempt=binding["attempt"],now=now)
try:
    validate_receipt(packet,binding,policy,b"x"*32,now)
except ValueError:
    checks["wrong-observer-key-denied"] = True
else:
    raise AssertionError("wrong observer key accepted")
try:
    recheck("/state/positive",proof,candidate="d"*40,attempt=binding["attempt"],now=now)
except ValueError:
    checks["wrong-candidate-denied"] = True
else:
    raise AssertionError("wrong candidate accepted")
print(json.dumps({"schema":"eden.desktop-fixture/v1","kind":"positive","decision":"accept","checks":checks},sort_keys=True))
"""
)

NEGATIVE = (
    _PREFIX
    + """binding = context(policy,"desktop-negative","b"*40,"c"*64,started=now)
bundle = Bundle("/state/negative",binding,policy)
bundle.observe("fixture",runner="trusted-synthetic",exit_code=1,assertions={"expected-state":False},log=b"deliberate fixed synthetic failure",at=now)
verdict, proof = bundle.seal("confirmed",now=now)
assert verdict["decision"] == "reject"
assert recheck("/state/negative",proof,candidate="b"*40,attempt=binding["attempt"],now=now)["decision"] == "reject"
print(json.dumps({"schema":"eden.desktop-fixture/v1","kind":"negative","decision":"reject","checks":{"negative-proof-rejected":True}},sort_keys=True))
sys.exit(1)
"""
)

POSITIVE_CHECKS = {
    "nonroot",
    "no-capabilities",
    "no-new-privileges",
    "no-network-interface",
    "sqlite-transaction-rollback",
    "sqlite-reopen-persistence",
    "unauthorized-actor-denied",
    "read-only-write-denied",
    "positive-proof-retrieved",
    "wrong-observer-key-denied",
    "wrong-candidate-denied",
}


class DesktopUnavailable(ValueError):
    pass


def _require(condition, reason):
    if not condition:
        raise DesktopUnavailable(reason)


class DesktopWorker:
    def __init__(self, *, executor=subprocess.run):
        self.executor = executor
        self.docker = shutil.which("docker") or "/usr/local/bin/docker"
        self.owner = uuid4().hex
        self.owned = []
        self.image_environment = {}
        self.last_execution = None

    def command(self, args, *, timeout=15, check=True):
        result = self.executor(
            [self.docker, "--context", CONTEXT, *args],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            cwd=ROOT,
            env={
                "PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin",
                "HOME": str(Path.home()),
                "LANG": "C",
                "LC_ALL": "C",
            },
        )
        _require(len(result.stdout) <= 65536 and len(result.stderr) <= 65536, "docker-output-budget")
        if check:
            _require(result.returncode == 0, "local-docker-operation-unavailable")
        return result

    def inspect_json(self, args):
        value = json.loads(self.command(args).stdout)
        _require(
            isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict),
            "invalid-local-inspection",
        )
        return value[0]

    def preflight(self):
        _require(re.fullmatch("sha256:[0-9a-f]{64}", IMAGE), "set-reviewed-EDEN_DESKTOP_IMAGE")
        _require(platform.system() == "Darwin", "operator-mac-required")
        context = self.inspect_json(["context", "inspect", CONTEXT])
        endpoint = context.get("Endpoints", {}).get("docker", {})
        expected = "unix://" + str(Path.home() / ".docker/run/docker.sock")
        _require(
            context.get("Name") == CONTEXT
            and endpoint.get("Host") == expected
            and endpoint.get("SkipTLSVerify") is False
            and not context.get("TLSMaterial"),
            "explicit-local-desktop-unix-context-required",
        )
        info = json.loads(self.command(["info", "--format", "{{json .}}"], timeout=20).stdout)
        _require(
            info.get("OSType") == "linux"
            and info.get("OperatingSystem") == "Docker Desktop"
            and info.get("Name") == "docker-desktop",
            "local-docker-desktop-engine-required",
        )
        image = self.inspect_json(["image", "inspect", IMAGE])
        _require(
            image.get("Id") == IMAGE
            and image.get("Os") == "linux"
            and image.get("Architecture") == "amd64"
            and not image.get("Config", {}).get("Volumes"),
            "pinned-existing-linux-amd64-image-required",
        )
        for item in image.get("Config", {}).get("Env", []):
            _require(isinstance(item, str) and "=" in item, "invalid-pinned-image-environment")
            name, value = item.split("=", 1)
            self.image_environment[name] = value
        return {
            "context": CONTEXT,
            "endpoint": expected,
            "engine": "Docker Desktop",
            "image": IMAGE,
            "platform": "linux/amd64",
            "pull_policy": "never",
        }

    def create_args(self, kind, name):
        script = POSITIVE if kind == "positive" else NEGATIVE
        args = [
            "create",
            "--name",
            name,
            "--label",
            "org.eden.desktop-selftest=" + self.owner,
            "--label",
            "org.eden.fixture=" + kind,
            "--pull",
            "never",
            "--platform",
            "linux/amd64",
            "--network",
            "none",
            "--ipc",
            "none",
            "--cgroupns",
            "private",
            "--read-only",
            "--user",
            "10001:10001",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            str(PIDS),
            "--cpus",
            "0.5",
            "--memory",
            "128m",
            "--memory-swap",
            "128m",
            "--ulimit",
            "nofile=64:64",
            "--ulimit",
            "core=0:0",
            "--ulimit",
            "fsize=16777216:16777216",
            "--tmpfs",
            "/state:" + TMPFS,
            "--restart",
            "no",
            "--log-driver",
            "none",
            "--stop-timeout",
            "2",
            "--no-healthcheck",
            "--workdir",
            "/app",
            "--entrypoint",
            "python3",
        ]
        for key, value in ENVIRONMENT.items():
            args.extend(["--env", key + "=" + value])
        return args + [IMAGE, "-I", "-B", "-c", script]

    def validate_container(self, value, kind):
        config, host = value.get("Config", {}), value.get("HostConfig", {})
        script = POSITIVE if kind == "positive" else NEGATIVE
        _require(
            value.get("Image") == IMAGE
            and config.get("User") == "10001:10001"
            and config.get("Entrypoint") == ["python3"]
            and config.get("Cmd") == ["-I", "-B", "-c", script]
            and config.get("WorkingDir") == "/app"
            and not config.get("Volumes"),
            "container-image-or-command-differs",
        )
        labels = config.get("Labels", {})
        _require(
            labels.get("org.eden.desktop-selftest") == self.owner
            and labels.get("org.eden.fixture") == kind,
            "container-owner-differs",
        )
        environment = dict(item.split("=", 1) for item in config.get("Env", []))
        _require(
            environment == {**self.image_environment, **ENVIRONMENT}, "unexpected-container-environment"
        )
        ulimits = {
            item.get("Name"): (item.get("Soft"), item.get("Hard")) for item in host.get("Ulimits", [])
        }
        checks = {
            "network-none": host.get("NetworkMode") == "none",
            "no-host-mounts": not host.get("Binds")
            and not host.get("VolumesFrom")
            and all(
                mount.get("Type") == "tmpfs" and mount.get("Destination") == "/state"
                for mount in value.get("Mounts", [])
            ),
            "private-state-tmpfs": host.get("Tmpfs") == {"/state": TMPFS},
            "nonroot-readonly": host.get("ReadonlyRootfs") is True and host.get("Privileged") is False,
            "capabilities-dropped": host.get("CapDrop") == ["ALL"] and not host.get("CapAdd"),
            "no-new-privileges": host.get("SecurityOpt") == ["no-new-privileges"],
            "resource-limits": host.get("Memory") == MEMORY
            and host.get("MemorySwap") == MEMORY
            and host.get("NanoCpus") == 500000000
            and host.get("PidsLimit") == PIDS,
            "file-limits": all(
                ulimits.get(name) == limits
                for name, limits in {
                    "nofile": (64, 64),
                    "core": (0, 0),
                    "fsize": (16777216, 16777216),
                }.items()
            ),
            "private-namespaces": host.get("IpcMode") == "none"
            and not host.get("PidMode")
            and not host.get("UTSMode")
            and host.get("CgroupnsMode") == "private",
            "no-devices-or-ports": not host.get("Devices")
            and not host.get("DeviceRequests")
            and not host.get("PortBindings")
            and host.get("PublishAllPorts") is False,
            "no-restart-or-persistent-log": host.get("RestartPolicy", {}).get("Name") == "no"
            and host.get("LogConfig", {}).get("Type") == "none",
        }
        _require(all(checks.values()), "container-isolation-configuration-differs")
        return checks

    def fixture(self, kind):
        _require(kind in ("positive", "negative"), "fixed-fixture-required")
        name = "eden-desktop-selftest-" + self.owner + "-" + kind
        # Record the unique ownership name before create so an uncertain response
        # is reconciled and cleaned without blindly creating another container.
        self.owned.append((name, kind))
        created = self.command(self.create_args(kind, name)).stdout.decode().strip()
        _require(re.fullmatch(r"[a-f0-9]{64}", created) is not None, "container-identity-unavailable")
        value = self.inspect_json(["container", "inspect", name])
        _require(
            value.get("Id") == created and value.get("State", {}).get("Status") == "created",
            "container-create-state-differs",
        )
        hardening = self.validate_container(value, kind)
        execution = self.command(["start", "--attach", name], timeout=45, check=False)
        final = self.inspect_json(["container", "inspect", name])
        self.validate_container(final, kind)
        state = final.get("State", {})
        self.last_execution = {
            "kind": kind,
            "exit_code": state.get("ExitCode"),
            "stdout": execution.stdout.decode(errors="replace")[-4096:],
            "stderr": execution.stderr.decode(errors="replace")[-4096:],
        }
        _require(
            state.get("Status") == "exited"
            and state.get("Running") is False
            and state.get("OOMKilled") is False
            and not state.get("Error"),
            "fixture-did-not-exit-cleanly",
        )
        expected_exit = 0 if kind == "positive" else 1
        _require(state.get("ExitCode") == expected_exit, "fixture-exit-code-differs")
        result = json.loads(execution.stdout)
        required_checks = POSITIVE_CHECKS if kind == "positive" else {"negative-proof-rejected"}
        _require(
            result.get("schema") == "eden.desktop-fixture/v1"
            and result.get("kind") == kind
            and result.get("decision") == ("accept" if kind == "positive" else "reject")
            and set(result.get("checks", {})) == required_checks
            and all(value is True for value in result["checks"].values()),
            "fixed-fixture-assertions-differ",
        )
        return {
            "kind": kind,
            "container": created,
            "exit_code": expected_exit,
            "decision": result["decision"],
            "checks": result["checks"],
            "hardening": hardening,
            "script_sha256": hashlib.sha256(
                (POSITIVE if kind == "positive" else NEGATIVE).encode()
            ).hexdigest(),
        }

    def cleanup(self):
        failures = []
        for name, kind in self.owned:
            try:
                inspected = self.command(["container", "inspect", name], check=False)
                if inspected.returncode == 0:
                    value = json.loads(inspected.stdout)
                    _require(isinstance(value, list) and len(value) == 1, "cleanup-inspection-unavailable")
                    labels = value[0].get("Config", {}).get("Labels", {})
                    _require(
                        labels.get("org.eden.desktop-selftest") == self.owner
                        and labels.get("org.eden.fixture") == kind
                        and value[0].get("Image") == IMAGE,
                        "cleanup-owner-differs",
                    )
                    self.command(["rm", "--force", name], timeout=20)
            except (DesktopUnavailable, OSError, ValueError, TypeError, subprocess.TimeoutExpired):
                failures.append(name)
        try:
            remaining = (
                self.command(
                    ["ps", "--all", "--quiet", "--filter", "label=org.eden.desktop-selftest=" + self.owner]
                )
                .stdout.decode()
                .splitlines()
            )
            failures.extend(remaining)
        except (DesktopUnavailable, OSError, ValueError, subprocess.TimeoutExpired):
            failures.append("cleanup-observation-unavailable")
        return {"cleanup": "confirmed" if not failures else "failed", "remaining": sorted(set(failures))}


def _save(report, output):
    output = Path(output)
    _require(not output.is_symlink() and not output.parent.is_symlink(), "unsafe-private-report-path")
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".desktop-", dir=output.parent)
    try:
        with os.fdopen(descriptor, "w") as file:
            json.dump(report, file, indent=2, sort_keys=True)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def run_selftest(output=REPORT, *, executor=subprocess.run):
    worker = DesktopWorker(executor=executor)
    report = {
        "schema": "eden.desktop-selftest/v1",
        "mode": "trusted-synthetic-selftest",
        "boundary": "docker-desktop-container",
        "qualified": False,
        "untrusted_candidate_execution": False,
        "vm_qualification_credit": 0,
        "supervised_promotion_credit": False,
        "context": CONTEXT,
        "image": IMAGE,
        "started_at": int(time.time()),
        "status": "blocked",
        "fixtures": {},
    }
    try:
        report["preflight"] = worker.preflight()
        for kind in ("positive", "negative"):
            report["fixtures"][kind] = worker.fixture(kind)
        report["status"] = "passed"
    except (
        DesktopUnavailable,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.TimeoutExpired,
    ) as error:
        report["reason"] = (
            str(error) if isinstance(error, DesktopUnavailable) else "local-selftest-operation-unavailable"
        )
        if worker.last_execution is not None:
            report["failure"] = {key: worker.last_execution[key] for key in ("kind", "exit_code", "stderr")}
    finally:
        # If context preflight failed, never contact its daemon for cleanup.
        report.update(worker.cleanup() if worker.owned else {"cleanup": "confirmed", "remaining": []})
        if report["cleanup"] != "confirmed":
            report["status"] = "failed"
        report["completed_at"] = int(time.time())
        _save(report, output)
    return report


def main():
    report = run_selftest()
    print(json.dumps({key: report[key] for key in ("schema", "status", "mode", "qualified", "cleanup")}))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
