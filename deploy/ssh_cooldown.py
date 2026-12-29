"""Island response helper with an optional, local-only systemd socket.

Run on the server only, via a protected administrator copy. See docs/response.md.
"""

import fcntl
import hashlib
from contextlib import contextmanager
from datetime import datetime
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import socket
import stat
import struct
import subprocess
import sys
import time

PROGRAM = Path("/usr/local/sbin/eden-ssh-cooldown")
RUNTIME = Path("/run/eden-ssh-cooldown")
LEASE = RUNTIME / "active.json"
CLIENT = "/usr/bin/fail2ban-client"
PYTHON = "/usr/bin/python3"
CONFIG = Path("/etc/eden-ssh-cooldown.json")
UNITS = Path("/etc/systemd/system")
SOCKET = "eden-ssh-cooldown.socket"
SERVICE = "eden-ssh-cooldown@.service"
ENDPOINT = "/run/eden-ssh-cooldown.sock"
CTL = "/usr/bin/systemctl"
BEAT = RUNTIME / "verified"
PENDING = RUNTIME / "pending"
ERRORS = (OSError, ValueError, subprocess.SubprocessError)
HEX = re.compile("[0-9a-f]{24}")
KINDS = ("ssh", "firewall", "bans", "sudo", "web", "rate", "login")
HOLDS = ("sudo", "login")
DEFAULT = ("ssh", "sshd")
PURPOSE = {
    "ssh": "SSH failures · sshd",
    "firewall": "Firewall drops · existing firewall jail",
    "bans": "Fail2ban surges · existing repeat-offender or service jail",
    "sudo": "Sudo denials · hold a nonessential privileged job",
    "web": "Web 401/403 · existing web authentication jail",
    "rate": "HTTP 429 · existing rate-limit jail",
    "login": "SSH login after failures · hold a sensitive deployment job",
}


def valid_target(kind, name):
    if kind not in KINDS or type(name) is not str:
        return False
    if kind in HOLDS:
        return bool(
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}\.service", name)
            and not name.lower().startswith(
                (
                    "eden-",
                    "systemd-",
                    "ssh",
                    "network",
                    "ufw",
                    "firewall",
                    "nftables",
                    "fail2ban",
                    "rescue",
                    "emergency",
                    "sudo",
                )
            )
        )
    if kind == "ssh":
        return name == "sshd"
    return bool(
        re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,47}", name)
        and (kind == "bans" or name.lower() != "sshd")
    )


def run(*args):
    return subprocess.run(
        list(args),
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
        cwd="/",
        timeout=8,
    ).stdout.strip()


def current(jail="sshd"):
    value = run(CLIENT, "get", jail, "bantime")
    if not re.fullmatch(rb"-?[0-9]{1,10}", value):
        raise ValueError("Unrecognized base ban duration.")
    return int(value)


def proposed(old, kind="ssh"):
    if not 0 < old < 900:
        raise ValueError(
            "Keep the existing policy. Only positive base durations below 900 seconds qualify."
        )
    # Smaller steps for services that already reject or throttle requests.
    divisor = {"ssh": 1, "bans": 1, "web": 2, "firewall": 4, "rate": 4}[kind]
    return min(old + (old + divisor - 1) // divisor, 900)


def change(seconds, jail="sshd"):
    run(CLIENT, "set", jail, "bantime", str(seconds))
    if current(jail) != seconds:
        raise ValueError("Fail2ban did not confirm the requested value.")


def marker(kind):
    if kind not in HOLDS:
        raise ValueError()
    return RUNTIME / (kind + ".hold")


def condition(kind, name):
    if not valid_target(kind, name):
        raise ValueError()
    file = UNITS / (name + ".d") / ("90-eden-" + kind + ".conf")
    return file, "[Unit]\nConditionPathExists=!" + str(marker(kind)) + "\n"


def owned(path, *, directory=False):
    info = path.lstat()
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not check(info.st_mode)
        or info.st_uid
        or info.st_mode & 0o022
        or not directory
        and (info.st_nlink != 1 or info.st_size > 128 * 1024)
    ):
        raise ValueError("An administrator-owned, unmodified path is required.")


