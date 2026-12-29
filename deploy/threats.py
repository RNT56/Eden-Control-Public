"""Opt-in, read-only host monitoring for the authenticated loopback console."""

from collections import OrderedDict
import json
import os
from pathlib import Path
import selectors
import subprocess
import threading
import time

from deploy import guard_probe as probe, receiver, servers, sync, secure

TTL = 3 * 3600
FRESH = 25
# Count thresholds for the last complete 60 seconds. Local review heuristics,
# independent of the coordinator's deployment and workload decisions.
WATCH = (5, 30, 1, 3, 15, 5, 1)
EARLY = (3, 15, 1, 2, 8, 3, 1)
HIGH = (15, 150, 3, 8, 60, 20, 1)
EMPTY = (0,) * probe.CATEGORIES
ERRORS = receiver.TRANSPORT_ERRORS


def valid(value, now):
    if not isinstance(value, dict) or set(value) != {"at", "buckets", "coverage", "limited"}:
        raise ValueError("Invalid signal record")
    at = value["at"]
    coverage = value["coverage"]
    rows = value["buckets"]
    if (
        type(at) is not int
        or at % probe.STEP
        or not now - 35 <= at <= now + 5
        or type(value["limited"]) is not bool
        or not isinstance(coverage, list)
        or len(coverage) != 4
        or any(type(v) is not int or not 0 <= v <= 3 for v in coverage)
        or not isinstance(rows, list)
        or len(rows) > 12
    ):
        raise ValueError("Invalid signal window")
    prior = at - 65
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) != 8
            or any(type(v) is not int for v in row)
            or not prior < row[0] < at
            or row[0] % 5
            or any(
                not 0 <= v <= probe.MAX_LINES or v and coverage[probe.ROUTE[i]] < 2
                for i, v in enumerate(row[1:])
            )
        ):
            raise ValueError("Invalid signal counts")
        prior = row[0]
    return value


def level(counts, watch=WATCH):
    if counts[-1]:
        return "critical"
    if any(n >= limit for n, limit in zip(counts, HIGH)):
        return "high"
    if any(n >= limit for n, limit in zip(counts, watch)):
        return "watch"
    return "quiet"


class History:
    def __init__(self):
        self.bins = OrderedDict()
        self.minutes = {}
        self.at = 0
        self.coverage = [0] * 4
        self.limited = False
        self.cut = 0
        self.failed = False
        self.failures = 0
        self.started = int(time.time())
        self.received = 0
        self.ingest_ms = None
        self.lifetime = object()
        self.early_until = 0
        self.early_deadline = 0

    def prune(self, now):
        if self.at > now + 5:
            self.__init__()
        if self.early_until and (now >= self.early_until or time.monotonic() >= self.early_deadline):
            self.early_until = self.early_deadline = 0
        # Windows advance strictly. Replacing an overlap keeps its insertion order.
        while self.bins and next(iter(self.bins)) < now - TTL:
            t, row = self.bins.popitem(last=False)
            minute = t - t % 60
            bucket = self.minutes[minute]
            bucket[-1] -= 1
            if not bucket[-1]:
                del self.minutes[minute]
            else:
                for i, n in enumerate(row):
                    bucket[i] -= n
        if self.at and self.at < now - TTL:
            self.at = 0
            self.coverage = [0] * 4
            self.limited = False

    def accept(self, value, now):
        valid(value, now)
        self.prune(now)
        at = value["at"]
        if at <= self.at:
            return
        self.at = at
        self.failed = False
        self.coverage = list(value["coverage"])
        self.limited = value["limited"]
        if max(self.coverage) < 2:
            return
        # Absolute 5s buckets replace overlaps on every refresh and reconnect.
        # An empty bucket is observed silence. A missing bucket is a gap.
        rows = {r[0]: tuple(r[1:]) for r in value["buckets"]}
        for t in range(at - 60, at, 5):
            if t >= self.cut:
                current = rows.get(t, EMPTY)
                previous = self.bins.get(t)
                if previous is not None:
                    if previous == current or current == EMPTY:
                        continue
                    current = tuple(max(a, b) for a, b in zip(previous, current))
                bucket = self.minutes.setdefault(t - t % 60, [0] * 8)
                if previous is None:
                    bucket[-1] += 1
                    previous = EMPTY
                for i, n in enumerate(current):
                    bucket[i] += n - previous[i]
                self.bins[t] = current

    def clear(self, now):
        until, deadline = self.early_until, self.early_deadline
        self.__init__()
        self.early_until, self.early_deadline = until, deadline
        self.cut = now - now % 5 + 5

    def view(self, now, *, history=True):
        self.prune(now)
        live = self.at and not self.failed and now - self.at <= FRESH
        if not self.at:
            state = "unavailable" if self.failed else "waiting"
        elif not live:
            state = "stale"
        elif not any(self.coverage):
            state = "unreadable"
        elif max(self.coverage) < 2:
            state = "unconfirmed"
        elif self.cut and self.at <= self.cut:
            state = "waiting"
        else:
            state = "live"
        counts = list(EMPTY)
        if state == "live":
            for t in range(self.at - 60, self.at, 5):
                for i, n in enumerate(self.bins.get(t, EMPTY)):
                    if self.coverage[probe.ROUTE[i]] >= 2:
                        counts[i] += n
        result = {
            "state": state,
            "at": self.at,
            "level": level(counts, EARLY if self.early_until else WATCH) if state == "live" else "unknown",
            "coverage": self.coverage.copy(),
            "limited": self.limited,
            "counts": counts if state == "live" else None,
        }
        if self.early_until:
            result.update(early_until=self.early_until, watch=EARLY)
        if history:
            result["history"] = [[t] + row for t, row in self.minutes.items()]
        return result


