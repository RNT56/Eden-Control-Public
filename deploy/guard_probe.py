"""Fixed, passive Linux log summarizer. Runs on the source host with Python 3.8+.

Only the numeric projection returned by collect() may cross the host boundary.
No arbitrary paths, log content, identifiers, network calls or persistent state.
"""

from datetime import datetime
import ipaddress
import json
import os
import re
import selectors
import socket
import stat
import subprocess
import sys
import time

STEP = 5
WINDOW = 60
SOURCES = (
    ("/var/log/auth.log", "/var/log/secure"),
    ("/var/log/ufw.log", "/var/log/kern.log"),
    ("/var/log/fail2ban.log",),
    ("/var/log/nginx/access.log", "/var/log/apache2/access.log", "/var/log/httpd/access_log"),
)
# SSH failures, firewall drops, Fail2ban bans, sudo failures, web denials,
# HTTP rate limits, accepted SSH following repeated failures at the same origin.
CATEGORIES = 7
ROUTE = (0, 1, 2, 0, 3, 3, 0)
BYTES = 256 * 1024
MAX_LINES = 2048
SSH = re.compile(
    r"^(Failed|Accepted) (?:password|publickey|keyboard-interactive(?:/pam)?|none) for .+ from (\S+) port \d+(?: |$)"
)
SUDO = re.compile(
    r"^(?:pam_unix\(sudo:auth\): authentication failure|[^:]{1,96} : (?:\d+ incorrect password attempt|user NOT in sudoers|command not allowed))"
)
DROPPED = re.compile(
    r"(?:\bUFW (?:BLOCK|REJECT|LIMIT BLOCK)\b|\b(?:DROP(?:PED)?|REJECT(?:ED)?|BLOCK(?:ED)?|DENY|DENIED)\b)",
    re.I,
)
BAN = re.compile(r"\b(?:NOTICE|WARNING|INFO)\s+\[[^\]]{1,100}\]\s+Ban\s+", re.I)
WEB = re.compile(r'^\S+ \S+ \S+ \[([^\]]{1,40})\] "(?:[^"\\]|\\.)*" (\d{3}) ')
SYSLOG = re.compile(
    r"^(\S+T\S+|[A-Z][a-z]{2}\s+\d{1,2} \d\d:\d\d:\d\d)\s+\S+ (sshd(?:-session|-auth)?|sudo|kernel)(?:\[\d+\])?:\s*(.*)$"
)
JOURNAL = "/usr/bin/journalctl"
FIELDS = "MESSAGE,_TRANSPORT,_COMM,_SYSTEMD_UNIT,_UID"
MATCHES = [
    "_COMM=sshd",
    "+",
    "_COMM=sshd-session",
    "+",
    "_COMM=sshd-auth",
    "+",
    "_COMM=sudo",
    "+",
    "_TRANSPORT=kernel",
    "+",
    "_SYSTEMD_UNIT=fail2ban.service",
    "+",
    "_SYSTEMD_UNIT=caddy.service",
]


def _journal_read(args, bound):
    """Stop reading on a time or byte limit, even if a single record is huge."""
    proc = subprocess.Popen(
        [JOURNAL, "--system", "--no-pager", "--quiet", "--output=json", *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "SYSTEMD_COLORS": "0"},
    )
    data = bytearray()
    deadline = time.monotonic() + 1.6
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while len(data) <= bound:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    return [], True
                part = os.read(proc.stdout.fileno(), min(65536, bound + 1 - len(data)))
                if not part:
                    if proc.wait(timeout=0.25):
                        raise OSError("journal unavailable")
                    return data.splitlines(), False
                data.extend(part)
        return data.splitlines()[:-1], True
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=0.5)
        proc.stdout.close()


