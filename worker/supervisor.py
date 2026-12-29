"""Dedicated external Linux supervisor for transient libvirt guests.

Install only on an isolated worker host, never on the production coordinator.
The fixed SSH forced command loads operator-owned configuration and no task token.
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import json
import math
import tempfile
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

from .connection import JOB, MAX_SOURCE, MAX_WIRE, canonical, validate_binding
from .runner import CommandRegistry, IsolationUnavailable, PolicyError, executable_digest


def _publish(path: Path, record: dict, *, replace=False) -> None:
    """Flush before publishing. The start marker must never replace a prior attempt."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".writing-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(canonical(record))
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(name, path)
        else:
            os.link(name, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        Path(name).unlink(missing_ok=True)


def code_digest() -> str:
    digest = hashlib.sha256()
    for name in ("__init__.py", "runner.py", "connection.py", "supervisor.py", "guest_runner.py"):
        digest.update(name.encode() + b"\0" + Path(__file__).with_name(name).read_bytes() + b"\0")
    return digest.hexdigest()


def _protected(path: Path):
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o022:
        raise PolicyError("supervisor configuration and base files must be protected regular files")


class SupervisorConfig:
    def __init__(self, value):
        self.value = value

    @classmethod
    def load(cls, path, expected_digest):
        path = Path(path)
        if sys.platform != "linux":
            raise IsolationUnavailable("the disposable KVM supervisor requires dedicated Linux")
        _protected(path)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected_digest:
            raise PolicyError("supervisor configuration digest mismatch")
        value = json.loads(data)
        value["config_digest"] = expected_digest
        if (
            value.get("schema") != "eden.worker-supervisor/v1"
            or value.get("supervisor_digest") != code_digest()
        ):
            raise PolicyError("supervisor code is not pinned")
        if value.get("uri") != "qemu:///session":
            raise PolicyError("a dedicated unprivileged libvirt session is required")
        if executable_digest(sys.executable) != value.get("python_sha256"):
            raise PolicyError("supervisor Python interpreter is not pinned")
        for field in ("state_root", "image", "registry_file", "virsh", "qemu_img", "qemu_system"):
            if not isinstance(value.get(field), str) or not Path(value[field]).is_absolute():
                raise PolicyError("supervisor paths must be absolute")
        if (
            Path(value["virsh"]).name != "virsh"
            or Path(value["qemu_img"]).name != "qemu-img"
            or Path(value["qemu_system"]).name != "qemu-system-x86_64"
        ):
            raise PolicyError("fixed libvirt tools are required")
        for field in ("image", "registry_file", "virsh", "qemu_img", "qemu_system"):
            _protected(Path(value[field]))
            if executable_digest(value[field]) != value.get(field + "_sha256"):
                raise PolicyError("supervisor file pin mismatch")
        if value.get("guest_runner_digest") != executable_digest(
            Path(__file__).with_name("guest_runner.py")
        ):
            raise PolicyError("guest runner pin mismatch")
        if not isinstance(value.get("connection_id"), str) or not re.fullmatch(
            r"[a-z0-9-]{1,64}", value["connection_id"]
        ):
            raise PolicyError("invalid connection identifier")
        limits = value.get("limits", {})
        if (
            type(limits.get("memory_mib")) is not int
            or not 512 <= limits["memory_mib"] <= 8192
            or type(limits.get("vcpus")) is not int
            or not 1 <= limits["vcpus"] <= 4
            or type(limits.get("disk_mib")) is not int
            or not 1024 <= limits["disk_mib"] <= 32768
        ):
            raise PolicyError("invalid VM resource limits")
        root = Path(value["state_root"])
        if (
            root.is_symlink()
            or not root.is_dir()
            or root.stat().st_mode & 0o077
            or root.stat().st_uid != os.getuid()
        ):
            raise PolicyError("state root must be private and owned by the dedicated supervisor user")
        if os.getuid() == 0:
            raise PolicyError("external supervisor must run as an unprivileged dedicated user")
        import pwd

        if pwd.getpwuid(os.getuid()).pw_name != "eden-worker":
            raise PolicyError("external supervisor requires the reserved eden-worker account")
        CommandRegistry.load(value["registry_file"], value["registry_file_sha256"])
        return cls(value)


class LibvirtDriver:
    def __init__(self, config: SupervisorConfig, job: str):
        if not JOB.fullmatch(job):
            raise PolicyError("invalid owned guest identifier")
        self.config, self.job = config.value, job
        self.name = "eden-" + job
        self.directory = Path(self.config["state_root"]) / job
        self.directory.mkdir(mode=0o700, exist_ok=True)
        if self.directory.is_symlink() or self.directory.stat().st_mode & 0o077:
            raise PolicyError("job directory is not private")
        self.resources = self.directory / "resources"

    def _cmd(self, argv, *, timeout=15, check=True):
        completed = subprocess.run(
            argv,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(Path.home()),
                "LANG": "C",
                "LIBVIRT_DEFAULT_URI": "qemu:///session",
            },
        )
        if len(completed.stdout) > MAX_WIRE or len(completed.stderr) > 65536:
            raise PolicyError("libvirt command output exceeded its budget")
        if check and completed.returncode:
            raise IsolationUnavailable("libvirt operation failed")
        return completed

    def _virsh(self, *args, timeout=15, check=True):
        return self._cmd(
            [self.config["virsh"], "--connect", "qemu:///session", *args], timeout=timeout, check=check
        )

    @contextmanager
    def lock(self):
        import fcntl

        with (self.directory / "lifecycle.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def domains(self):
        return self._virsh("list", "--all", "--name").stdout.decode().splitlines()

    @contextmanager
    def admission_lock(self):
        import fcntl

        with (Path(self.config["state_root"]) / "admission.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def domain_xml(self):
        limits = self.config["limits"]
        domain = ET.Element("domain", type="kvm")
        ET.SubElement(domain, "name").text = self.name
        ET.SubElement(domain, "memory", unit="MiB").text = str(limits["memory_mib"])
        ET.SubElement(domain, "currentMemory", unit="MiB").text = str(limits["memory_mib"])
        ET.SubElement(domain, "vcpu", placement="static").text = str(limits["vcpus"])
        os_node = ET.SubElement(domain, "os")
        ET.SubElement(os_node, "type", arch="x86_64", machine="q35").text = "hvm"
        ET.SubElement(os_node, "boot", dev="hd")
        ET.SubElement(domain, "on_poweroff").text = "destroy"
        ET.SubElement(domain, "on_reboot").text = "destroy"
        ET.SubElement(domain, "on_crash").text = "destroy"
        devices = ET.SubElement(domain, "devices")
        ET.SubElement(devices, "emulator").text = self.config["qemu_system"]
        disk = ET.SubElement(devices, "disk", type="file", device="disk")
        ET.SubElement(disk, "driver", name="qemu", type="qcow2", cache="none")
        ET.SubElement(disk, "source", file=str(self.resources / "disk.qcow2"))
        ET.SubElement(disk, "target", dev="vda", bus="virtio")
        channel = ET.SubElement(devices, "channel", type="unix")
        ET.SubElement(channel, "source", mode="bind", path=str(self.resources / "agent.sock"))
        ET.SubElement(channel, "target", type="virtio", name="org.qemu.guest_agent.0")
        ET.SubElement(devices, "memballoon", model="none")
        # Deliberately omit NICs, graphics, shared filesystems, consoles and hostdevs.
        return ET.tostring(domain, encoding="unicode")

    def validate_live_xml(self, raw):
        domain = ET.fromstring(raw)
        for kind in ("interface", "filesystem", "hostdev", "graphics", "console", "serial", "redirdev"):
            if domain.findall("devices/" + kind):
                raise IsolationUnavailable("live guest has an unexpected device or network path")
        disks = domain.findall("devices/disk")
        channels = domain.findall("devices/channel")
        if (
            len(disks) != 1
            or disks[0].find("source").get("file") != str(self.resources / "disk.qcow2")
            or len(channels) != 1
            or channels[0].find("target").get("name") != "org.qemu.guest_agent.0"
            or channels[0].find("source").get("path") != str(self.resources / "agent.sock")
        ):
            raise IsolationUnavailable("live guest devices differ from the owned VM manifest")
        if (
            domain.findtext("devices/emulator") != self.config["qemu_system"]
            or int(domain.findtext("vcpu", "0")) != self.config["limits"]["vcpus"]
        ):
            raise IsolationUnavailable("live guest CPU or emulator differs from qualification")
        memory = domain.find("memory")
        factors = {"KiB": 1024, "MiB": 1024 * 1024, "GiB": 1024 * 1024 * 1024}
        if (
            memory is None
            or memory.get("unit") not in factors
            or int(memory.text) * factors[memory.get("unit")]
            != self.config["limits"]["memory_mib"] * 1024 * 1024
        ):
            raise IsolationUnavailable("live guest memory differs from the resource budget")

    def provision(self, deadline=None):
        with self.lock(), self.admission_lock():
            if (self.directory / "cancelled").exists():
                raise IsolationUnavailable("owned attempt was cancelled")
            if self.domains() or self.resources.exists():
                raise PolicyError("the dedicated external worker already has a guest or owned resources")
            image = Path(self.config["image"])
            if executable_digest(image) != self.config["image_sha256"]:
                raise PolicyError("prepared image changed")
            info = json.loads(
                self._cmd([self.config["qemu_img"], "info", "--output=json", str(image)]).stdout
            )
            if (
                info.get("format") != "qcow2"
                or info.get("backing-filename")
                or type(info.get("virtual-size")) is not int
                or info["virtual-size"] > self.config["limits"]["disk_mib"] * 1024 * 1024
            ):
                raise PolicyError("prepared image format, backing chain or disk budget is invalid")
            if shutil.disk_usage(self.directory).free < 2 * self.config["limits"]["disk_mib"] * 1024 * 1024:
                raise IsolationUnavailable("external worker has insufficient disk headroom")
            memory = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                key, value = line.split(":", 1)
                if key == "MemAvailable":
                    memory[key] = int(value.strip().split()[0]) * 1024
            if memory.get("MemAvailable", 0) < (self.config["limits"]["memory_mib"] + 512) * 1024 * 1024:
                raise IsolationUnavailable("external worker has insufficient memory headroom")
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("external attempt expired during provisioning checks")
            self.resources.mkdir(mode=0o700)
            self._cmd(
                [
                    self.config["qemu_img"],
                    "create",
                    "-f",
                    "qcow2",
                    "-F",
                    "qcow2",
                    "-b",
                    str(image),
                    str(self.resources / "disk.qcow2"),
                ]
            )
            manifest = self.resources / "domain.xml"
            manifest.write_text(self.domain_xml())
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("external attempt expired before guest creation")
            self._virsh("create", str(manifest), "--validate", timeout=30)
            self.validate_live_xml(self._virsh("dumpxml", self.name).stdout)

    def cancelled(self):
        return (self.directory / "cancelled").exists()

    def agent(self, command, *, timeout=10):
        response = self._virsh(
            "qemu-agent-command",
            self.name,
            "--timeout",
            str(max(1, int(timeout))),
            canonical(command).decode(),
            timeout=timeout + 2,
        )
        value = json.loads(response.stdout)
        if "error" in value or "return" not in value:
            raise IsolationUnavailable("guest agent operation failed")
        return value["return"]

    def write_guest(self, path, data: bytes, deadline):
        handle = self.agent({"execute": "guest-file-open", "arguments": {"path": path, "mode": "w"}})
        try:
            for offset in range(0, len(data), 49152):
                if time.monotonic() >= deadline or self.cancelled():
                    raise TimeoutError("guest transfer budget expired or attempt was cancelled")
                chunk = data[offset : offset + 49152]
                written = self.agent(
                    {
                        "execute": "guest-file-write",
                        "arguments": {"handle": handle, "buf-b64": base64.b64encode(chunk).decode()},
                    }
                )
                if written.get("count") != len(chunk):
                    raise IsolationUnavailable("guest input transfer was incomplete")
        finally:
            self.agent({"execute": "guest-file-close", "arguments": {"handle": handle}})

    def read_guest(self, path, maximum, deadline):
        handle = self.agent({"execute": "guest-file-open", "arguments": {"path": path, "mode": "r"}})
        result = bytearray()
        try:
            while True:
                if time.monotonic() >= deadline or self.cancelled():
                    raise TimeoutError("guest collection budget expired or attempt was cancelled")
                block = self.agent(
                    {"execute": "guest-file-read", "arguments": {"handle": handle, "count": 49152}}
                )
                data = base64.b64decode(block.get("buf-b64", ""), validate=True)
                result.extend(data)
                if len(result) > maximum or block.get("count") != len(data):
                    raise PolicyError("guest result exceeded its byte budget")
                if block.get("eof"):
                    return bytes(result)
                if not data:
                    raise IsolationUnavailable("guest result transfer made no progress")
        finally:
            self.agent({"execute": "guest-file-close", "arguments": {"handle": handle}})

    def execute(self, request, deadline):
        boot_deadline = min(deadline, time.monotonic() + 60)
        while True:
            if time.monotonic() >= boot_deadline or self.cancelled():
                raise TimeoutError("guest boot budget expired or attempt was cancelled")
            try:
                self.agent({"execute": "guest-ping"}, timeout=2)
                break
            except (IsolationUnavailable, subprocess.TimeoutExpired):
                time.sleep(0.2)
        request = dict(request)
        request["timeout_seconds"] = max(0.1, deadline - time.monotonic() - 3)
        self.write_guest("/run/eden/request.json", canonical(request), deadline)
        process = self.agent(
            {
                "execute": "guest-exec",
                "arguments": {
                    "path": "/usr/bin/python3",
                    "arg": ["-I", "/opt/eden/guest_runner.py", "/run/eden/request.json"],
                    "capture-output": False,
                },
            }
        )
        while True:
            if time.monotonic() >= deadline or self.cancelled():
                raise TimeoutError("guest execution budget expired or attempt was cancelled")
            result = self.agent({"execute": "guest-exec-status", "arguments": {"pid": process["pid"]}})
            if result.get("exited"):
                if result.get("exitcode") != 0:
                    raise IsolationUnavailable("trusted guest harness failed")
                return json.loads(self.read_guest("/run/eden/result.json", MAX_WIRE, deadline))
            time.sleep(0.1)

    def cleanup(self):
        with self.lock():
            (self.directory / "cancelled").touch(mode=0o600)
            if self.name in self.domains():
                self._virsh("destroy", self.name, timeout=20)
            if self.name in self.domains():
                return {"job": self.job, "cleanup": "failed", "remaining_resources": [self.name]}
            if self.resources.is_symlink():
                raise PolicyError("job resource root is a symlink")
            if self.resources.exists():
                shutil.rmtree(self.resources)
            result = {"job": self.job, "cleanup": "confirmed", "remaining_resources": []}
            _publish(self.directory / "finished.json", result, replace=True)
            return result


class Supervisor:
    def __init__(self, config: SupervisorConfig, *, driver_factory=LibvirtDriver):
        self.config, self.driver_factory = config.value, driver_factory

    def handle(self, request):
        if (
            not isinstance(request, dict)
            or request.get("schema") != "eden.worker-rpc/v1"
            or request.get("operation") not in {"run", "cleanup"}
            or not JOB.fullmatch(request.get("job", ""))
            or not JOB.fullmatch(request.get("nonce", ""))
        ):
            raise PolicyError("invalid bounded worker request")
        if (
            request.get("connection_id") != self.config["connection_id"]
            or request.get("supervisor_digest") != self.config["supervisor_digest"]
            or request.get("supervisor_config_digest") != self.config["config_digest"]
        ):
            raise PolicyError("request targets another supervisor revision")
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
        driver = self.driver_factory(SupervisorConfig(self.config), request["job"])
        if request["operation"] == "cleanup":
            response["cleanup"] = driver.cleanup()
            return response
        validate_binding(request.get("binding"))
        if request["binding"]["attempt"] != request["job"]:
            raise PolicyError("job does not match the protected attempt")
        registry = CommandRegistry.load(self.config["registry_file"], self.config["registry_file_sha256"])
        profile = registry.profile(request.get("profile_id"))
        if (
            request.get("profile") != profile
            or request.get("registry_digest") != registry.digest
            or profile.get("network") != "denied"
            or profile.get("capabilities")
            or profile["max_output_bytes"] > 2 * 1024 * 1024
        ):
            raise PolicyError("requested command differs from the protected external registry")
        timeout = request.get("timeout_seconds")
        if type(timeout) not in (int, float) or not 0 < timeout <= min(2700, profile["timeout_seconds"]):
            raise PolicyError("invalid attempt deadline")
        deadline_wall = request.get("deadline")
        if (
            type(deadline_wall) not in (int, float)
            or not 0 < deadline_wall - time.time() <= profile["timeout_seconds"] + 5
        ):
            raise PolicyError("external attempt deadline is expired or exceeds the approved profile")
        timeout = min(timeout, deadline_wall - time.time())
        if (
            request.get("limits") != self.config["limits"]
            or request.get("image_digest") != self.config["image_sha256"]
            or request.get("guest_runner_digest") != self.config["guest_runner_digest"]
        ):
            raise PolicyError("requested resources or image differ from qualification")
        source = base64.b64decode(request.get("source", ""), validate=True)
        if len(source) > MAX_SOURCE or hashlib.sha256(source).hexdigest() != request.get("source_sha256"):
            raise PolicyError("source transfer digest or budget mismatch")
        with driver.lock():
            # A duplicate or uncertain run can be reconciled, but cannot execute again.
            if (driver.directory / "finished.json").exists():
                raise FileExistsError("job already cleaned")
            _publish(
                driver.directory / "started.json",
                {
                    "binding": request["binding"],
                    "started": time.time(),
                    "deadline": deadline_wall,
                    "source_sha256": request["source_sha256"],
                },
            )
        deadline = time.monotonic() + min(timeout, max(0, deadline_wall - time.time()))
        try:
            if time.monotonic() >= deadline:
                raise TimeoutError("external attempt expired before provisioning")
            driver.provision(deadline)
            result = driver.execute(request, deadline)
            if (
                not isinstance(result, dict)
                or result.get("binding") != request["binding"]
                or result.get("source_sha256") != request["source_sha256"]
            ):
                raise PolicyError("guest result is not bound to the exact candidate")
            response["result"] = result
        finally:
            response["cleanup"] = driver.cleanup()
            if response["cleanup"].get("cleanup") != "confirmed":
                raise IsolationUnavailable("external cleanup failed")
        return response


def _reap_job(config, directory, now, driver_factory):
    finished = directory / "finished.json"
    if finished.is_symlink():
        raise PolicyError("invalid cleanup marker")
    if finished.exists():
        if (
            not finished.is_file()
            or finished.stat().st_size > 1024
            or json.loads(finished.read_bytes())
            != {"job": directory.name, "cleanup": "confirmed", "remaining_resources": []}
        ):
            raise PolicyError("invalid cleanup marker")
        return None
    marker = directory / "started.json"
    if marker.is_symlink():
        raise PolicyError("invalid job marker")
    if not marker.exists():
        if (directory / "resources").exists():
            raise PolicyError("missing start record")
        return None
    if not marker.is_file() or marker.stat().st_size > MAX_WIRE:
        raise PolicyError("unexpected marker")
    record = json.loads(marker.read_bytes())
    deadline = record.get("deadline")
    if type(deadline) not in (int, float) or not math.isfinite(deadline) or deadline <= 0:
        raise PolicyError("invalid durable worker deadline")
    if now >= deadline:
        return driver_factory(config, directory.name).cleanup()
    return None


def reap_expired(config: SupervisorConfig, *, now=None, driver_factory=LibvirtDriver, budget=25):
    """Bound work between jobs. Resume after the last visited job to avoid starvation."""
    now = time.time() if now is None else now
    end = time.monotonic() + budget
    root = Path(config.value["state_root"])
    cursor = root / ".reaper-position"
    after = ""
    if cursor.is_file() and not cursor.is_symlink() and cursor.stat().st_size < 64:
        after = cursor.read_text(errors="replace").strip('"')
    jobs = sorted(
        (p for p in root.iterdir() if JOB.fullmatch(p.name)), key=lambda p: (p.name <= after, p.name)
    )
    results = []
    previous = None
    for directory in jobs:
        if previous and time.monotonic() >= end:
            _publish(cursor, previous, replace=True)
            results.append({"cleanup": "deferred", "reason": "sweep-budget"})
            break
        previous = directory.name
        try:
            if directory.is_symlink() or not directory.is_dir():
                continue
            result = _reap_job(config, directory, now, driver_factory)
            if result is not None:
                results.append(result)
        except Exception as exc:
            # One malformed record or failed driver must not suppress the rest of the sweep.
            results.append({"job": directory.name, "cleanup": "failed", "reason": type(exc).__name__})
    return results


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--reap-expired", action="store_true")
    args = parser.parse_args(argv)
    config = SupervisorConfig.load(args.config, args.digest)
    if args.reap_expired:
        results = reap_expired(config)
        print(canonical({"cleanup": results}).decode())
        if any(result.get("cleanup") != "confirmed" for result in results):
            raise SystemExit(1)
        return
    raw = sys.stdin.buffer.read(MAX_WIRE + 1)
    if len(raw) > MAX_WIRE:
        raise PolicyError("worker request exceeds byte budget")
    response = Supervisor(config).handle(json.loads(raw))
    sys.stdout.buffer.write(canonical(response) + b"\n")


if __name__ == "__main__":
    main()
