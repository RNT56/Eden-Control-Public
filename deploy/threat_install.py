"""Mac launcher. Only an interactive INSTALL or REMOVE starts a remote change."""

import argparse
import hashlib
import io
import re
import shlex
import subprocess
import sys
import zipfile

from deploy import receiver, servers, sync

PROJECT = receiver.PROJECT
# Write the reviewed installer as the SSH user, without a shared writable name.
STAGE = """import os,sys,tempfile
data=sys.stdin.buffer.read(65537)
if len(data)>65536: sys.exit(1)
with tempfile.NamedTemporaryFile(dir='/tmp',prefix='eden-reader-',delete=False) as file:
    file.write(data)
print(file.name)
"""

# Copy verified bytes into a root-only temporary directory before execution.
# Never ask an administrator to execute a file the regular SSH user can replace.
VERIFY = """import hashlib,os,stat,subprocess,sys,tempfile
from pathlib import Path
src,digest,operation,account=sys.argv[1:]
fd=os.open(src,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
if not stat.S_ISREG(os.fstat(fd).st_mode): sys.exit(1)
with os.fdopen(fd,'rb') as f: content=f.read(65537)
if len(content)>65536 or hashlib.sha256(content).hexdigest()!=digest: sys.exit(1)
with tempfile.TemporaryDirectory(dir='/run') as work:
    package=Path(work)/'reader.pyz'
    package.write_bytes(content)
    sys.exit(subprocess.run(['/usr/bin/python3','-I',str(package),operation,account]).returncode)
"""


def archive():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as bundle:
        for name, path in (("__main__.py", "threat_reader.py"), ("guard_probe.py", "guard_probe.py")):
            value = (PROJECT / "deploy" / path).read_bytes()
            compile(value, name, "exec")
            bundle.writestr(zipfile.ZipInfo(name), value)
    code = stream.getvalue()
    if len(code) > 65536:
        raise ValueError("Reader package is too large.")
    return code


def ssh(tty=False):
    return [
        *sync.SSH_ARGV[:-2],
        "-t" if tty else "-T",
        "-o",
        "PermitLocalCommand=no",
        "-o",
        "UpdateHostKeys=no",
        "--",
        sync.target(),
    ]


def launch(operation, package):
    if operation not in ("install", "remove") or not sys.stdin.isatty():
        raise ValueError("Use the interactive Mac launcher.")
    servers.read_record(PROJECT / ".local/coordinator/installed/release.json", 128 * 1024)
    account = sync.target().split("@")[0]
    response = subprocess.run(
        [*ssh(), shlex.join(["/usr/bin/python3", "-I", "-c", STAGE])],
        input=package,
        capture_output=True,
        timeout=22,
        check=True,
    )
    name = response.stdout.decode("ascii").strip()
    if not re.fullmatch(r"/tmp/eden-reader-[a-zA-Z0-9_]{8}", name):
        raise ValueError("Unexpected temporary filename. Administrator step skipped.")
    try:
        verify = shlex.join(
            [
                "/usr/bin/sudo",
                "--",
                "/usr/bin/python3",
                "-I",
                "-c",
                VERIFY,
                name,
                hashlib.sha256(package).hexdigest(),
                operation,
                account,
            ]
        )
        subprocess.run([*ssh(True), verify], check=True, timeout=180)
    finally:
        subprocess.run([*ssh(), shlex.join(["/usr/bin/unlink", name])], timeout=20, check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="Verify the archive locally without SSH.")
    parser.add_argument(
        "--package",
        action="store_true",
        help="Write the reviewed installer for a separate Linux administrator.",
    )
    args = parser.parse_args()
    package = archive()
    print("Private log reader · SHA-256", hashlib.sha256(package).hexdigest())
    if args.prepare:
        print(len(package), "bytes. Local validation only.")
        return
    if args.package:
        directory = PROJECT / ".local/threats"
        if directory.is_symlink() or directory.parent.is_symlink():
            raise ValueError("Private directory required.")
        directory.parent.mkdir(mode=0o700, exist_ok=True)
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / "eden-log-reader.pyz"
        if path.is_symlink() or path.exists() and path.read_bytes() != package:
            raise ValueError("A different package already exists. Preserve or move it first.")
        if not path.exists():
            with path.open("xb") as file:
                file.write(package)
        print(path)
        return
    if not sys.stdin.isatty():
        raise ValueError("Use Eden-Threats.command in Terminal.")
    print("Coordinator · Optional Linux systemd reader")
    print(
        "INSTALL adds a restricted service and a private Unix socket for the configured observer account."
    )
    print("The reader can access the system journal and conventional logs. Only anonymous counts are sent.")
    print(
        "It opens no TCP port and changes no SSH, firewall, account groups, proxy or coordinator settings."
    )
    print("REMOVE stops and removes the reader. Both actions need your existing VPS administrator access.")
    print("Press Return to exit without connecting.")
    answer = input("Type INSTALL or REMOVE  ").strip()
    if answer not in ("INSTALL", "REMOVE"):
        return
    launch(answer.lower(), package)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(
            str(error)
            if isinstance(error, ValueError)
            else "Administrator action not confirmed. Check the VPS before retrying. See docs/threats.md for manual setup."
        )