def _journal(at):
    # An empty filtered query is meaningful only if the system journal can be read.
    if not os.path.isfile(JOURNAL):
        return None, False
    try:
        check, _ = _journal_read(["-n", "1", "--output-fields=_TRANSPORT"], 8192)
        if not check or not json.loads(check[0]).get("__REALTIME_TIMESTAMP"):
            return None, False
        rows, limited = _journal_read(
            [
                "--output-fields=" + FIELDS,
                "-r",
                "-n",
                str(MAX_LINES),
                "--since=@" + str(at - 120),
                "--until=@" + str(at),
                *MATCHES,
            ],
            BYTES * 2,
        )
        return rows, limited or len(rows) >= MAX_LINES
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        return None, True


def _tail(paths):
    for path in paths:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            continue
        try:
            meta = os.fstat(fd)
            # Distribution log owners include root, syslog and web service users.
            if not stat.S_ISREG(meta.st_mode) or meta.st_mode & 0o002:
                continue
            start = max(0, meta.st_size - BYTES)
            content = os.pread(fd, BYTES, start)
            lines = content.splitlines()
            if start and lines:
                lines.pop(0)
            if content and not content.endswith(b"\n") and lines:
                lines.pop()
            return lines[-MAX_LINES:], bool(start or len(lines) > MAX_LINES)
        except OSError:
            continue
        finally:
            os.close(fd)
    return None, False


def _status(value):
    return 4 if value in (401, 403) else 5 if value == 429 else None


def _event(tag, message):
    if tag in ("sshd", "sshd-auth", "sshd-session"):
        found = SSH.match(message)
        if found:
            try:
                origin = ipaddress.ip_address(found[2])
            except ValueError:
                origin = None
            return (0 if found[1] == "Failed" else 6), origin
    elif tag == "sudo" and SUDO.search(message):
        return 3, None
    elif tag == "kernel" and "IN=" in message and "SRC=" in message and DROPPED.search(message[:160]):
        return 1, None
    elif tag == "fail2ban" and BAN.search(message):
        return 2, None
    elif tag == "caddy":
        record = json.loads(message)
        if isinstance(record, dict) and str(record.get("logger", "")).startswith("http.log.access"):
            return _status(record.get("status")), None
    return None, None


def _journal_event(line):
    entry = json.loads(line)
    stamp = int(entry["__REALTIME_TIMESTAMP"]) // 1_000_000
    message = entry["MESSAGE"]
    if not isinstance(message, str) or len(message) > 16384:
        raise ValueError()
    if entry.get("_TRANSPORT") == "kernel":
        tag = "kernel"
    elif entry.get("_SYSTEMD_UNIT") in ("fail2ban.service", "caddy.service"):
        tag = entry["_SYSTEMD_UNIT"].split(".")[0]
    elif entry.get("_UID") == "0":
        tag = entry.get("_COMM")
    else:
        return None
    return stamp, *_event(tag, message)