def _stream(target, stop, project=None):
    # The only variable SSH argument is an already registered, validated target.
    # A single connection carries many readings and does not install a daemon.
    source = Path(probe.__file__).read_bytes()
    if not 0 < len(source) < 64 * 1024:
        raise ValueError("Invalid probe")
    argv = [
        *sync.SSH_ARGV[:-2],
        "-T",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "PermitLocalCommand=no",
        "-o",
        "ConnectionAttempts=1",
        "-o",
        "ServerAliveInterval=10",
        "-o",
        "ServerAliveCountMax=2",
        "--",
        servers.ssh_target(target),
        "python3 -I -u -",
    ]
    if project is not None:
        argv = secure.ssh(project, "stream")
        source = b"\n"
    process = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        with selectors.DefaultSelector() as selector:
            for stream, action in (
                (process.stdin, selectors.EVENT_WRITE),
                (process.stdout, selectors.EVENT_READ),
            ):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, action)
            buffer = b""
            end = time.monotonic() + 930
            timeout = time.monotonic() + 20
            while not stop.is_set() and time.monotonic() < min(end, timeout):
                for key, _ in selector.select(0.5):
                    if key.fileobj is process.stdin:
                        source = source[os.write(key.fd, source) :]
                        if not source:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                        continue
                    chunk = os.read(key.fd, 8192)
                    if not chunk:
                        return
                    buffer += chunk
                    if len(buffer) > 16384:
                        raise ValueError("Signal response too large")
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        if len(line) > 2048:
                            raise ValueError("Signal line too large")
                        sample = valid(json.loads(line), int(time.time()))
                        timeout = time.monotonic() + 35
                        yield sample
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=3)
        process.stdout.close()
        process.stdin.close()


