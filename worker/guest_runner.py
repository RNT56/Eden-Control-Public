"""Pinned root-owned harness installed in a prepared, networkless Linux guest.

This file is standalone because the supervisor invokes it with isolated Python.
Candidate code runs under a separate unprivileged UID. Only the external
supervisor can establish that the disposable VM was removed.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import resource
import selectors
import signal
import subprocess
import sys
import tarfile
import time

MAX_SOURCE = 16 * 1024 * 1024
MAX_WIRE = 24 * 1024 * 1024


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for data in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(data)
    return digest.hexdigest()


def relative(value):
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or ".." in path.parts
        or ".git" in path.parts
        or "\\" in value
        or "\0" in value
    ):
        raise ValueError("unsafe candidate path")
    return path


def extract_source(data: bytes, root: Path):
    if root.exists() or root.is_symlink():
        raise ValueError("guest workspace already exists")
    root.mkdir(mode=0o700, parents=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        members = archive.getmembers()
        if len(members) > 10000 or sum(item.size for item in members) > MAX_SOURCE:
            raise ValueError("guest archive exceeds budget")
        for member in members:
            path = relative(member.name)
            if not member.isfile():
                raise ValueError("guest archive must contain only regular files")
            destination = root.joinpath(*path.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, destination.open("xb") as output:
                while True:
                    block = source.read(65536)
                    if not block:
                        break
                    output.write(block)
            destination.chmod(0o755 if member.mode & 0o111 else 0o644)
    for path in [root, *root.rglob("*")]:
        os.chown(path, 10000, 10000)


def execute(request, root):
    profile = request["profile"]
    argv = profile["argv"]
    executable = Path(argv[0])
    if (
        not executable.is_absolute()
        or executable.is_symlink()
        and not executable.resolve().is_file()
        or file_digest(executable) != profile["executable_sha256"]
    ):
        raise ValueError("guest executable pin mismatch")
    if executable.resolve().is_relative_to(root):
        raise ValueError("guest tool cannot come from candidate source")
    cwd = root.joinpath(*relative(profile["cwd"]).parts).resolve(strict=True)
    if not cwd.is_relative_to(root):
        raise ValueError("guest working directory escapes workspace")
    timeout = request["timeout_seconds"]
    if type(timeout) not in (int, float) or not 0 < timeout <= 2700:
        raise ValueError("invalid guest deadline")
    maximum = profile["max_output_bytes"]
    if type(maximum) is not int or not 1 <= maximum <= 2 * 1024 * 1024:
        raise ValueError("invalid guest output budget")
    if profile["network"] != "denied" or profile.get("capabilities"):
        raise ValueError("guest profile requires unsupported capabilities")
    private = root / ".eden-private"
    private.mkdir(mode=0o700)
    os.chown(private, 10000, 10000)
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(private),
        "TMPDIR": str(private),
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    allowed = {"LANG", "LC_ALL", "TZ", "PYTHONHASHSEED", "NODE_ENV"}
    if any(
        key not in allowed or not isinstance(value, str)
        for key, value in profile.get("environment", {}).items()
    ):
        raise ValueError("guest environment is not protected")
    env.update(profile.get("environment", {}))

    def restrict():
        os.umask(0o077)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
        resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
        resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
        cpu = math.ceil(timeout) + 1
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        memory = request["limits"]["memory_mib"] * 1024 * 1024 // 2
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        os.setgroups([])
        os.setgid(10000)
        os.setuid(10000)

    output = bytearray()
    reason = "completed"
    started = time.monotonic()
    process = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        close_fds=True,
        preexec_fn=restrict,
    )
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map() or process.poll() is None:
                if time.monotonic() - started >= timeout:
                    reason = "timeout"
                    break
                for key, _ in selector.select(0.025):
                    block = os.read(key.fileobj.fileno(), 65536)
                    if not block:
                        selector.unregister(key.fileobj)
                        continue
                    remaining = maximum - len(output)
                    output.extend(block[:remaining])
                    if len(block) > remaining:
                        reason = "output-budget"
                        break
                if reason != "completed":
                    break
                if not selector.get_map():
                    time.sleep(0.025)
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=3)
        process.stdout.close()
    text = bytes(output).decode("utf-8", errors="replace")
    return {
        "schema": "eden.command-result/v1",
        "profile": request["profile_id"],
        "registry_digest": request["registry_digest"],
        "binding": request["binding"],
        "source_sha256": request["source_sha256"],
        "image_digest": request["image_digest"],
        "guest_runner_digest": request["guest_runner_digest"],
        "exit_code": process.returncode,
        "reason": reason,
        "result": "pass" if reason == "completed" and process.returncode == 0 else "fail",
        "output": text,
        "output_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "boundary": "external-libvirt-vm",
        "tool_version": profile["tool_version"],
    }


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if os.getuid() != 0 or argv != ["/run/eden/request.json"]:
        raise ValueError("guest harness requires the protected root-owned request path")
    location = Path(argv[0])
    if location.is_symlink() or location.stat().st_uid != 0 or location.stat().st_size > MAX_WIRE:
        raise ValueError("guest request is not protected")
    request = json.loads(location.read_bytes())
    if file_digest(__file__) != request["guest_runner_digest"]:
        raise ValueError("guest harness digest mismatch")
    data = base64.b64decode(request["source"], validate=True)
    if len(data) > MAX_SOURCE or hashlib.sha256(data).hexdigest() != request["source_sha256"]:
        raise ValueError("guest source digest mismatch")
    root = Path("/work") / request["job"]
    # Opaque identifiers are checked independently inside the guest.
    import re

    if not re.fullmatch(r"[a-f0-9]{32}", request["job"]):
        raise ValueError("invalid guest job identifier")
    extract_source(data, root)
    result = execute(request, root)
    with os.fdopen(
        os.open("/run/eden/result.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
    ) as handle:
        handle.write(canonical(result))


if __name__ == "__main__":
    main()
