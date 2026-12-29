"""Linux-only administrator installer for the optional local log summary socket."""

import grp
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import zipfile

DIRECTORY = Path("/usr/local/lib/eden-log-reader")
UNIT_DIR = Path("/etc/systemd/system")
SOCKET = "eden-log-reader.socket"
SERVICE = "eden-log-reader@.service"
PATH = Path("/run/eden-log-reader.sock")
SCRIPT = "guard_probe.py"
MARKER = "# Eden-Control private log reader v1\n"


def units(account, groups):
    if (
        not re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", account)
        or not groups
        or not set(groups) <= {"adm", "systemd-journal"}
    ):
        raise ValueError("Check the existing observer account and log groups.")
    return {
        SOCKET: MARKER
        + f"""[Unit]
Description=Eden private log summary socket

[Socket]
ListenStream={PATH}
SocketUser={account}
SocketMode=0600
Accept=yes
MaxConnections=1
RemoveOnStop=yes

[Install]
WantedBy=sockets.target
""",
        SERVICE: MARKER
        + f"""[Unit]
Description=Eden private log summary stream
PartOf={SOCKET}
CollectMode=inactive-or-failed

[Service]
Type=exec
ExecStart=/usr/bin/python3 -I -B -u {DIRECTORY}/{SCRIPT} --service
StandardInput=socket
StandardOutput=socket
StandardError=null
DynamicUser=yes
User=eden-log-reader
SupplementaryGroups={" ".join(groups)}
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ProtectHome=yes
PrivateDevices=yes
PrivateTmp=yes
PrivateNetwork=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_UNIX
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
RestrictNamespaces=yes
UMask=0077
MemoryMax=96M
CPUQuota=15%
TasksMax=12
LimitCORE=0
RuntimeMaxSec=960
""",
    }


def ctl(*args):
    subprocess.run(["/usr/bin/systemctl", *args], check=True, timeout=35)


def _trusted(path):
    meta = path.lstat()
    return meta.st_uid == 0 and not meta.st_mode & 0o022 and not stat.S_ISLNK(meta.st_mode)


def _create(path, raw):
    with path.open("xb") as file:
        os.fchmod(file.fileno(), 0o644)
        file.write(raw)


def install(account, groups, probe):
    files = units(account, groups)
    for path in (DIRECTORY, PATH, *(UNIT_DIR / name for name in files)):
        if path.exists() or path.is_symlink():
            raise ValueError("Existing reader or conflicting files. No changes were made.")
    if not _trusted(UNIT_DIR) or not _trusted(DIRECTORY.parent):
        raise ValueError("Administrator-owned installation directories required.")
    created = []
    DIRECTORY.mkdir(mode=0o755)
    try:
        DIRECTORY.chmod(0o755)
        for path, raw in [
            (DIRECTORY / SCRIPT, probe),
            *((UNIT_DIR / name, content.encode()) for name, content in files.items()),
        ]:
            _create(path, raw)
            created.append(path)
        subprocess.run(
            ["/usr/bin/systemd-analyze", "verify", str(UNIT_DIR / SOCKET), str(UNIT_DIR / SERVICE)],
            timeout=30,
            check=True,
        )
        ctl("daemon-reload")
        ctl("enable", "--now", SOCKET)
        ctl("is-active", "--quiet", SOCKET)
    except BaseException:
        if UNIT_DIR / SOCKET in created:
            subprocess.run(["/usr/bin/systemctl", "disable", "--now", SOCKET], check=False, timeout=30)
        for path in reversed(created):
            path.unlink()
        DIRECTORY.rmdir()
        ctl("daemon-reload")
        raise


def remove(account):
    if not _trusted(DIRECTORY) or set(DIRECTORY.iterdir()) != {DIRECTORY / SCRIPT}:
        raise ValueError("Unknown reader directory. Check it manually.")
    for name in (SOCKET, SERVICE):
        file = UNIT_DIR / name
        if not _trusted(file) or not file.read_text().startswith(MARKER):
            raise ValueError("Unknown service. No files removed.")
    if ("\nSocketUser=" + account + "\n") not in (UNIT_DIR / SOCKET).read_text():
        raise ValueError("Wrong observer account.")
    ctl("disable", "--now", SOCKET)
    ctl("stop", "eden-log-reader@*.service")
    for path in (UNIT_DIR / SOCKET, UNIT_DIR / SERVICE, DIRECTORY / SCRIPT):
        path.unlink()
    DIRECTORY.rmdir()
    ctl("daemon-reload")


def main():
    if (
        len(sys.argv) != 3
        or sys.argv[1] not in ("install", "remove")
        or not sys.platform.startswith("linux")
        or os.geteuid() != 0
        or sys.version_info < (3, 8)
    ):
        raise ValueError("Run as a Linux administrator with Python 3.8+ and an existing SSH account.")
    _, operation, account = sys.argv
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", account) or pwd.getpwnam(account).pw_uid == 0:
        raise ValueError("An existing non-root account is required.")
    if operation == "remove":
        remove(account)
        print("Private reader removed. Host logs were left intact.")
        return
    groups = []
    for group in ("systemd-journal", "adm"):
        try:
            grp.getgrnam(group)
            groups.append(group)
        except KeyError:
            pass
    with zipfile.ZipFile(sys.argv[0]) as bundle:
        probe = bundle.read(SCRIPT)
    install(account, groups, probe)
    print("Private socket ready. The service reads only while connected. Use the shield in Eden to start.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(
            str(error)
            if isinstance(error, ValueError)
            else "Reader setup was not confirmed. Check the service and administrator access."
        )
