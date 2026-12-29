"""Interactive operator setup for one registered SSH island. Never called by HTTP."""

import argparse
import hashlib
import re
import shlex
import subprocess
import sys

from deploy import receiver, servers, sync, threat_install

PROJECT = receiver.PROJECT
# Reuse the reader's bounded, exclusive upload. Read the SSH account inside
# that same session. No account, password or key passes through the browser.
STAGE = threat_install.STAGE + "\nimport pwd,os\nprint(pwd.getpwuid(os.getuid()).pw_name)\n"
INSTALL = """import hashlib,os,stat,sys
from pathlib import Path
src,digest,operation,island,account=sys.argv[1:]
if os.geteuid()!=0 or sys.platform!='linux' or sys.version_info<(3,8):
    sys.exit('Linux administrator and Python 3.8+ required.')
if operation not in ('enable','disable'):
    sys.exit(1)
target=Path('/usr/local/sbin/eden-ssh-cooldown')
for parent in target.parents:
    meta=parent.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid or meta.st_mode & 0o022:
        sys.exit('Protected administrator directories required.')
fd=os.open(src,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_nlink!=1:
    sys.exit(1)
with os.fdopen(fd,'rb') as f: content=f.read(65537)
if len(content)>65536 or hashlib.sha256(content).hexdigest()!=digest:
    sys.exit('Transfer verification failed.')
if operation=='enable' and not target.exists():
    with target.open('xb') as script:
        script.write(content)
        script.flush()
        os.fsync(script.fileno())
        os.fchmod(script.fileno(),0o644)
meta=target.lstat()
if (not stat.S_ISREG(meta.st_mode) or meta.st_uid or meta.st_mode & 0o022
        or meta.st_nlink!=1 or meta.st_size!=len(content) or target.read_bytes()!=content):
    sys.exit('Existing helper differs. Review the installed version through independent access.')
args=[operation,island,account] if operation=='enable' else [operation,island]
exe='/usr/bin/python3'
os.execv(exe,[exe,'-I','-B',str(target),*args])
"""


def registered():
    result = {}
    try:
        if servers.read_record(PROJECT / ".local/coordinator/installed/release.json", 128 * 1024):
            result["coordinator"] = ("installed", sync.target())
    except FileNotFoundError:
        pass
    for p in servers.list_profiles(PROJECT):
        if p["kind"] == "ssh":
            result["server-" + p["id"]] = (p["generation"], p["target"])
    return result


def launch(island, spec, operation, package):
    if not sys.stdin.isatty() or operation not in ("enable", "disable") or registered().get(island) != spec:
        raise ValueError("Check the registered SSH island and use a local Terminal.")
    target = servers.ssh_target(spec[1])

    def ssh(command, tty=False):
        return [
            *sync.SSH_ARGV[:-2],
            "-S",
            "none",
            "-t" if tty else "-T",
            "-o",
            "PermitLocalCommand=no",
            "-o",
            "UpdateHostKeys=no",
            "--",
            target,
            shlex.join(command),
        ]

    result = subprocess.run(
        ssh(["/usr/bin/python3", "-I", "-c", STAGE]),
        input=package,
        capture_output=True,
        timeout=22,
        check=True,
    )
    name, account = result.stdout.decode("ascii").splitlines()
    if not re.fullmatch(r"/tmp/eden-reader-[a-zA-Z0-9_]{8}", name):
        raise ValueError("Unexpected temporary filename. Administrator step skipped.")
    try:
        if (
            not re.fullmatch("[a-z_][a-z0-9_-]{0,30}", account)
            or account == "root"
            or registered().get(island) != spec
        ):
            raise ValueError("An unchanged registration and a non-root account are required.")
        print("Verified target", island, "· SSH account", account, flush=True)
        args = [
            "/usr/bin/sudo",
            "--",
            "/usr/bin/python3",
            "-I",
            "-B",
            "-c",
            INSTALL,
            name,
            hashlib.sha256(package).hexdigest(),
            operation,
            island,
            account,
        ]
        subprocess.run(ssh(args, tty=True), check=True, timeout=240)
    finally:
        subprocess.run(ssh(["/usr/bin/unlink", name]), check=False, timeout=20)


def main(*, authorize=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="Validate the local package without SSH.")
    args = parser.parse_args()
    package = (PROJECT / "deploy/ssh_cooldown.py").read_bytes()
    if not 0 < len(package) <= 65536:
        raise ValueError("Invalid helper size.")
    for name, script in [("helper", package), ("stage", STAGE), ("install", INSTALL)]:
        compile(script, name, "exec")
    print("Island responses · SHA-256", hashlib.sha256(package).hexdigest())
    if args.prepare:
        print("Local validation only.")
        return
    if not sys.stdin.isatty():
        raise ValueError("Run Eden-Defense.command in Terminal.")
    options = registered()
    if not options:
        raise ValueError("No registered SSH island.")
    print("Registered SSH islands")
    for island in options:
        print("  ", island)
    key = input("Choose an island ID or press Return to exit. ").strip()
    if key not in options:
        return
    print(key, "·", options[key][1])
    print(
        "ENABLE installs a reviewed helper and private socket. DISABLE removes the socket and its policy."
    )
    print("Processes under the SSH account can request changes for the categories you enroll.")
    print("Choose existing Fail2ban jails or allow a start condition on selected nonessential jobs.")
    print("Use only with trusted accounts, a fixed protected SSH address and tested independent recovery.")
    print("Existing administrator access is required. No sudo rules or address exceptions are added.")
    answer = input("Type ENABLE or DISABLE followed by a space and the island ID. ").strip()
    if answer not in ("ENABLE " + key, "DISABLE " + key):
        return
    if answer == "ENABLE " + key:
        from deploy.approval import approve_install

        approve_install(
            PROJECT,
            "mitigation",
            {"island": key, "target": options[key], "helper": hashlib.sha256(package).hexdigest()},
            "Enroll response helper for " + key,
            authorize=authorize,
        )
    launch(key, options[key], answer.split()[0].lower(), package)


if __name__ == "__main__":
    try:
        main()
    except (OSError, EOFError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(
            str(error)
            if isinstance(error, ValueError)
            else "Setup unconfirmed. Verify the server through independent access. See docs/response.md."
        )