def job_identity(kind, name, *, installed=True):
    # A local, inactive oneshot with no other overrides. Never issue start,
    # stop, restart, mask or kill for any enrolled job.
    override, text = condition(kind, name)
    if installed:
        owned(override.parent, directory=True)
        owned(override)
        if override.read_text() != text:
            raise ValueError("Job guard changed.")
    source = UNITS / name
    owned(source)
    expected = dict(
        Id=name,
        LoadState="loaded",
        Type="oneshot",
        RemainAfterExit="no",
        NeedDaemonReload="no",
        FragmentPath=str(source),
        DropInPaths=str(override) if installed else "",
        ActiveState="inactive",
    )
    data = run(CTL, "show", "--all", "--property=" + ",".join(expected), name)
    values = dict(line.split("=", 1) for line in data.decode().splitlines())
    if values != expected:
        raise ValueError("Require one unchanged, inactive local oneshot with no other overrides.")
    return hashlib.sha256(source.read_bytes()).hexdigest()


def validate_job(route, digest):
    if job_identity(*route) != digest:
        raise ValueError("The administrator changed this job.")


def place_hold(kind, nonce):
    # Publish only a complete marker. A full /run must not leave a zero-byte
    # condition file that cannot be attributed to this lease during recovery.
    staged = RUNTIME / (nonce + ".new")
    with staged.open("x") as stream:
        try:
            stream.write(nonce)
            stream.flush()
            os.fsync(stream.fileno())
            os.link(staged, marker(kind))
        finally:
            staged.unlink(missing_ok=True)


def held(kind, nonce):
    flag = marker(kind)
    if flag.is_symlink() or not flag.exists():
        return False
    owned(flag)
    return flag.read_text() == nonce


def record():
    original, nonce, *route = json.loads(LEASE.read_text())
    kind, target = tuple(route) if route else DEFAULT
    if not valid_target(kind, target) or not HEX.fullmatch(nonce) or type(original) is not int:
        raise ValueError()
    if kind in HOLDS:
        if original != 0:
            raise ValueError()
    else:
        proposed(original, kind)
    return original, nonce, (kind, target)


def restore(expected=None):
    if not LEASE.exists():
        return "No pending change."
    original, nonce, (kind, name) = record()
    if expected is not None and expected != nonce:
        return "Superseded timer. No change."
    if kind in HOLDS:
        flag = marker(kind)
        # A termination between link and unlink can leave both names.
        staged = RUNTIME / (nonce + ".new")
        if (
            staged.exists()
            and not staged.is_symlink()
            and flag.exists()
            and not flag.is_symlink()
            and staged.samefile(flag)
        ):
            staged.unlink()
        if held(kind, nonce):
            flag.unlink()
        LEASE.unlink()
        if flag.exists() or flag.is_symlink():
            return "An administrator changed the hold. Inspect the job."
        return "Verified release of the temporary job hold."
    observed = current(name)
    if observed == proposed(original, kind):
        change(original, name)
        outcome = f"Verified base duration restored to {original} seconds."
    elif observed == original:
        outcome = "The original value was already in place."
    else:
        outcome = "A different policy is active. Kept the administrator's value. Review the jail."
    LEASE.unlink()
    return outcome