def _file_event(source, line, at):
    if len(line) > 16384:
        raise ValueError()
    text = line.decode("utf-8", "replace")
    if source == 3:
        match = WEB.match(text)
        if not match:
            return None
        return (
            int(datetime.strptime(match[1], "%d/%b/%Y:%H:%M:%S %z").timestamp()),
            _status(int(match[2])),
            None,
        )
    if source == 2:
        return int(datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S").timestamp()), *_event("fail2ban", text)
    match = SYSLOG.match(text)
    if not match:
        return None
    if "T" in match[1]:
        stamp = datetime.fromisoformat(match[1].replace("Z", "+00:00"))
    else:
        year = datetime.fromtimestamp(at).year
        stamp = datetime.strptime(str(year) + " " + match[1], "%Y %b %d %H:%M:%S")
        if stamp.timestamp() > at + 86400:
            stamp = stamp.replace(year=year - 1)
    return int(stamp.timestamp()), *_event(match[2], match[3])


def summarize(at, journal, files, limited=False):
    """Take one source per family. Re-reading a window never adds to its totals."""
    groups = [[] for _ in SOURCES]
    coverage = [0 if journal is None else 1 for _ in SOURCES]
    errors = (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, OSError)
    # journalctl -r and the tail reader both start with the newest records.
    # Preserve the order of login attempts even within one second.
    for line in reversed(journal or ()):
        try:
            event = _journal_event(line)
            if event and event[1] is not None and at - 120 <= event[0] < at:
                groups[ROUTE[event[1]]].append(event)
        except errors:
            limited = True
    for index, (lines, capped) in enumerate(files):
        if lines is None:
            continue
        coverage[index] = 3
        parsed = []
        oldest = at
        valid = False
        for line in reversed(lines):
            try:
                event = _file_event(index, line, at)
                if event is None:
                    continue
                valid = True
                oldest = min(oldest, event[0])
                if oldest < at - 120:
                    break
                if event[0] < at and event[1] is not None and ROUTE[event[1]] == index:
                    parsed.append(event)
            except errors:
                limited = True
        if lines and not valid:
            coverage[index] = 1 if journal is not None else 0
        if (lines and not valid) or (capped and oldest >= at - 120):
            limited = True
        # A journal and a conventional file often contain the same records.
        # Keep the more complete source independently per event family.
        if len(parsed) >= len(groups[index]):
            groups[index] = parsed[::-1]
        else:
            coverage[index] = 2
    buckets = {}
    for index, records in enumerate(groups):
        failures = {}
        if records and coverage[index] == 1:
            coverage[index] = 2
        for stamp, kind, origin in sorted(records, key=lambda item: item[0]):
            if kind == 0 and origin:
                failures.setdefault(origin, []).append(stamp)
            elif kind == 6:
                seen = failures.pop(origin, [])
                if not origin or sum(t >= stamp - 60 for t in seen) < 5:
                    continue
            if stamp < at - WINDOW:
                continue
            bucket = stamp - stamp % STEP
            values = buckets.setdefault(bucket, [0] * CATEGORIES)
            values[kind] += 1
    return {
        "at": at,
        "coverage": coverage,
        "limited": limited,
        "buckets": [[t] + v for t, v in sorted(buckets.items())],
    }


def collect(now=None):
    at = int(time.time() if now is None else now)
    at -= at % STEP
    if not sys.platform.startswith("linux"):
        return summarize(at, None, [(None, False)] * 4)
    journal, limited = _journal(at)
    return summarize(at, journal, [_tail(paths) for paths in SOURCES], limited)


SOCKET_PATH = "/run/eden-log-reader.sock"


def _relay(line):
    """Reconstruct only numeric fields before forwarding a local reader result."""
    data = json.loads(line)
    if not isinstance(data, dict) or set(data) != {"at", "buckets", "coverage", "limited"}:
        raise ValueError()
    if type(data["at"]) is not int or type(data["limited"]) is not bool:
        raise ValueError()
    codes = data["coverage"]
    if (
        not isinstance(codes, list)
        or len(codes) != 4
        or any(type(n) is not int or not 0 <= n <= 3 for n in codes)
    ):
        raise ValueError()
    rows = data["buckets"]
    if not isinstance(rows, list) or len(rows) > 12:
        raise ValueError()
    for row in rows:
        if not isinstance(row, list) or len(row) != 8 or any(type(n) is not int for n in row):
            raise ValueError()
        if any(not 0 <= n <= MAX_LINES for n in row[1:]):
            raise ValueError()
    return data


def reader():
    try:
        info = os.lstat(SOCKET_PATH)
    except FileNotFoundError:
        return False
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        return False
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as local:
        local.settimeout(32)
        local.connect(SOCKET_PATH)
        with local.makefile("rb") as stream:
            while True:
                line = stream.readline(2049)
                if not line:
                    return True
                if len(line) > 2048 or not line.endswith(b"\n"):
                    raise ValueError()
                print(json.dumps(_relay(line), separators=(",", ":")), flush=True)


def main():
    if sys.argv[1:] != ["--service"] and reader():
        return
    # Keep one read-only SSH connection open. The process also expires without
    # a clean disconnect. A lost pipe never turns into a background installation.
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        sample = collect()
        print(json.dumps(sample, separators=(",", ":")), flush=True)
        delay = STEP if any(sample["coverage"]) else 25
        time.sleep(max(0.3, delay - time.time() % STEP + 0.12))
        if delay > STEP and sys.argv[1:] != ["--service"] and reader():
            return


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(1)
