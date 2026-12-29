"""Fixed, non-root installer. Invoked over the existing administrative SSH route."""

import base64
import hashlib
import grp
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import subprocess
import sys
import time

HOME = Path.home()
BASE = HOME / ".local/eden-watch"
NAME = "eden-watch.service"
UNIT = HOME / ".config/systemd/user" / NAME
PROGRAM = BASE / "watch.pyz"
SERVICE = """[Unit]
Description=Eden private coordinator observer
StartLimitIntervalSec=300
StartLimitBurst=8

[Service]
Type=exec
ExecStart=/usr/bin/python3 -I -B %h/.local/eden-watch/watch.pyz serve
Environment=PATH=/usr/bin:/bin
Restart=always
RestartSec=10
RuntimeDirectory=eden-watch
RuntimeDirectoryMode=0700
NoNewPrivileges=yes
RestrictAddressFamilies=AF_UNIX
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
UMask=0077
MemoryMax=96M
CPUQuota=12%
TasksMax=12
LimitCORE=0
StandardOutput=null
StandardError=null

[Install]
WantedBy=default.target
"""


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def check(path, folder=False):
    st = path.lstat()
    private_group = False
    if folder and path == HOME / ".config" and st.st_gid == os.getgid():
        group = grp.getgrgid(st.st_gid)
        private_group = (
            group.gr_name == pwd.getpwuid(os.getuid()).pw_name
            and set(group.gr_mem) <= {pwd.getpwuid(os.getuid()).pw_name}
            and all(p.pw_uid == os.getuid() for p in pwd.getpwall() if p.pw_gid == group.gr_gid)
        )
    if (
        st.st_uid != os.getuid()
        or st.st_mode & (0o002 if private_group else 0o022)
        or not (stat.S_ISDIR(st.st_mode) if folder else stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
    ):
        raise ValueError()


def directory(path):
    if path != HOME:
        directory(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
    check(path, True)


def publish(path, raw):
    if not os.path.lexists(path):
        with path.open("xb") as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
    check(path)
    if path.read_bytes() != raw:
        raise ValueError()


def run(*a):
    return subprocess.run(
        a, capture_output=True, timeout=20, check=True, stdin=subprocess.DEVNULL
    ).stdout.strip()


def control(*args):
    return run("/usr/bin/systemctl", "--user", *args)


def install(req):
    raw = base64.b64decode(req["package"], validate=True)
    if len(raw) > 65536 or digest(raw) != req["digest"]:
        raise ValueError()
    dashboard = req.get("dashboard")
    if (
        not isinstance(dashboard, str)
        or not dashboard.startswith("/")
        or len(dashboard) > 1024
        or any(part in ("", ".", "..") for part in dashboard.split("/")[1:])
        or any(not 32 <= ord(char) < 127 for char in dashboard)
    ):
        raise ValueError()
    snapshot = json.loads(Path(dashboard).read_text())
    if snapshot["mode"] != "read-only" or (time.time() - snapshot["at"]) > 660:
        raise ValueError()
    if (
        run("/usr/bin/loginctl", "show-user", pwd.getpwuid(os.getuid()).pw_name, "-p", "Linger", "--value")
        != b"yes"
    ):
        raise ValueError()
    if os.path.lexists(UNIT) and not os.path.lexists(PROGRAM):
        raise ValueError()
    directory(BASE / "devices")
    publish(BASE / "dashboard-path", dashboard.encode())
    directory(UNIT.parent)
    publish(PROGRAM, raw)
    realm = BASE / "realm"
    if not os.path.lexists(realm):
        publish(realm, secrets.token_hex(32).encode())
    check(realm)
    if not re.fullmatch(r"[a-f0-9]{64}", realm.read_text()):
        raise ValueError()
    new = not os.path.lexists(UNIT)
    publish(UNIT, SERVICE.encode())
    try:
        run("/usr/bin/systemd-analyze", "--user", "verify", str(UNIT))
        control("daemon-reload")
        control("enable", "--now", NAME)
        health = Path("/run/user") / str(os.getuid()) / "eden-watch/health.json"
        for _ in range(24):
            if health.is_file() and time.time() - json.loads(health.read_text())["at"] < 12:
                break
            time.sleep(0.5)
        else:
            raise ValueError()
        control("is-active", "--quiet", NAME)
        control("is-enabled", "--quiet", NAME)
    except Exception:
        if new:
            control("disable", "--now", NAME)
            if UNIT.read_bytes() == SERVICE.encode():
                UNIT.unlink()
                control("daemon-reload")
        raise
    return dict(running=True, realm=realm.read_text(), digest=digest(PROGRAM.read_bytes()))


def grant(req):
    """Append one restricted public key. Never rewrite, remove or relax existing logins."""
    import fcntl

    key = req["public"]
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key):
        raise ValueError()
    data = base64.b64decode(key.split()[1], validate=True)
    if not data.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20") or len(data) != 51:
        raise ValueError()
    check(PROGRAM)
    if digest(PROGRAM.read_bytes()) != req["digest"]:
        raise ValueError()
    control("is-active", "--quiet", NAME)
    path = HOME / ".ssh/authorized_keys"
    for folder in (HOME, path.parent, BASE):
        check(folder, True)
    check(path)
    line = (f'restrict,command="/usr/bin/python3 -I -B {PROGRAM} read" {key} eden-observer-v1\n').encode()
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_APPEND)
    with os.fdopen(fd, "r+b", buffering=0) as f:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prev = f.read(1048577)
        if len(prev) > 1048576 or (prev and not prev.endswith(b"\n")) or not prev.strip():
            raise ValueError()
        if key.encode() in prev:
            if line not in prev.splitlines(keepends=True) or prev.count(key.encode()) != 1:
                raise ValueError()
        else:
            if f.write(line) != len(line):
                raise ValueError()
            os.fsync(fd)
            f.seek(0)
            if f.read() != prev + line:
                raise ValueError()
    return dict(restricted=True, existing_preserved=True)


