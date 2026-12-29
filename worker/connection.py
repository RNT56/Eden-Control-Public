"""Bounded SSH transport to a dedicated disposable-VM supervisor.

Loading configuration never connects. Qualification comes from protected operator
records and evidence, independently of any candidate or offline rehearsal.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile
import time
import uuid

from .runner import CommandRegistry, IsolationUnavailable, PolicyError, executable_digest, run_profile

CAPABILITIES = frozenset(
    {
        "disposable-vm",
        "no-host-mounts",
        "no-agent",
        "no-production-routes",
        "bounded-resources",
        "network-denied",
    }
)
MAX_SOURCE = 16 * 1024 * 1024
MAX_WIRE = 24 * 1024 * 1024
HEX64 = re.compile(r"[a-f0-9]{64}")
HEX40 = re.compile(r"[a-f0-9]{40}")
JOB = re.compile(r"[a-f0-9]{32}")


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _read_pinned(path: Path, digest: str, maximum=1024 * 1024) -> bytes:
    if (
        not HEX64.fullmatch(digest or "")
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > maximum
    ):
        raise PolicyError("invalid protected pinned file")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise PolicyError("protected file digest mismatch")
    return data


class ConnectionSpec:
    def __init__(self, value: dict, digest: str, qualification: dict):
        self.value = json.loads(json.dumps(value))
        self.digest = digest
        self.qualification = json.loads(json.dumps(qualification))

    @classmethod
    def load(cls, path, expected_digest: str, *, now=None):
        path = Path(path).resolve(strict=True)
        value = json.loads(_read_pinned(path, expected_digest))
        if value.get("schema") != "eden.worker-connection/v1" or value.get("enabled") is not True:
            raise IsolationUnavailable("external worker connection is not enabled")
        if value.get("driver") != "libvirt-qemu-guest-agent-v1":
            raise IsolationUnavailable("external VM driver is not supported")
        if value.get("synthetic_only") is not True:
            raise PolicyError("the initial external worker is restricted to approved synthetic data")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", value.get("host", "")):
            raise PolicyError("invalid supervisor hostname")
        if value.get("user") != "eden-worker":
            raise PolicyError("the reserved dedicated eden-worker supervisor user is required")
        if value["host"] in {"localhost", "0.0.0.0"} or value["host"].startswith("127."):
            raise IsolationUnavailable("the worker endpoint must be a sanctioned dedicated external host")
        if type(value.get("port")) is not int or not 1 <= value["port"] <= 65535:
            raise PolicyError("invalid SSH port")
        for field in ("ssh", "known_hosts", "identity", "qualification_file"):
            if not isinstance(value.get(field), str) or not Path(value[field]).is_absolute():
                raise PolicyError("connection paths must be absolute")
        if Path(value["ssh"]).resolve() != Path("/usr/bin/ssh").resolve():
            raise PolicyError("only the reviewed system SSH executable is supported")
        _read_pinned(Path(value["ssh"]), value.get("ssh_sha256"), maximum=32 * 1024 * 1024)
        host_key = (
            _read_pinned(Path(value["known_hosts"]), value.get("known_hosts_sha256"))
            .decode()
            .strip()
            .splitlines()
        )
        expected_host = (
            value["host"] if value["port"] == 22 else "[" + value["host"] + "]:" + str(value["port"])
        )
        if (
            len(host_key) != 1
            or len(host_key[0].split()) != 3
            or host_key[0].split()[0] != expected_host
            or host_key[0].split()[1] != "ssh-ed25519"
        ):
            raise PolicyError("a separate exact-host Ed25519 host-key pin is required")
        try:
            if len(base64.b64decode(host_key[0].split()[2], validate=True)) < 32:
                raise ValueError()
        except ValueError:
            raise PolicyError("invalid pinned supervisor host key") from None
        identity = Path(value["identity"])
        if identity.is_symlink() or not identity.is_file() or identity.stat().st_mode & 0o077:
            raise PolicyError("dedicated SSH identity must be a private regular file")
        qualification = json.loads(
            _read_pinned(Path(value["qualification_file"]), value.get("qualification_sha256"))
        )
        current = time.time() if now is None else now
        if (
            qualification.get("schema") != "eden.worker-qualification/v1"
            or qualification.get("mode") != "external-vm"
            or qualification.get("decision") != "accept"
        ):
            raise IsolationUnavailable(
                "offline or incomplete qualification cannot authorize an external worker"
            )
        if (
            qualification.get("connection_id") != value.get("connection_id")
            or qualification.get("supervisor_digest") != value.get("supervisor_digest")
            or qualification.get("supervisor_config_digest") != value.get("supervisor_config_digest")
        ):
            raise PolicyError("qualification belongs to another supervisor")
        if (
            not HEX64.fullmatch(value.get("supervisor_digest", ""))
            or not HEX64.fullmatch(value.get("supervisor_config_digest", ""))
            or not HEX64.fullmatch(value.get("image_digest", ""))
            or not HEX64.fullmatch(value.get("guest_runner_digest", ""))
        ):
            raise PolicyError("supervisor, image and guest runner must be pinned")
        if (
            qualification.get("image_digest") != value["image_digest"]
            or qualification.get("guest_runner_digest") != value["guest_runner_digest"]
        ):
            raise PolicyError("qualified image or guest runner changed")
        created, expires = qualification.get("created"), qualification.get("expires")
        if (
            type(created) not in (int, float)
            or type(expires) not in (int, float)
            or not 0 <= current - created <= 30 * 86400
            or not current < expires <= created + 30 * 86400
        ):
            raise IsolationUnavailable("external qualification is expired or has an invalid lifetime")
        required_checks = {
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
        }
        checks = qualification.get("checks")
        if (
            not isinstance(checks, dict)
            or set(checks) != required_checks
            or any(v is not True for v in checks.values())
        ):
            raise IsolationUnavailable("external qualification checks are incomplete")
        if not isinstance(qualification.get("operator"), str) or not qualification["operator"]:
            raise IsolationUnavailable("independent operator review is missing")
        evidence = qualification.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise IsolationUnavailable("external qualification evidence is missing")
        for item in evidence:
            if not isinstance(item, dict) or not Path(item.get("path", "")).is_absolute():
                raise PolicyError("qualification evidence requires protected absolute paths")
            _read_pinned(Path(item["path"]), item.get("sha256"), maximum=MAX_WIRE)
        limits = value.get("limits", {})
        if (
            type(limits.get("memory_mib")) is not int
            or not 512 <= limits["memory_mib"] <= 8192
            or type(limits.get("vcpus")) is not int
            or not 1 <= limits["vcpus"] <= 4
            or type(limits.get("disk_mib")) is not int
            or not 1024 <= limits["disk_mib"] <= 32768
        ):
            raise PolicyError("invalid external VM limits")
        return cls(value, expected_digest, qualification)


def capabilities(root=None) -> dict:
    """Static metadata only. Never claims a configured endpoint is reachable."""
    return {
        "connector": "ssh-disposable-libvirt-v1",
        "installed": True,
        "external_vm_available": False,
        "qualification": "required",
        "network": "denied",
        "automatic_dispatch": False,
        "prerequisites": [
            "dedicated external Linux supervisor",
            "pinned prepared guest image",
            "independent qualification evidence",
            "protected connection digest",
        ],
    }


def source_archive(workspace) -> bytes:
    root = Path(workspace).resolve(strict=True)
    if not root.is_dir() or root in (Path("/"), Path.home()):
        raise PolicyError("disposable source directory is required")
    output = io.BytesIO()
    total = 0
    paths = []
    for path in root.rglob("*"):
        if len(paths) >= 10000:
            raise PolicyError("source exceeds the entry budget")
        paths.append(path)
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for path in sorted(paths):
            relative = path.relative_to(root)
            if (
                any(
                    part in {".git", ".ssh", ".aws", ".codex", ".env", ".env.local", ".env.production"}
                    for part in relative.parts
                )
                or path.is_symlink()
                or not (path.is_dir() or path.is_file())
            ):
                raise PolicyError("source contains metadata, links or special files")
            if path.is_file():
                data, mode = _read_source_file(root, relative, MAX_SOURCE - total)
                total += len(data)
                if re.search(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----", data):
                    raise PolicyError("source contains a private-key marker")
                member = tarfile.TarInfo(relative.as_posix())
                member.size, member.mode, member.mtime = (
                    len(data),
                    0o755 if mode & 0o111 else 0o644,
                    0,
                )
                archive.addfile(member, io.BytesIO(data))
            if output.tell() > MAX_SOURCE:
                raise PolicyError("source archive metadata exceeds byte budget")
    result = output.getvalue()
    if len(result) > MAX_SOURCE:
        raise PolicyError("source archive exceeds byte budget")
    return result


def _read_source_file(root, relative, maximum):
    """Use descriptor-relative no-follow opens to prevent a path swap export."""
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in relative.parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as handle:
            before = os.fstat(handle.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > maximum:
                raise PolicyError("source file type or size exceeds the export policy")
            data = handle.read(maximum + 1)
            after = os.fstat(handle.fileno())
            if (
                len(data) > maximum
                or len(data) != before.st_size
                or after.st_size != before.st_size
                or after.st_mtime_ns != before.st_mtime_ns
            ):
                raise PolicyError("source changed during export")
            return data, before.st_mode
    finally:
        os.close(directory)


def validate_binding(binding):
    required = {"project", "task", "attempt", "run", "base", "candidate", "policy_digest"}
    if (
        not isinstance(binding, dict)
        or set(binding) != required
        or not all(isinstance(v, str) and 0 < len(v) <= 128 for v in binding.values())
    ):
        raise PolicyError("complete protected attempt binding is required")
    if (
        not HEX40.fullmatch(binding["base"])
        or not HEX40.fullmatch(binding["candidate"])
        or not HEX64.fullmatch(binding["policy_digest"])
    ):
        raise PolicyError("invalid pinned revision or policy digest")
    if not JOB.fullmatch(binding["attempt"]) or not JOB.fullmatch(binding["run"]):
        raise PolicyError("attempt and run must be unique opaque identifiers")


class SSHTransport:
    def __init__(self, spec: ConnectionSpec):
        self.spec = spec

    def request(self, request: dict, timeout: float) -> dict:
        value = self.spec.value
        # Revalidate the transport and host-key pins for every operation.
        if executable_digest(value["ssh"]) != value["ssh_sha256"]:
            raise PolicyError("SSH executable pin changed")
        _read_pinned(Path(value["known_hosts"]), value["known_hosts_sha256"])
        payload = canonical(request)
        if len(payload) > MAX_WIRE or not 0 < timeout <= 2790:
            raise PolicyError("transport budget exceeded")
        argv = [
            value["ssh"],
            "-F",
            "/dev/null",
            "-T",
            "-p",
            str(value["port"]),
            "-i",
            value["identity"],
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "UserKnownHostsFile=" + value["known_hosts"],
            "-o",
            "GlobalKnownHostsFile=/dev/null",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "ForwardAgent=no",
            "-o",
            "ClearAllForwardings=yes",
            "-o",
            "PermitLocalCommand=no",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "HostKeyAlgorithms=ssh-ed25519",
            "-o",
            "PasswordAuthentication=no",
            "-o",
            "KbdInteractiveAuthentication=no",
            "-o",
            "HostbasedAuthentication=no",
            "-o",
            "GSSAPIAuthentication=no",
            "-o",
            "PreferredAuthentications=publickey",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=2",
            value["user"] + "@" + value["host"],
            "/usr/local/libexec/eden-worker-supervisor",
        ]
        # Separate regular files avoid bidirectional pipe deadlocks and bound memory.
        import tempfile

        with (
            tempfile.TemporaryFile() as outgoing,
            tempfile.TemporaryFile() as incoming,
            tempfile.TemporaryFile() as errors,
        ):
            outgoing.write(payload)
            outgoing.seek(0)
            process = subprocess.Popen(
                argv,
                stdin=outgoing,
                stdout=incoming,
                stderr=errors,
                shell=False,
                env={"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": "/nonexistent"},
                start_new_session=True,
                close_fds=True,
            )
            deadline = time.monotonic() + timeout
            try:
                while process.poll() is None:
                    if (
                        time.monotonic() >= deadline
                        or os.fstat(incoming.fileno()).st_size > MAX_WIRE
                        or os.fstat(errors.fileno()).st_size > 65536
                    ):
                        raise TimeoutError(
                            "external supervisor response exceeded its budget; reconcile cleanup"
                        )
                    time.sleep(0.025)
                if process.returncode != 0:
                    raise IsolationUnavailable("external supervisor transport failed; reconcile cleanup")
                incoming.seek(0)
                response = incoming.read(MAX_WIRE + 1)
                if len(response) > MAX_WIRE:
                    raise PolicyError("external supervisor response exceeds byte budget")
                return json.loads(response)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=3)


class RemoteVMBackend:
    """One unique attempt per object. A timed-out execution is never resubmitted."""

    qualified = True
    capabilities = CAPABILITIES

    def __init__(self, spec: ConnectionSpec, binding: dict, *, source_digest: str, transport=None):
        validate_binding(binding)
        if not HEX64.fullmatch(source_digest or ""):
            raise PolicyError("a protected candidate source export digest is required")
        if (
            not isinstance(spec, ConnectionSpec)
            or spec.qualification.get("mode") != "external-vm"
            or spec.qualification.get("decision") != "accept"
        ):
            raise IsolationUnavailable("protected external qualification is required")
        self.spec, self.binding = spec, json.loads(json.dumps(binding))
        self.transport = transport if transport is not None else SSHTransport(spec)
        self.job = binding["attempt"]
        self.source_digest = source_digest
        self.used, self.last_cleanup = False, None

    def _request(self, operation, **fields):
        return {
            "schema": "eden.worker-rpc/v1",
            "operation": operation,
            "job": self.job,
            "nonce": uuid.uuid4().hex,
            "connection_id": self.spec.value["connection_id"],
            "supervisor_digest": self.spec.value["supervisor_digest"],
            "supervisor_config_digest": self.spec.value["supervisor_config_digest"],
            **fields,
        }

    def _validate_response(self, request, response):
        if not isinstance(response, dict) or any(
            response.get(key) != request[key]
            for key in (
                "schema",
                "operation",
                "job",
                "nonce",
                "connection_id",
                "supervisor_digest",
                "supervisor_config_digest",
            )
        ):
            raise PolicyError("external response identity or nonce mismatch")
        if response.get("error"):
            raise IsolationUnavailable("external supervisor rejected the operation")
        return response

    def execute(self, *, profile_id, registry_digest, profile, workspace, timeout_seconds):
        started = time.monotonic()
        deadline = time.time() + timeout_seconds
        if self.used:
            raise PolicyError("uncertain external operations require reconciliation, never rerun")
        if (
            profile.get("network") != "denied"
            or profile.get("capabilities")
            or not 0 < timeout_seconds <= 2700
            or profile.get("max_output_bytes", 0) > 2 * 1024 * 1024
        ):
            raise IsolationUnavailable(
                "this connector supports only bounded network-denied jobs with no external capabilities"
            )
        if deadline >= self.spec.qualification["expires"]:
            raise IsolationUnavailable("external qualification does not cover the complete attempt budget")
        source = source_archive(workspace)
        if hashlib.sha256(source).hexdigest() != self.source_digest:
            raise PolicyError("source tree differs from the protected candidate export")
        remaining = timeout_seconds - (time.monotonic() - started)
        if remaining <= 0:
            raise TimeoutError("candidate export exhausted the attempt budget")
        self.used = True
        request = self._request(
            "run",
            binding=self.binding,
            profile_id=profile_id,
            registry_digest=registry_digest,
            profile=profile,
            source_sha256=hashlib.sha256(source).hexdigest(),
            source=base64.b64encode(source).decode(),
            image_digest=self.spec.value["image_digest"],
            guest_runner_digest=self.spec.value["guest_runner_digest"],
            limits=self.spec.value["limits"],
            timeout_seconds=remaining,
            deadline=deadline,
        )
        response = self._validate_response(request, self.transport.request(request, remaining + 90))
        result = response.get("result", {})
        if (
            result.get("binding") != self.binding
            or result.get("source_sha256") != request["source_sha256"]
            or result.get("registry_digest") != registry_digest
            or result.get("profile") != profile_id
        ):
            raise PolicyError("guest result belongs to another candidate or profile")
        if (
            result.get("image_digest") != request["image_digest"]
            or result.get("guest_runner_digest") != request["guest_runner_digest"]
        ):
            raise PolicyError("guest result belongs to another qualified image")
        output = result.get("output")
        if (
            not isinstance(output, str)
            or len(output.encode()) > profile["max_output_bytes"]
            or hashlib.sha256(output.encode()).hexdigest() != result.get("output_sha256")
        ):
            raise PolicyError("guest output is unavailable, oversized or has an invalid digest")
        if (
            type(result.get("exit_code")) is not int
            or result.get("reason") not in {"completed", "timeout", "output-budget", "cancelled"}
            or result.get("result")
            != ("pass" if result["exit_code"] == 0 and result["reason"] == "completed" else "fail")
        ):
            raise PolicyError("invalid guest command result")
        self.last_cleanup = response.get("cleanup")
        return result

    def teardown(self):
        request = self._request("cleanup")
        response = self._validate_response(request, self.transport.request(request, 60))
        cleanup = response.get("cleanup", {})
        if (
            cleanup.get("cleanup") != "confirmed"
            or cleanup.get("remaining_resources") != []
            or cleanup.get("job") != self.job
        ):
            raise IsolationUnavailable("external VM teardown is unconfirmed")
        self.last_cleanup = cleanup
        return cleanup

    def cancel(self):
        # Only the owned, opaque attempt ID is sent. No arbitrary domain selector.
        return self.teardown()


def rehearse_offline(registry: CommandRegistry, profile_id: str, workspace, output) -> dict:
    """Run an existing reviewed fixture and write a non-promotable report."""
    result = run_profile(registry, profile_id, workspace, trusted_fixture=True)
    report = {
        "schema": "eden.worker-qualification/v1",
        "mode": "offline-fixture",
        "decision": "incomplete",
        "qualified": False,
        "created": time.time(),
        "result": result,
        "missing": [
            "provisioned external VM",
            "independent isolation evidence",
            "external teardown and recovery rehearsal",
        ],
    }
    with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as handle:
        handle.write(canonical(report) + b"\n")
    return report


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("capabilities")
    inspect = commands.add_parser("inspect")
    inspect.add_argument("--config", required=True)
    inspect.add_argument("--digest", required=True)
    for action in ("rehearse-offline", "run"):
        command = commands.add_parser(action)
        command.add_argument("--registry", required=True)
        command.add_argument("--registry-digest", required=True)
        command.add_argument("--profile", required=True)
        command.add_argument("--workspace", required=True)
        command.add_argument("--output", required=True)
        if action == "run":
            command.add_argument("--config", required=True)
            command.add_argument("--digest", required=True)
            command.add_argument("--binding", required=True)
            command.add_argument("--source-digest", required=True)
            command.add_argument("--budget-seconds", type=float, default=2700)
    args = parser.parse_args(argv)
    if args.action == "capabilities":
        print(canonical(capabilities()).decode())
        return
    if args.action == "inspect":
        spec = ConnectionSpec.load(args.config, args.digest)
        print(
            canonical(
                {
                    "configured": True,
                    "qualification_valid": True,
                    "connection_id": spec.value["connection_id"],
                    "endpoint_contacted": False,
                }
            ).decode()
        )
        return
    registry = CommandRegistry.load(args.registry, args.registry_digest)
    if args.action == "rehearse-offline":
        report = rehearse_offline(registry, args.profile, args.workspace, args.output)
        print(
            canonical(
                {"mode": report["mode"], "qualified": False, "fixture_result": report["result"]["result"]}
            ).decode()
        )
        return
    # This operator CLI has no polling loop, scheduling or coordinator credentials.
    # Individual approval belongs to the calling protected control plane.
    from .runner import run_isolated

    spec = ConnectionSpec.load(args.config, args.digest)
    binding = json.loads(Path(args.binding).read_bytes())
    backend = RemoteVMBackend(spec, binding, source_digest=args.source_digest)
    with os.fdopen(os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as handle:
        # Reserve the result path before authorizing any external compute.
        handle.write(
            canonical(
                {"schema": "eden.worker-dispatch/v1", "state": "pending", "attempt": binding["attempt"]}
            )
            + b"\n"
        )
        handle.flush()
        os.fsync(handle.fileno())
        result = run_isolated(
            registry,
            args.profile,
            args.workspace,
            backend=backend,
            attempt_budget_seconds=args.budget_seconds,
        )
        handle.seek(0)
        handle.truncate()
        handle.write(canonical(result) + b"\n")
        handle.flush()
        os.fsync(handle.fileno())
    print(
        canonical(
            {"result": result["result"], "cleanup": result["cleanup"], "attempt": binding["attempt"]}
        ).decode()
    )


if __name__ == "__main__":
    main()
