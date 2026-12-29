"""Coordinator monitoring rollout. Only explicitly named administrative commands use the operator's normal key."""

import argparse
import base64
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import zipfile

from deploy import servers, sync, threat_install

ROOT = Path(__file__).resolve().parents[1]
HEX = re.compile("[a-f0-9]{64}")


def directory(project=ROOT):
    return Path(project) / ".local/security"


def configured(project: Path = ROOT) -> bool:
    return any(
        os.path.lexists(directory(project) / f)
        for f in ("installation.json", "observer.json", "observer", "device.json")
    )


def private(root):
    for p in (root.parent, root):
        p.mkdir(mode=0o700, exist_ok=True)
        s = p.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_mode & 0o077 or s.st_uid != os.getuid():
            raise ValueError()


def bundle():
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name in ("watch", "guard_probe", "probe", "attestation"):
            raw = (ROOT / "deploy" / (name + ".py")).read_bytes()
            compile(raw, name, "exec")
            arcname = "__main__.py" if name == "watch" else name + ".py"
            archive.writestr(zipfile.ZipInfo(arcname), raw, compress_type=zipfile.ZIP_DEFLATED)
    data = output.getvalue()
    if len(data) > 65536:
        raise ValueError()
    return data


def admin(operation, **values):
    if not servers.read_record(ROOT / ".local/coordinator/installed/release.json", 128 * 1024)["canary_id"]:
        raise ValueError()
    req = dict(operation=operation, account=sync.target().split("@", 1)[0], **values)
    if operation == "install":
        if not sync.COORDINATOR_DASHBOARD:
            raise ValueError("Configure the coordinator dashboard path")
        req["dashboard"] = sync.COORDINATOR_DASHBOARD
    source = (ROOT / "deploy/watch_install.py").read_text()
    source += "\nprint(json.dumps(manage(" + repr(req) + ")))\n"
    return servers._exchange(
        [*threat_install.ssh()[:-2], "-S", "none", *threat_install.ssh()[-2:], "/usr/bin/python3 -I -B -"],
        source.encode(),
        60,
        8192,
    )


def address(value):
    ip = ipaddress.ip_address(value)
    if (
        not any(
            ip in ipaddress.ip_network(cidr)
            for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")
        )
        or "%" in value
    ):
        raise ValueError("An existing private management address is required.")
    return str(ip)


def receipt(project=ROOT):
    data = servers.read_record(directory(project) / "observer.json", 4096)
    if not data.get("restricted") or not HEX.fullmatch(data["realm"]):
        raise ValueError()
    return data


def ssh(project, command, *, candidate=None):
    info = receipt(project) if candidate is None else candidate
    account, host = sync.target().split("@", 1)
    route = address(info["private"]) if info.get("private") else host
    key = directory(project) / "observer"
    s = key.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise ValueError()
    if command not in ("health", "dashboard", "minutes", "stream", "approve") and not re.fullmatch(
        "links [a-f0-9]{64}", command
    ):
        raise ValueError()
    return [
        "ssh",
        "-F",
        "/dev/null",
        "-T",
        "-S",
        "none",
        "-i",
        str(key),
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "IdentityAgent=none",
        "-o",
        "ControlMaster=no",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "HostKeyAlias=" + host,
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ForwardAgent=no",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "ServerAliveInterval=10",
        "-o",
        "ServerAliveCountMax=2",
        "--",
        account + "@" + route,
        command,
    ]


def read(project, command, *, limit=4096, candidate=None, body=b"\n", timeout=16):
    return servers._exchange(ssh(project, command, candidate=candidate), body, min(16, timeout), limit)


def test_route(candidate):
    health = read(ROOT, "health", candidate=candidate)
    snapshot = read(ROOT, "dashboard", candidate=candidate, limit=sync.MAX_BYTES)
    sync.validate(snapshot)
    if not -5 <= time.time() - health["at"] < 25:
        raise ValueError("Observer is stale.")
    return health


def recovery():
    """Compare the active boot from two user-selected paths. Never alter login permissions."""
    if not sys.stdin.isatty():
        raise ValueError("Recovery drill needs Terminal.")
    realm = receipt()["realm"]
    print("Use an independent provider console or rescue path. Keep your normal SSH session open.")
    print("In a working administrator shell on the running VPS, run")
    print("id -u && sha256sum /proc/sys/kernel/random/boot_id | cut -c 1-16")
    print("Only continue if the first line is 0. No passwords, keys or tokens are needed here.")
    value = input("Enter the second line or press Return to cancel  ").strip()
    if not re.fullmatch("[0-9a-f]{16}", value):
        raise ValueError()
    match = admin("boot", realm=realm)["marker"] == value
    if match:
        servers.write_record(
            directory() / "recovery.json", dict(realm=realm, marker=value, at=int(time.time()))
        )
    return {"same_boot": match, "access_changes": False}


def audit():
    path = directory() / "checkpoint.json"
    checkpoint = servers.read_record(path, 4096)["head"] if path.exists() else None
    return admin("audit", realm=receipt()["realm"], checkpoint=checkpoint)


def install():
    root = directory()
    private(root)
    raw = bundle()
    fingerprint = hashlib.sha256(raw).hexdigest()
    result = admin("install", package=base64.b64encode(raw).decode(), digest=fingerprint)
    if result["digest"] != fingerprint or not result["running"] or not HEX.fullmatch(result["realm"]):
        raise ValueError()
    servers.write_record(root / "installation.json", result)
    return dict(installed=True, verified=True)


def grant():
    root = directory()
    private(root)
    entry = servers.read_record(root / "installation.json")
    key = root / "observer"
    if not os.path.lexists(key) and not os.path.lexists(str(key) + ".pub"):
        subprocess.run(
            [
                "/usr/bin/ssh-keygen",
                "-q",
                "-t",
                "ed25519",
                "-C",
                "eden-observer-v1",
                "-N",
                "",
                "-f",
                str(key),
            ],
            stdin=subprocess.DEVNULL,
            timeout=10,
            check=True,
        )
    public = " ".join((root / "observer.pub").read_text().split()[:2])
    if not admin("grant", public=public, digest=entry["digest"])["restricted"]:
        raise ValueError()
    candidate = dict(entry, restricted=True)
    if os.path.lexists(root / "observer.json"):
        current = receipt()
        if current["realm"] != entry["realm"]:
            raise ValueError()
        candidate.update(private=current.get("private"))
    status = test_route(candidate)
    servers.write_record(root / "observer.json", candidate)
    return dict(restricted=True, health=status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "op",
        choices=[
            "install",
            "grant",
            "status",
            "private",
            "original",
            "recovery",
            "audit",
            "devices",
            "suspend",
            "resume",
            "revoke",
        ],
    )
    parser.add_argument("value", nargs="?")
    args = parser.parse_args()
    if args.op == "install":
        return install()
    if args.op == "grant":
        return grant()
    current = receipt()
    realm = current["realm"]
    if args.op == "status":
        return test_route(current)
    if args.op in ("private", "original"):
        current["private"] = address(args.value) if args.op == "private" else None
        health = test_route(current)
        servers.write_record(directory() / "observer.json", current)
        return health
    if args.op == "audit":
        return audit()
    if args.op == "recovery":
        return recovery()
    if args.op == "revoke":
        if not HEX.fullmatch(args.value or ""):
            raise ValueError()
        return admin("revoke", realm=realm, device=args.value)
    return admin(args.op, realm=realm)


if __name__ == "__main__":
    try:
        print(json.dumps(main()))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(
            "Eden could not verify this operation. Check the existing route and service. "
            + type(error).__name__
        )