def manage(req):
    account = req.get("account")
    user = pwd.getpwuid(os.getuid())
    if (
        os.getuid() == 0
        or not isinstance(account, str)
        or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", account)
        or account == "root"
        or user.pw_name != account
        or HOME != Path(user.pw_dir)
        or HOME == Path("/")
        or not HOME.is_absolute()
        or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", part) for part in HOME.parts[1:])
    ):
        raise ValueError()
    group = grp.getgrgid(os.getgid())
    if (
        user.pw_gid != os.getgid()
        or group.gr_name != account
        or not set(group.gr_mem) <= {account}
        or any(p.pw_uid != os.getuid() for p in pwd.getpwall() if p.pw_gid == group.gr_gid)
    ):
        raise ValueError()
    os.umask(0o077)
    op = req["operation"]
    if op == "install":
        return install(req)
    if op == "grant":
        return grant(req)
    if req["realm"] != (BASE / "realm").read_text():
        raise ValueError()
    if op == "boot":
        return {"marker": digest(Path("/proc/sys/kernel/random/boot_id").read_bytes())[:16]}
    if op == "audit":
        sys.path.insert(0, str(PROGRAM))
        import attestation

        return attestation.audit(BASE.resolve(), req["checkpoint"])
    if op == "devices":
        return {
            "devices": [
                [p.name, not (p.parent / (p.name + ".revoked")).exists()]
                for p in (BASE / "devices").iterdir()
                if re.fullmatch("[0-9a-f]{64}", p.name)
            ]
        }
    if op == "suspend":
        publish(BASE / "suspended", b"observer access disabled\n")
        return {"suspended": True}
    if op == "resume":
        p = BASE / "suspended"
        check(p)
        if p.read_bytes() != b"observer access disabled\n":
            raise ValueError()
        p.unlink()
        return {"suspended": False}
    key = req["device"]
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError()
    path = BASE / "devices" / key
    revoked = path.with_name(key + ".revoked")
    if op == "revoke":
        check(path)
        publish(revoked, b"revoked\n")
        return dict(revoked=True)
    if op == "register":
        pem = req["pem"].encode()
        if (
            len(pem) > 512
            or digest(pem) != key
            or revoked.exists()
            or not re.fullmatch(
                rb"-----BEGIN PUBLIC KEY-----\n[A-Za-z0-9+/=\n]+\n-----END PUBLIC KEY-----\n?", pem
            )
        ):
            raise ValueError()
        publish(path, pem)
        return dict(registered=True)
    raise ValueError()