class Monitor:
    def __init__(self, project, channel):
        self.project = Path(project)
        self.channel = channel
        self.path = self.project / ".local/threats/settings.json"
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.histories = {}
        self.workers = {}
        self.allowed = all(
            os.environ.get(key, "1") != "0" for key in ("EDEN_SYNC_ENABLED", "EDEN_THREATS_ENABLED")
        )
        self.choices = {}
        self.readable = True
        try:
            if (
                self.path.is_symlink()
                or self.path.parent.is_symlink()
                or self.path.parent.parent.is_symlink()
            ):
                raise ValueError()
            value = servers.read_record(self.path, 16384)
            if not isinstance(value, dict) or any(type(v) is not str for v in value.values()):
                raise ValueError()
            self.choices = value
        except FileNotFoundError:
            pass
        except ERRORS:
            self.readable = False

    def candidates(self):
        found = {}
        try:
            if servers.read_record(self.project / ".local/coordinator/installed/release.json", 128 * 1024):
                found["coordinator"] = ("installed", sync.target())
        except ERRORS:
            pass
        try:
            for p in servers.list_profiles(self.project):
                if p["kind"] == "ssh":
                    found["server-" + p["id"]] = (p["generation"], p["target"])
        except ERRORS:
            pass
        for host in self.channel.hosts():
            if host.get("threats_allowed"):
                found[host["id"]] = (host["id"], None)
        return found

    def _active(self, candidates):
        if not self.allowed or not self.readable:
            return {}
        return {key: spec for key, spec in candidates.items() if self.choices.get(key) == spec[0]}

    def change(self, op):
        if (
            set(op) != {"action", "host"}
            or op["action"] not in ("enable", "disable", "clear")
            or type(op["host"]) is not str
        ):
            raise ValueError("Unknown observation")
        with self.lock:
            key = op["host"]
            available = self.candidates()
            if key not in available or not self.allowed or not self.readable:
                raise ValueError("Unsupported host")
            spec = available[key]
            if (
                key == "coordinator"
                and secure.configured(self.project)
                and op["action"] in ("clear", "disable")
            ):
                if self.choices.get(key) != spec[0]:
                    raise ValueError("Inactive host")
                servers.write_record(
                    secure.directory(self.project) / "cut.json", {"after": int(time.time()) // 5 * 5 + 5}
                )
            if op["action"] == "clear":
                if self.choices.get(key) != spec[0]:
                    raise ValueError("Inactive host")
                self.histories.setdefault((key, spec), History()).clear(int(time.time()))
            else:
                proposed = dict(self.choices)
                if op["action"] == "enable":
                    proposed[key] = spec[0]
                else:
                    proposed.pop(key, None)
                if self.path.parent.parent.is_symlink() or self.path.parent.is_symlink():
                    raise ValueError("Invalid operator storage")
                self.path.parent.parent.mkdir(mode=0o700, exist_ok=True)
                servers.write_record(self.path, proposed)
                self.choices = proposed
                if key not in proposed:
                    self.histories.pop((key, spec), None)
                    if (key, spec) in self.workers:
                        self.workers[(key, spec)].set()
            self.wake.set()
            return self.view(history=key)

    def view(self, *, history=""):
        now = int(time.time())
        with self.lock:
            found = self.candidates()
            active = self._active(found)
            rows = {}
            for key, spec in found.items():
                if key not in active:
                    rows[key] = {"state": "off", "level": "unknown"}
                else:
                    series = self.histories.get((key, spec))
                    if series is None:
                        series = self.histories[key, spec] = History()
                    rows[key] = series.view(now, history=key == history)
                if key == "coordinator" and secure.configured(self.project):
                    rows[key]["independent"] = True
            return {
                "at": now,
                "allowed": self.allowed and self.readable,
                "retention": TTL,
                "watch": WATCH,
                "high": HIGH,
                "hosts": rows,
            }

    def _receive(self, key, spec, sample, stop):
        with self.lock:
            history = self.histories.get((key, spec))
            if history is not None and not stop.is_set() and self.choices.get(key) == spec[0]:
                if sample is None:
                    history.failed = True
                    history.failures += 1
                else:
                    before = history.at
                    started = time.perf_counter()
                    now = int(time.time())
                    history.accept(sample, now)
                    if history.at > before:
                        history.received = now
                        history.ingest_ms = round(1000 * (time.perf_counter() - started), 3)

    def _restore_minutes(self, key, spec, stop):
        root = secure.directory(self.project)
        try:
            cut = servers.read_record(root / "cut.json", 128)["after"]
            if type(cut) is not int or cut < 0:
                raise ValueError()
        except FileNotFoundError:
            cut = 0
        with self.lock:
            series = self.histories.get((key, spec))
            if not series or stop.is_set():
                return
            series.cut = max(cut, series.cut)
        try:
            items = secure.read(self.project, "minutes", limit=256 << 10)
            now = int(time.time())
            if not isinstance(items, list) or len(items) > 180:
                return
            previous = 0
            for frame in items:
                at = frame["at"]
                valid(frame, at)
                if not previous < at <= now + 5:
                    return
                previous = at
            with self.lock:
                if self.histories.get((key, spec)) is not series or stop.is_set():
                    return
                # Import only old chart buckets. Never let a backfill become
                # the current reading or authorize a response.
                prior = series.at, series.coverage, series.limited, series.failed
                try:
                    for frame in items:
                        if frame["at"] - 60 >= now - TTL and series.at < frame["at"] <= now - 90:
                            series.accept(frame, frame["at"])
                finally:
                    series.at, series.coverage, series.limited, series.failed = prior
        except ERRORS:
            return

    def _watch(self, key, spec, stop):
        delay = 2
        while not stop.is_set():
            started = time.monotonic()
            arrived = False
            try:
                if key == "coordinator" and secure.configured(self.project):
                    self._restore_minutes(key, spec, stop)
                    stream = _stream(spec[1], stop, self.project)
                else:
                    stream = _stream(spec[1], stop)
                for sample in stream:
                    arrived = True
                    self._receive(key, spec, sample, stop)
                    delay = 2
                # The remote reader normally renews after 900 seconds. A
                # short-lived stream closing after a good frame is a loss too.
                if not arrived or time.monotonic() - started < 895:
                    self._receive(key, spec, None, stop)
            except ERRORS:
                self._receive(key, spec, None, stop)
            if stop.wait(delay):
                break
            delay = min(60, delay * 2)

    def _paired(self, active, stop):
        # Snapshot the opt-in lifetime before waiting on the receiver. A late
        # reply must never populate a replacement history after a stop/start.
        with self.lock:
            ids = {
                key.removeprefix("server-node-"): (key, spec, self.histories[key, spec])
                for key, spec in active.items()
                if spec[1] is None and (key, spec) in self.histories
            }
        if not ids or stop.is_set():
            return
        try:
            response = receiver.remote({"action": "signals", "ids": list(ids)})
            frames = response.get("frames", {})
            if not isinstance(frames, dict):
                frames = None
        except ERRORS:
            frames = None
        with self.lock:
            for device, (key, spec, history) in ids.items():
                if self.histories.get((key, spec)) is not history:
                    continue
                try:
                    if frames is None or device in frames:
                        self._receive(key, spec, None if frames is None else frames[device], stop)
                except ERRORS:
                    self._receive(key, spec, None, stop)

    def run(self, stop):
        relay = None
        next_read = 0
        try:
            while not stop.is_set():
                self.wake.clear()
                with self.lock:
                    active = self._active(self.candidates()) if self.choices and self.allowed else {}
                    for pair in list(self.workers):
                        if active.get(pair[0]) != pair[1] or self.workers[pair].is_set():
                            self.workers.pop(pair).set()
                    for pair, history in list(self.histories.items()):
                        if active.get(pair[0]) != pair[1]:
                            del self.histories[pair]
                        else:
                            history.prune(int(time.time()))
                    for key, spec in active.items():
                        pair = (key, spec)
                        if pair not in self.histories:
                            self.histories[pair] = History()
                        if spec[1] and pair not in self.workers:
                            cancel = self.workers[pair] = threading.Event()
                            threading.Thread(
                                target=self._watch, args=(key, spec, cancel), daemon=True
                            ).start()
                    if (
                        any(not spec[1] for spec in active.values())
                        and time.monotonic() >= next_read
                        and (relay is None or not relay.is_alive())
                    ):
                        relay = threading.Thread(target=self._paired, args=(active, stop), daemon=True)
                        relay.start()
                        next_read = time.monotonic() + 6
                # Signal a completed polling cycle, even if an external wake arrives early.
                if stop.wait(0):
                    break
                self.wake.wait(1)
        finally:
            with self.lock:
                for cancel in self.workers.values():
                    cancel.set()
                self.histories.clear()
                self.workers.clear()
