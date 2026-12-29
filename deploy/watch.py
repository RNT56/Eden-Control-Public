"""Coordinator observer and fixed SSH operations. Bundled by deploy.secure."""

from collections import deque
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time

if __package__:
    from deploy import guard_probe as guard
else:
    import guard_probe as guard

BASE = Path.home() / ".local/eden-watch"
RUN = Path("/run/user") / str(os.getuid()) / "eden-watch"
TTL = 10800
ERRORS = (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError)


def dashboard_path():
    value = checked(BASE / "dashboard-path", 1024).decode("utf-8")
    if (
        not value.startswith("/")
        or any(part in ("", ".", "..") for part in value.split("/")[1:])
        or any(not 32 <= ord(char) < 127 for char in value)
    ):
        raise ValueError("Invalid configured dashboard path")
    return Path(value)


def checked(path, maximum, *, private=True):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            info.st_uid != os.getuid()
            or not stat.S_ISREG(info.st_mode)
            or info.st_mode & (0o077 if private else 0o022)
        ):
            raise ValueError()
        data = stream.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError()
        return data


def write(name, value):
    with tempfile.NamedTemporaryFile(dir=RUN, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(json.dumps(value, separators=(",", ":"), allow_nan=False).encode())
            file.flush()
            os.replace(tmp, RUN / name)
        finally:
            tmp.unlink(missing_ok=True)


class Feed:
    """One reader per host, regardless of the number of connected devices."""

    def __init__(self):
        self.last = None
        self.reader = False

    def publish(self, sample, reader):
        self.last = guard._relay(json.dumps(sample))
        self.reader = reader

    def collect(self):
        while True:
            try:
                ep = os.lstat(guard.SOCKET_PATH)
                if (
                    not stat.S_ISSOCK(ep.st_mode)
                    or ep.st_uid != os.getuid()
                    or stat.S_IMODE(ep.st_mode) != 0o600
                ):
                    raise ValueError()
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as link:
                    link.settimeout(32)
                    link.connect(guard.SOCKET_PATH)
                    with link.makefile("rb") as data:
                        while True:
                            line = data.readline(2049)
                            if len(line) > 2048 or not line.endswith(b"\n"):
                                raise ValueError()
                            self.publish(guard._relay(line), True)
            except ERRORS:
                self.reader = False
                try:
                    self.publish(guard.collect(), False)
                except ERRORS:
                    self.last = None
                time.sleep(5 - time.time() % 5 + 0.12)


def status(start, now, feed):
    result = dict(
        at=now,
        uptime=int(time.monotonic() - start),
        reader=feed.reader,
        free=shutil.disk_usage(BASE).free,
        load=round(os.getloadavg()[0], 2),
        observer="unknown",
        containers=None,
        dashboard_at=0,
    )
    try:
        dashboard = json.loads(checked(dashboard_path(), 2 << 20, private=False))
        stamp = dashboard["at"]
        if type(stamp) is int and stamp <= now + 5 and dashboard["mode"] == "read-only":
            result.update(
                dashboard_at=stamp,
                containers=len(dashboard["fleet"]["containers"]),
                observer="stale"
                if now - stamp > 660
                else "healthy"
                if dashboard["health"] == "healthy"
                else "check",
            )
    except ERRORS:
        pass
    return result


def retain(history, sample, now):
    if history and history[-1]["at"] > now + 5:
        history.clear()
    # A minute frame covers up to sixty seconds before its timestamp.
    while history and history[0]["at"] - 60 < now - TTL:
        history.popleft()
    if sample and 0 <= now - sample["at"] < 25 and max(sample["coverage"]) >= 2:
        if not history or sample["at"] >= history[-1]["at"] + 60:
            history.append(sample)


def serve():
    if RUN.parent != Path(os.environ["XDG_RUNTIME_DIR"]) or os.getuid() == 0:
        raise ValueError()
    info = RUN.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError()
    start = time.monotonic()
    history = deque(maxlen=180)
    feed = Feed()
    threading.Thread(target=feed.collect, daemon=True).start()
    while True:
        now = int(time.time())
        sample = feed.last
        retain(history, sample, now)
        write("minutes.json", list(history))
        write("health.json", status(start, now, feed))
        if sample:
            write("latest.json", sample)
        else:
            (RUN / "latest.json").unlink(missing_ok=True)
        time.sleep(5 - time.time() % 5 + 0.85)


def gateway(command):
    """No shell evaluation, free-form arguments, file names or caller-supplied scripts."""
    if os.path.lexists(BASE / "suspended"):
        raise ValueError()
    if command == "dashboard":
        sys.stdout.buffer.write(checked(dashboard_path(), 2 << 20, private=False))
    elif command == "health":
        print(checked(RUN / "health.json", 4096).decode())
    elif command == "minutes":
        print(checked(RUN / "minutes.json", 256 << 10).decode())
    elif command == "stream":
        last = 0
        until = time.monotonic() + 900
        while time.monotonic() < until:
            if os.path.lexists(BASE / "suspended"):
                return
            data = guard._relay(checked(RUN / "latest.json", 2048))
            if not -5 <= time.time() - data["at"] < 30:
                raise ValueError()
            if data["at"] > last:
                print(json.dumps(data, separators=(",", ":")), flush=True)
                last = data["at"]
            time.sleep(1)
    elif re.fullmatch("links [0-9a-f]{64}", command):
        import probe

        dashboard = json.loads(checked(dashboard_path(), 2 << 20, private=False))
        ids = [
            c["instance"]
            for c in dashboard["fleet"]["containers"]
            if c.get("engine", "docker") == "docker" and re.fullmatch("[a-f0-9]{12}", c.get("instance", ""))
        ]
        print(json.dumps(probe.connection_sample(command[6:], {"docker": ids[:128]})))
    elif command == "approve":
        import attestation

        print(json.dumps(attestation.record(BASE, sys.stdin.buffer.readline(4097))))
    else:
        raise ValueError()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        if sys.argv[1:] == ["serve"]:
            serve()
        elif sys.argv[1:] == ["read"]:
            gateway(os.environ["SSH_ORIGINAL_COMMAND"])
        else:
            raise ValueError()
    except Exception:
        sys.exit(1)