def activate(original, *, remote=None, address=None, route=DEFAULT, digest=None, timed=False):
    kind, name = route
    job = kind in HOLDS
    if not valid_target(kind, name) or job and (not remote or original != 0):
        raise ValueError()
    target = None if job else proposed(original, kind)
    if LEASE.exists() or (not job and current(name) != original):
        raise ValueError("Pending change or policy drift. Review the jail again.")
    nonce = remote or secrets.token_hex(12)
    unit = "eden-ssh-cooldown-" + nonce
    # The timer runs on the server even after the operator disconnects.
    run(
        "/usr/bin/systemd-run",
        "--quiet",
        "--unit=" + unit,
        "--on-active=15min",
        "--timer-property=AccuracySec=1s",
        PYTHON,
        "-I",
        "-B",
        str(PROGRAM),
        "timer",
        nonce,
    )
    run(CTL, "is-active", "--quiet", unit + ".timer")
    if remote:
        # A separate service catches lost verification well before the hard timer.
        started = int(time.monotonic())
        run(
            "/usr/bin/systemd-run",
            "--quiet",
            "--unit=" + unit + "-guard",
            PYTHON,
            "-I",
            "-B",
            str(PROGRAM),
            "watch",
            nonce,
            str(started),
        )
        run(CTL, "is-active", "--quiet", unit + "-guard.service")
        if job:
            validate_job(route, digest)
            if marker(kind).exists() or marker(kind).is_symlink():
                raise ValueError("A hold already exists.")
        else:
            protect(address, name)
            if not has_bans(name, timed):
                raise ValueError("No current bans in the selected jail.")
        heartbeat(nonce, started)
    if not job and current(name) != original:
        raise ValueError("Policy changed during preparation. Nothing applied.")
    with LEASE.open("x") as stream:
        json.dump([original, nonce, kind, name], stream)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        if job:
            place_hold(kind, nonce)
            if not held(kind, nonce):
                raise ValueError()
            validate_job(route, digest)
        else:
            change(target, name)
    except ERRORS:
        restore(nonce)
        raise
    if remote:
        return
    print(f"Verified sshd base duration of {target} seconds. Restore scheduled in 15 minutes.")
    print("Verify restoration on the server. Existing bans may outlast this window.")


