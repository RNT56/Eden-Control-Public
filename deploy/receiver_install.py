"""Explicit operator-only switch. Importing this module never touches the network."""

import argparse
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import time

from deploy import receiver as rx, servers, sync

HOST = sync.COORDINATOR_IP
VOLUME = "eden-receiver-private"
NETWORK = "eden-receiver-network"
TAG = "io.eden.receiver=v1"
BASE = rx.PROJECT / ".local/receiver"


def archive():
    # Build locally for the registered amd64 VPS. No Docker daemon, VM, build
    # context or third-party dependency is needed on the operator computer.
    with tempfile.TemporaryDirectory() as work:
        binary = Path(work) / "receiver"
        subprocess.run(
            [
                "go",
                "build",
                "-buildvcs=false",
                "-trimpath",
                "-ldflags=-s -w",
                "-o",
                str(binary),
                "receiver/main.go",
            ],
            cwd=rx.PROJECT,
            env=dict(
                os.environ,
                GOOS="linux",
                GOARCH="amd64",
                CGO_ENABLED="0",
                GOTOOLCHAIN="local",
                GOTELEMETRY="off",
                GOCACHE=str(rx.PROJECT / ".local/go-cache"),
            ),
            timeout=180,
            check=True,
        )
        raw = binary.read_bytes()
        if raw[:4] != b"\x7fELF" or raw[18:20] != b">\x00":
            raise ValueError("Unexpected Linux architecture")
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for name, value, mode in [
            ("receiver", raw, 0o555),
            ("observer.pyz", rx.bundle(), 0o444),
            ("state", None, 0o700),
            ("state/.eden", b"1", 0o600),
        ]:
            entry = tarfile.TarInfo(name)
            entry.mode = mode
            if name.startswith("state"):
                entry.uid = entry.gid = 10001
            if value is None:
                entry.type = tarfile.DIRTYPE
                tar.addfile(entry)
            else:
                entry.size = len(value)
                tar.addfile(entry, io.BytesIO(value))
    return stream.getvalue()


def ssh(command, data=b""):
    # All remote arguments are constants or identifiers with strict formats.
    result = subprocess.run(
        [
            *sync.SSH_ARGV[:-2],
            "-T",
            "-o",
            "PermitLocalCommand=no",
            "-o",
            "UpdateHostKeys=no",
            "--",
            sync.target(),
            command,
        ],
        input=data,
        capture_output=True,
        check=True,
        timeout=120,
    )
    return result.stdout.decode().strip()


def installed():
    value = ssh(
        "docker ps -a --no-trunc --filter name='^/eden-receiver$' --format '{{.ID}} {{.State}} {{.Label \"io.eden.receiver\"}}'"
    )
    if not value:
        return None
    match = re.fullmatch(r"([a-f0-9]{64}) (running|created|exited|restarting|dead|paused) v1", value)
    if not match:
        raise ValueError("Conflicting service name. No changes were made.")
    return match.groups()


def create():
    artifact = archive()
    if ssh("docker volume ls -q --filter name='^eden-receiver-private$'") or ssh(
        "docker network ls --filter name='^eden-receiver-network$' --format '{{.Name}}'"
    ):
        raise ValueError(
            "Existing receiver resources need operator review. No existing data will be reused."
        )
    image = ssh("docker image import --change 'LABEL " + TAG + "' -", artifact)
    if not re.fullmatch("sha256:[0-9a-f]{64}", image):
        raise ValueError("Unexpected image ID")
    ssh("docker volume create --label " + TAG + " " + VOLUME)
    ssh("docker network create --label " + TAG + " " + NETWORK)
    identifier = ssh(
        "docker create --name eden-receiver --label "
        + TAG
        + " --network "
        + NETWORK
        + " --publish 0.0.0.0:9443:9443/tcp --read-only --user 10001:10001"
        + " --cap-drop ALL --security-opt no-new-privileges=true --cpus=0.35 --pids-limit=64"
        + " --memory=192m --memory-swap=192m --env GOMEMLIMIT=112MiB --env GOMAXPROCS=2"
        + " --log-driver local --log-opt max-size=1m --log-opt max-file=2"
        + " --mount type=volume,source="
        + VOLUME
        + ",target=/state "
        + image
        + " /receiver serve /state "
        + HOST
        + " 0.0.0.0:9443 /observer.pyz"
    )
    if not re.fullmatch("[a-f0-9]{64}", identifier):
        raise ValueError("Unexpected receiver ID")
    return identifier


