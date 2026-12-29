"""Short-lived, reciprocal TCP observations for the private operator scene."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
import os
import re
import secrets
import subprocess
import threading
import time

from deploy import probe, servers, sync

PERIOD = 20
TTL = 45
INTEREST = 15
MAX_EDGES = 512
BUDGET = 15
# Reuse a bounded pool even if a transport ignores its timeout. A per-round
# executor context would block on shutdown and let a late result outlive TTL.
_WORKERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="eden-links")
_UNAVAILABLE = ("unavailable", (), ())


def empty(state="pending"):
    return {
        "schema": "eden.connections/v1",
        "state": state,
        "at": 0,
        "ttl": TTL,
        "coverage": [],
        "links": [],
        "networks": [],
    }


def _instances(host):
    result = defaultdict(list)
    for row in host.get("fleet", {}).get("containers", []):
        instance = row.get("instance")
        engine = row.get("engine", "docker")
        if (
            engine in {"docker", "podman"}
            and isinstance(instance, str)
            and re.fullmatch(r"[a-f0-9]{12}", instance)
            and len(result[engine]) < 128
        ):
            result[engine].append(instance)
    return dict(result)


def _report(value, key, instances):
    if (
        not isinstance(value, dict)
        or value.get("schema") != "eden.sockets/v1"
        or value.get("round") != probe._flow_key(bytes.fromhex(key), "round")
        or type(value.get("partial")) is not bool
        or type(value.get("tables")) is not int
        or not 0 <= value["tables"] <= 257
    ):
        raise ValueError("invalid connection sample")
    rows = value["sockets"]
    networks = value["memberships"]
    if (
        not isinstance(rows, list)
        or len(rows) > 4096
        or not isinstance(networks, list)
        or len(networks) > 128
    ):
        raise ValueError("invalid sample size")
    allowed = {i for ids in instances.values() for i in ids}
    sockets = set()
    for item in rows:
        digest, side, instance = item
        if not (
            isinstance(digest, str)
            and re.fullmatch(r"[a-f0-9]{32}", digest)
            and type(side) is int
            and side in (0, 1)
            and (instance == "" or instance in allowed)
            and value["tables"]
        ):
            raise ValueError("invalid socket")
        sockets.add((digest, side, instance))
    members = set()
    for network in networks:
        if (
            not isinstance(network, (tuple, list))
            or not 1 < len(network) <= 128
            or not set(network) <= allowed
            or len(set(network)) != len(network)
        ):
            raise ValueError("invalid network")
        members.add(tuple(sorted(network)))
    status = (
        "unavailable"
        if not value["tables"] and not members
        else "partial"
        if value["partial"]
        else "observed"
    )
    return status, sockets, sorted(members)


def _read(profile, key, instances, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return _UNAVAILABLE
    if profile["kind"] == "restricted":
        from deploy import secure

        sample = secure.read(profile["project"], "links " + key, limit=512 * 1024, timeout=remaining)
    elif profile["kind"] == "local":
        sample = probe.connection_sample(key, instances, runner=probe.Runner(budget=min(remaining, 5)))
    elif profile["kind"] == "ssh":
        sample = servers._remote(profile, connection_sample=(key, instances), timeout=remaining)
    else:
        raise ValueError("offline")
    return _report(sample, key, instances)


def combine(reports, at):
    # A connection requires opposite sides of one tuple from exactly two distinct endpoints.
    # A unilateral report, collision, self-connection or ambiguous attribution draws no line.
    matches = defaultdict(set)
    graph = empty("sampled")
    graph["at"] = at
    for host_id, (status, sockets, networks) in sorted(reports.items()):
        graph["coverage"].append({"host": host_id, "state": status})
        for digest, side, instance in sockets:
            matches[digest].add((side, host_id, instance))
        for members in networks:
            graph["networks"].append({"host": host_id, "instances": list(members)})
    counts = Counter()
    for ends in matches.values():
        if len(ends) != 2:
            continue
        left, right = sorted(ends)
        if left[0] == right[0] or left[1:] == right[1:]:
            continue
        counts[tuple(sorted((left[1:], right[1:])))] += 1
    graph["truncated"] = len(counts) > MAX_EDGES
    for (a, b), count in sorted(counts.items(), key=lambda entry: (-entry[1], entry[0]))[:MAX_EDGES]:
        graph["links"].append(
            {"a": {"host": a[0], "instance": a[1]}, "b": {"host": b[0], "instance": b[1]}, "count": count}
        )
    return graph


def _observe(profile, key, instances, deadline):
    if time.monotonic() >= deadline:
        return _UNAVAILABLE
    result = _read(profile, key, instances, deadline)
    return result if time.monotonic() < deadline else _UNAVAILABLE


def collect(project, hosts, installed=False, paired=None, *, deadline=None, offset=0):
    """Only trusted owner-selected targets. No IP resolution, shell input or new authority."""
    if deadline is None:
        deadline = time.monotonic() + BUDGET
    profiles = {}
    try:
        for profile in servers.list_profiles(project):
            if profile["kind"] in {"local", "ssh"}:
                profiles["server-" + profile["id"]] = profile
    except (OSError, ValueError):
        pass
    if installed:
        from deploy import secure

        profiles["coordinator"] = (
            {"kind": "restricted", "project": project}
            if project is not None and secure.configured(project)
            else {"kind": "ssh", "target": sync.target(), "include_labels": False}
        )
    at = int(time.time())
    key = secrets.token_hex(32)
    reports = {}
    if (
        paired
        and isinstance(paired.get("key"), str)
        and re.fullmatch("[a-f0-9]{64}", paired["key"])
        and type(paired.get("at")) is int
        and 0 <= at - paired["at"] < TTL - max(0, deadline - time.monotonic())
    ):
        key = paired["key"]
        at = paired["at"]
        for host in hosts:
            if host.get("source") != "paired":
                continue
            identifier = host["id"]
            try:
                data = paired["flows"][identifier.removeprefix("server-node-")]
                reports[identifier] = _report(data, key, _instances(host))
            except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
                reports[identifier] = ("unavailable", (), ())
    targets = []
    for host in hosts:
        identifier = host["id"]
        if host.get("source") == "paired":
            reports.setdefault(identifier, _UNAVAILABLE)
            continue
        profile = profiles.get(identifier)
        if not profile or host.get("source") == "offline":
            continue
        instances = _instances(host)
        if len(profiles) == 1 and not reports and not instances:
            continue
        targets.append((identifier, profile, instances))
        reports[identifier] = _UNAVAILABLE
    offset %= max(1, len(targets))
    futures = {}
    for identifier, profile, instances in targets[offset:] + targets[:offset]:
        if time.monotonic() >= deadline:
            break
        futures[_WORKERS.submit(_observe, profile, key, instances, deadline)] = identifier
    done, pending = wait(futures, timeout=max(0, deadline - time.monotonic()))
    skipped = [futures[future] for future in pending if future.cancel()]
    submitted = set(futures.values())
    skipped.extend(identifier for identifier, _, _ in targets if identifier not in submitted)
    for future in done:
        try:
            reports[futures[future]] = future.result()
        except (
            ValueError,
            TypeError,
            KeyError,
            OSError,
            OverflowError,
            RecursionError,
            subprocess.SubprocessError,
        ):
            pass
    graph = combine(reports, at)
    graph["skipped"] = sorted(skipped)
    return graph


class Monitor:
    """One bounded sampler for all open local tabs. Browser reads only the aggregate."""

    def __init__(self, project, inventory, channel=None):
        self.channel = channel
        self.offset = 0
        self.project = project
        self.inventory = inventory
        self.enabled = all(
            os.environ.get(name, "1") != "0" for name in ("EDEN_SYNC_ENABLED", "EDEN_LINKS_ENABLED")
        )
        self.latest = empty("pending" if self.enabled else "disabled")
        self.visible_until = 0
        self.wake = threading.Event()

    def view(self):
        if self.enabled:
            self.visible_until = time.monotonic() + INTEREST
            self.wake.set()
        result = self.latest
        if result["at"] and not 0 <= time.time() - result["at"] < TTL:
            return empty("expired")
        return result

    def run(self, stop):
        if not self.enabled:
            return
        while not stop.is_set():
            if time.monotonic() >= self.visible_until:
                self.wake.wait(2)
                self.wake.clear()
                continue
            start = time.monotonic()
            deadline = start + BUDGET
            try:
                try:
                    paired = (
                        self.channel.sync(observe=True, deadline=min(start + 5, deadline))
                        if self.channel
                        else {}
                    )
                except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                    paired = {}
                hosts, installed = self.inventory()
                self.latest = collect(
                    self.project, hosts, installed, paired, deadline=deadline, offset=self.offset
                )
                self.offset += 1
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
                self.latest = empty("unavailable")
            stop.wait(max(1, PERIOD - (time.monotonic() - start)))