def trusted_program():
    if sys.platform != "linux" or os.geteuid() != 0 or not sys.flags.isolated or Path(__file__) != PROGRAM:
        raise ValueError("Use the protected Linux administrator copy with isolated Python.")
    for path in (PROGRAM, *PROGRAM.parents, RUNTIME.parent):
        meta = path.lstat()
        if stat.S_ISLNK(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022:
            raise ValueError("Administrator-owned program and parent directories required.")


@contextmanager
def locked():
    os.umask(0o077)
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(RUNTIME, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != 0 or info.st_mode & 0o077:
            raise ValueError("Private runtime directory required.")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def protect(address, jail="sshd"):
    # Reject ranges, DNS names, ban lists and fallback policies. Never add an exception.
    ip = ipaddress.ip_address(address)
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast or "%" in address:
        raise ValueError("A fixed management address is required.")
    ignored = run(CLIENT, "get", jail, "ignoreip").decode().splitlines()
    for line in ignored:
        try:
            network = ipaddress.ip_network(line.split()[-1], strict=True)
        except (ValueError, IndexError):
            continue
        if network.num_addresses == 1 and network.network_address == ip:
            if run(CLIENT, "get", jail, "banned", str(ip)) == b"0":
                return
    raise ValueError("Management address is not explicitly protected.")


def has_bans(jail="sshd", timed=False):
    # Keep addresses and timestamps on this machine. Never interpret a plain
    # list of addresses as fresh evidence on a multi-category installation.
    if not timed:
        entries = run(CLIENT, "get", jail, "banip").split()
        return bool(entries) and bool(ipaddress.ip_address(entries[0].decode()))
    raw = run(CLIENT, "get", jail, "banip", "--with-time")
    if len(raw) > 1024 * 1024:
        raise ValueError("Ban list exceeds verification limit.")
    now = time.time()
    pattern = "%Y-%m-%d %H:%M:%S"
    for line in raw.splitlines():
        match = re.fullmatch(rb"(\S{1,45})\s+([\d: -]{19}) \+ ([0-9]{1,10}) = ([\d: -]{19})", line.strip())
        if not match:
            raise ValueError("Timed jail evidence unavailable.")
        ipaddress.ip_address(match[1].decode("ascii"))
        start = datetime.strptime(match[2].decode("ascii"), pattern).timestamp()
        end = datetime.strptime(match[4].decode("ascii"), pattern).timestamp()
        if 0 <= now - start <= 60 and now < end and 0 < int(match[3]) == end - start:
            return True
    return False


def heartbeat(nonce, started):
    BEAT.write_text(json.dumps([nonce, started, int(time.monotonic())]))


def remaining(nonce, started=None):
    if not BEAT.exists():
        return 0
    key, begin, last = json.loads(BEAT.read_text())
    now = int(time.monotonic())
    if (
        key != nonce
        or (started is not None and begin != started)
        or not begin <= last <= now
        or now - last >= 45
    ):
        return 0
    return max(0, begin + 900 - now)


def watchdog(nonce, started):
    while True:
        time.sleep(5)
        with locked():
            if not LEASE.exists() or record()[1] != nonce:
                return
            try:
                if remaining(nonce, started):
                    continue
            except ERRORS:
                pass
            try:
                restore(nonce)
                return
            except ERRORS:
                # The independent fixed timer also attempts restoration.
                if time.monotonic() > started + 1800:
                    raise
                print("Restore pending. Check the sshd jail.", file=sys.stderr)


def route_for(policy, kind):
    targets = policy.get("routes", {"ssh": "sshd"})
    if type(kind) is not str or kind not in targets or not valid_target(kind, targets[kind]):
        raise ValueError("This response is not enrolled.")
    return kind, targets[kind]


def automatic(policy, kind):
    if "routes" not in policy:
        return policy["auto"] is True
    return kind in policy["automatic"]


def inspect_route(policy, route, active=None):
    kind, name = route
    if kind in HOLDS:
        validate_job(route, policy["jobs"][kind])
        if active:
            if not held(kind, active[1]):
                raise ValueError("Hold no longer matches.")
        elif marker(kind).exists() or marker(kind).is_symlink():
            raise ValueError("An existing hold is present.")
        return 0, False
    protect(policy["address"], name)
    value = current(name)
    if active:
        if value != proposed(active[0], kind):
            raise ValueError("Policy changed.")
        value = active[0]
    proposed(value, kind)
    return value, False if active else has_bans(name, "routes" in policy)


def check_rollback(nonce):
    seconds = remaining(nonce)
    if not seconds:
        raise ValueError("Verification expired.")
    for suffix in (".timer", "-guard.service"):
        run(CTL, "is-active", "--quiet", "eden-ssh-cooldown-" + nonce + suffix)
    return seconds


def survey(policy):
    """Report only explicitly approved capabilities. A broken route is isolated."""
    pending = record() if LEASE.exists() else None
    selected = pending[2][0] if pending else ""
    plans, unavailable = {}, []
    for kind in [selected] if pending else policy["routes"]:
        try:
            route = route_for(policy, kind)
            if pending and route != pending[2]:
                raise ValueError()
            before, bans = inspect_route(policy, route, pending)
            plans[kind] = [route[1], before, bans, automatic(policy, kind)]
        except ERRORS:
            if pending:
                raise
            unavailable.append(kind)
    return dict(
        binding=policy["binding"],
        plans=plans,
        unavailable=unavailable,
        selected=selected,
        lease=pending[1] if pending else "",
        remaining=check_rollback(pending[1]) if pending else 0,
    )


def operate(policy, peer, request):
    """Only a category selector crosses the wire. Targets come from the root policy."""
    if not isinstance(request, dict) or request.get("island") != policy["island"]:
        raise ValueError()
    action = request.get("op")
    base = {"op", "island"}
    modern = "routes" in policy
    if modern and action == "check":
        if set(request) != base or peer != policy["address"]:
            raise ValueError()
        return survey(policy)
    if modern:
        base.add("kind")
    route = route_for(policy, request.get("kind") if modern else "ssh")
    kind, name = route
    job = kind in HOLDS
    if action in ("check", "prepare"):
        if set(request) != base:
            raise ValueError()
    else:
        nonce = request.get("lease")
        expected = request.get("before")
        if (
            set(request) != base | {"lease", "before", "binding"}
            or request["binding"] != policy["binding"]
            or type(nonce) is not str
            or not HEX.fullmatch(nonce)
            or type(expected) is not int
            or action not in ("apply", "auto", "verify", "restore")
        ):
            raise ValueError()
        if job:
            if expected != 0:
                raise ValueError()
        else:
            proposed(expected, kind)
        if action == "auto" and not automatic(policy, kind):
            raise ValueError()
        if action in ("apply", "auto"):
            if LEASE.exists() or not PENDING.exists():
                raise ValueError()
            challenge, baseline, issued, category, target, binding = json.loads(PENDING.read_text())
            if (
                nonce != challenge
                or baseline != expected
                or not 0 <= time.monotonic() - issued < 25
                or route != (category, target)
                or policy["binding"] != binding
            ):
                raise ValueError()
            PENDING.unlink()
        if action in ("restore", "verify"):
            if LEASE.exists() and record() != (expected, nonce, route):
                raise ValueError()
            if action == "restore":
                if PENDING.exists() and json.loads(PENDING.read_text())[0] == nonce:
                    PENDING.unlink()
                restore(nonce)
                restored = (
                    not marker(kind).exists() and not marker(kind).is_symlink()
                    if job
                    else current(name) == expected
                )
                return {"binding": policy["binding"], "restored": restored}
            if not LEASE.exists():
                raise ValueError()
    try:
        if peer != policy["address"]:
            raise ValueError("Management path changed.")
        if action in ("apply", "auto"):
            before, bans = inspect_route(policy, route)
            if before != expected or not (job or bans):
                raise ValueError()
            activate(
                expected,
                remote=nonce,
                address=peer,
                route=route,
                digest=policy.get("jobs", {}).get(kind),
                timed=modern,
            )
        active = record() if LEASE.exists() else None
        if active and active[2] != route:
            raise ValueError()
        before, bans = inspect_route(policy, route, active)
        seconds = check_rollback(active[1]) if active else 0
        if action == "verify":
            if not remaining(nonce):
                raise ValueError()
            heartbeat(nonce, json.loads(BEAT.read_text())[1])
        reply = dict(
            binding=policy["binding"],
            before=before,
            lease=active[1] if active else "",
            remaining=seconds,
            bans=bans,
            auto=automatic(policy, kind),
        )
        if modern:
            reply.update(kind=kind, target=name)
        if action == "prepare":
            if active or not (job or bans):
                raise ValueError()
            challenge = secrets.token_hex(12)
            PENDING.write_text(
                json.dumps([challenge, before, time.monotonic(), kind, name, policy["binding"]])
            )
            reply["challenge"] = challenge
        return reply
    except ERRORS:
        if action in ("verify", "apply", "auto") and LEASE.exists():
            if record() == (expected, nonce, route):
                restore(nonce)
        raise


def send_line(link, data):
    if not 0 < len(data) <= 1024 or b"\n" in data:
        raise ValueError()
    link.sendall(data + b"\n")


def get_line(stream):
    data = stream.readline(1026)
    if len(data) > 1025 or not data.endswith(b"\n"):
        raise ValueError()
    return data[:-1]


def forward():
    """Unprivileged end of an authenticated SSH connection."""
    peer, _, _, _ = os.environ.get("SSH_CONNECTION", "").split()
    peer = str(ipaddress.ip_address(peer))
    data = get_line(sys.stdin.buffer)
    with socket.socket(socket.AF_UNIX) as link:
        link.settimeout(18)
        link.connect(ENDPOINT)
        send_line(link, peer.encode("ascii"))
        send_line(link, data)
        with link.makefile("rb") as stream:
            sys.stdout.buffer.write(get_line(stream) + b"\n")


def policy_file():
    meta = CONFIG.lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o077:
        raise ValueError()
    return json.loads(CONFIG.read_text())


def bridge():
    # Authenticate the Unix account from kernel credentials. The SSH address is
    # an additional lockout check, never a source of authorization.
    with socket.socket(fileno=os.dup(0)) as link:
        link.settimeout(4)
        _, uid, _ = struct.unpack("3i", link.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        with link.makefile("rb") as stream:
            peer = get_line(stream).decode("ascii")
            request = json.loads(get_line(stream))
        with locked():
            policy = policy_file()
            if uid != policy["uid"] or pwd.getpwnam(policy["user"]).pw_uid != uid or uid == 0:
                raise ValueError()
            reply = operate(policy, peer, request)
        send_line(link, json.dumps(reply).encode())


def unit_files(account):
    return {
        UNITS / SOCKET: f"""[Socket]
ListenStream={ENDPOINT}
SocketUser={account}
SocketMode=0600
Accept=yes
MaxConnections=2
RemoveOnStop=yes

[Install]
WantedBy=sockets.target
""",
        UNITS / SERVICE: f"""[Service]
ExecStart={PYTHON} -I -B {PROGRAM} bridge
StandardInput=socket
StandardOutput=null
StandardError=journal
NoNewPrivileges=yes
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
RestrictAddressFamilies=AF_UNIX
RestrictSUIDSGID=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
UMask=0077
RuntimeMaxSec=25
TasksMax=10
MemoryMax=128M
LimitCORE=0
""",
    }


def choices(text, allowed):
    names = text.split()
    if not set(names) <= set(allowed) or len(set(names)) != len(names):
        raise ValueError("Choose each listed response at most once.")
    return names


def job_files(policy):
    return dict(condition(kind, name) for kind, name in policy.get("routes", {}).items() if kind in HOLDS)


def configure(island, account, uid, address):
    print("Server", os.uname().nodename, "island", island, "account", account)
    for kind, purpose in PURPOSE.items():
        print(kind, "·", purpose)
    requested = choices(input("Responses to enroll, separated by spaces [ssh]: ").strip() or "ssh", KINDS)
    routes, jobs = {}, {}
    for kind in requested:
        print(PURPOSE[kind])
        if kind in HOLDS:
            print("Choose a local, nonessential oneshot. Never choose access, recovery or safety tasks.")
            print(
                "Setup adds a systemd start condition. Holds skip new runs. Missed runs are not replayed."
            )
            name = input("Exact .service name under /etc/systemd/system: ").strip()
            if name in routes.values():
                raise ValueError("Use separate jobs for each hold.")
            jobs[kind] = job_identity(kind, name, installed=False)
            path, _ = condition(kind, name)
            if path.parent.exists() or path.parent.is_symlink():
                raise ValueError("An existing override directory must be reviewed independently.")
            print("Guard", name, "with", path)
        else:
            name = "sshd" if kind == "ssh" else input("Exact existing jail matching this signal: ").strip()
            if not valid_target(kind, name):
                raise ValueError("Invalid jail for this signal.")
            protect(address, name)
            before = current(name)
            has_bans(name, True)
            print(
                name, "·", before, "→", proposed(before, kind), "seconds for new bans. Verify its filter."
            )
        routes[kind] = name
    print("Any process under this account can request the selected controls with timed recovery.")
    print("Shared clients can be locked out. Existing bans can persist. Confirm independent recovery.")
    auto = choices(input("Allow one-shot automation for which enrolled categories? [none]: "), routes)
    answer = "RECOVERY TESTED " + island
    if input("Type " + answer + " to enable this policy. ") != answer:
        raise ValueError("Cancelled.")
    return dict(
        island=island,
        user=account,
        uid=uid,
        address=address,
        routes=routes,
        automatic=auto,
        jobs=jobs,
        binding=secrets.token_hex(12),
    )


def enroll(island, account):
    if (
        not sys.stdin.isatty()
        or not re.fullmatch("coordinator|server-[a-z][a-z0-9-]{0,47}", island)
        or not re.fullmatch("[a-z_][a-z0-9_-]{0,30}", account)
    ):
        raise ValueError("An interactive administrator and registered island are required.")
    uid = pwd.getpwnam(account).pw_uid
    files = unit_files(account)
    for path in (UNITS, *UNITS.parents):
        owned(path, directory=True)
    if not uid or any(p.exists() or p.is_symlink() for p in (CONFIG, *files, Path(ENDPOINT))):
        raise ValueError("Use a non-root account and free paths.")
    address = str(ipaddress.ip_address(input("Exact protected SSH address seen by this server: ").strip()))
    ip = ipaddress.ip_address(address)
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast or "%" in address:
        raise ValueError("A fixed management address is required.")
    policy = configure(island, account, uid, address)
    guards = job_files(policy)
    with locked():
        if LEASE.exists() or any(marker(k).exists() for k in HOLDS):
            raise ValueError()
        PENDING.unlink(missing_ok=True)
        created, directories = [], []
        try:
            for path in guards:
                path.parent.mkdir(mode=0o755)
                directories.append(path.parent)
                path.parent.chmod(0o755)
            for path, content in [(CONFIG, json.dumps(policy)), *guards.items(), *files.items()]:
                with path.open("x") as stream:
                    created.append(path)
                    stream.write(content)
                    os.fchmod(stream.fileno(), 0o600 if path == CONFIG else 0o644)
            run("/usr/bin/systemd-analyze", "verify", *map(str, files))
            run(CTL, "daemon-reload")
            for kind, digest in policy["jobs"].items():
                validate_job(route_for(policy, kind), digest)
            run(CTL, "enable", "--now", SOCKET)
            run(CTL, "is-active", "--quiet", SOCKET)
        except BaseException:
            if UNITS / SOCKET in created:
                subprocess.run([CTL, "disable", "--now", SOCKET], timeout=15, check=False)
            for path in reversed(created):
                path.unlink()
            for directory in directories:
                directory.rmdir()
            run(CTL, "daemon-reload")
            raise
    print("Private socket ready. Check safeguards on this island in Eden. Automation is off.")


def disable(island=None):
    policy = policy_file()
    if island is not None and island != policy["island"]:
        raise ValueError("Wrong island.")
    guards = job_files(policy)
    files = {**unit_files(policy["user"]), **guards}
    if (
        LEASE.exists()
        or any(marker(k).exists() for k in HOLDS)
        or any(p.is_symlink() or p.read_text() != s for p, s in files.items())
    ):
        raise ValueError("Verify restoration and original unit files first.")
    run(CTL, "disable", "--now", SOCKET)
    for path in files:
        path.unlink()
    for path in guards:
        if not any(path.parent.iterdir()):
            path.parent.rmdir()
    CONFIG.unlink()
    PENDING.unlink(missing_ok=True)
    run(CTL, "daemon-reload")
    print("Private socket and job guards removed. The administrator tool is still installed.")


def main(args):
    if args == ["forward"]:
        return forward()
    trusted_program()
    if args == ["bridge"]:
        return bridge()
    if len(args) == 3 and args[0] == "watch" and HEX.fullmatch(args[1]):
        return watchdog(args[1], int(args[2]))
    if len(args) == 3 and args[0] == "enable":
        return enroll(args[1], args[2])
    if len(args) in (1, 2) and args[0] == "disable":
        with locked():
            return disable(*args[1:])
    if args in (["review"], ["apply"]):
        host = os.uname().nodename
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,252}", host):
            raise ValueError("Check the server identity.")
        print("Server", host)
        old = current()
        new = proposed(old)
        print(f"Only the existing sshd jail. Runtime base duration {old} → {new} seconds for 15 minutes.")
        print("Shared clients and administrators can be locked out. No ban is removed on restore.")
        if args == ["review"]:
            return
        if not sys.stdin.isatty():
            raise ValueError("Use an interactive recovery console.")
        started = time.monotonic()
        expected = "APPLY WITH RECOVERY " + host
        text = input("Confirm independent recovery access. Type " + expected + " to proceed. ")
        if text != expected or time.monotonic() - started > 60:
            raise ValueError("Cancelled or expired.")
    elif args != ["restore"] and not (
        len(args) == 2 and args[0] == "timer" and re.fullmatch("[a-f0-9]{24}", args[1])
    ):
        raise ValueError("Choose review, apply or restore.")
    with locked():
        if args == ["apply"]:
            activate(old)
        else:
            print(restore(args[1] if args[0] == "timer" else None))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, EOFError, ValueError, KeyError, subprocess.SubprocessError):
        sys.exit("Could not verify the operation. Check the approved jail or job and pending restore.")