def stop(identifier):
    ssh("docker update --restart=no " + identifier)
    ssh("docker stop --time 10 " + identifier)
    if installed() != (identifier, "exited"):
        raise ValueError("Stop was not confirmed. Inspect the receiver on the VPS.")


def change(enable):
    # A local receipt is required even for an explicitly requested remote operation.
    servers.read_record(rx.PROJECT / ".local/coordinator/installed/release.json")
    if BASE.is_symlink() or BASE.parent.is_symlink():
        raise ValueError("Invalid local storage")
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = BASE / "enabled.json"
    old = servers.read_record(file, 4096) if file.exists() else {}
    state = installed()
    if state and state[0] != old.get("container"):
        raise ValueError("Receiver ownership cannot be confirmed.")
    if not enable:
        if state and state[1] != "exited":
            stop(state[0])
        servers.write_record(file, dict(old, enabled=False))
        return
    if not state and old.get("container"):
        raise ValueError(
            "Previously bound receiver is missing. Inspect the installation before continuing."
        )
    if state and old.get("bundle") != rx.fingerprint(rx.bundle()):
        raise ValueError("Observer package changed. Review the installed receiver before replacing it.")
    identifier = state[0] if state else create()
    initial = dict(
        enabled=False, container=identifier, host=HOST, port=rx.PORT, bundle=rx.fingerprint(rx.bundle())
    )
    if not state:
        servers.write_record(file, initial)
    started = not state or state[1] != "running"
    try:
        if started:
            ssh("docker start " + identifier)
        for attempt in range(10):
            try:
                status = rx.remote({"action": "status"})
                break
            except rx.TRANSPORT_ERRORS:
                if attempt == 9:
                    raise
                time.sleep(1)
        if (
            not status.get("ok")
            or status.get("bundle") != initial["bundle"]
            or not re.fullmatch("[a-f0-9]{64}", status["certificate"])
            or old.get("certificate", status["certificate"]) != status["certificate"]
        ):
            raise ValueError("Receiver identity verification failed.")
        ssh("docker update --restart=unless-stopped " + identifier)
        servers.write_record(file, dict(initial, enabled=True, certificate=status["certificate"]))
    except BaseException:
        if started:
            print("Startup could not be verified. Stopping only the new receiver.")
            stop(identifier)
        raise


def main(*, authorize=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prepare",
        action="store_true",
        help="Validate the local image archive without contacting any host",
    )
    args = parser.parse_args()
    if args.prepare:
        print("Prepared local Linux/amd64 archive ·", len(archive()), "bytes. No transfer or start.")
        return
    if not sys.stdin.isatty():
        raise ValueError("Use the interactive launcher.")
    current = bool(rx.read_config(rx.PROJECT))
    print("Eden receiver · Coordinator ·", "enabled locally" if current else "off locally")
    print("ENABLE publishes an authenticated HTTPS receiver on TCP 9443 across the VPS's IPv4 interfaces.")
    print("Docker adds host firewall rules. Treat the port as public unless restricted at the provider.")
    print(
        "Each device retains 577 health points at most, its two latest inventories and a registration until revoked."
    )
    print(
        "The console stays local. Proxy and SSH settings, the coordinator and provider firewall stay unchanged."
    )
    print("DISABLE stops the receiver and preserves device registrations and data for another start.")
    answer = input("Type ENABLE or DISABLE, or press Return to leave unchanged  ").strip()
    if answer not in ("ENABLE", "DISABLE"):
        return
    if answer == "DISABLE" and not (BASE / "enabled.json").exists():
        print("No receiver configured. Nothing changed.")
        return
    if answer == "ENABLE":
        from deploy.approval import approve_install

        approve_install(
            rx.PROJECT,
            "servers",
            {"receiver": "coordinator", "port": rx.PORT},
            "Open the public enrollment receiver on the coordinator at TCP port " + str(rx.PORT),
            authorize=authorize,
        )
    change(answer == "ENABLE")
    print(
        "Receiver ready. Open + → One command."
        if answer == "ENABLE"
        else "Receiver stopped. Access is off."
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(
            str(error)
            if isinstance(error, ValueError)
            else "Receiver change not confirmed. Check the named service and SSH connection before retrying."
        )
