"""Owner-only local profiles for explicitly selected, read-only server observations."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
import fcntl
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
import tempfile
import time
from uuid import uuid4

PROFILE_SCHEMA = "eden.server-profiles/v1"
MAX_PROFILES = 16
MAX_BYTES = 2 * 1024 * 1024
MAX_HISTORY = 577
MAX_AGE = 900
TIMEOUT = 40
SLUG = re.compile(r"[a-z][a-z0-9-]{0,47}")


class ProfileError(ValueError):
    """An invalid profile or observation cannot grant connection authority."""


def _probe():
    from deploy import probe

    return probe


def _encoded(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def _label(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 96
        or any(ord(char) < 32 for char in value)
    ):
        raise ProfileError("A display label of at most 96 printable characters is required")
    return value.strip()


def _slug(value):
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise ProfileError(
            "Profile IDs must start with a lowercase letter and use up to 48 letters, digits or hyphens"
        )
    return value


def ssh_target(value):
    """Accept one SSH alias or literal host, optionally with one explicit username."""
    if not isinstance(value, str) or len(value) > 320 or value.count("@") > 1:
        raise ProfileError("One explicit SSH target is required")
    user, host = value.split("@", 1) if "@" in value else (None, value)
    if user is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9._-]{0,63}", user):
        raise ProfileError("SSH username contains unsupported characters")
    address = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    if ":" in address:
        if "%" in address:
            literal, zone = address.rsplit("%", 1)
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}", zone):
                raise ProfileError("Invalid explicit IPv6 interface scope")
        else:
            literal = address
        try:
            ipaddress.IPv6Address(literal)
        except ValueError as error:
            raise ProfileError("Invalid explicit IPv6 target") from error
    elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,252}", host) or ".." in host:
        raise ProfileError("SSH host or alias contains unsupported characters")
    elif re.fullmatch(r"[0-9.]+", host):
        try:
            ipaddress.IPv4Address(host)
        except ValueError as error:
            raise ProfileError("Invalid explicit IPv4 target") from error
    return value


def _root(project, create=False):
    project = Path(project).resolve(strict=True)
    if not project.is_dir() or project.stat().st_uid != os.geteuid():
        raise ProfileError("Run the profile CLI as the local project owner")
    local = project / ".local"
    if local.is_symlink():
        raise ProfileError("Local operator storage cannot be a symbolic link")
    path = local / "servers"
    if create:
        local.mkdir(mode=0o700, exist_ok=True)
        path.mkdir(mode=0o700, exist_ok=True)
    if path.exists() or path.is_symlink():
        details = path.lstat()
        if not stat.S_ISDIR(details.st_mode) or details.st_uid != os.geteuid() or details.st_mode & 0o077:
            raise ProfileError("Server profile storage must be an owner-only directory")
    return path


def _read(path, maximum=MAX_BYTES):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        details = os.fstat(stream.fileno())
        if not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid() or details.st_mode & 0o077:
            raise ProfileError("Operator records must be private regular files owned by the current user")
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise ProfileError("Operator record exceeds its size bound")
    return json.loads(raw)


def _write(path, value, *, durable=False, maximum=None):
    raw = _encoded(value) + b"\n"
    if maximum is not None and len(raw) > maximum:
        raise ProfileError("local-record-too-large")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    details = path.parent.lstat()
    if not stat.S_ISDIR(details.st_mode) or details.st_uid != os.geteuid() or details.st_mode & 0o077:
        raise ProfileError("Operator record directory is not private")
    descriptor, temporary = tempfile.mkstemp(prefix=".record-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if durable:
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_record(path: Path, maximum: int = MAX_BYTES):
    """Read bounded JSON through the same file ownership checks as local server profiles."""
    return _read(path, maximum)


def write_record(path: Path, value: object, *, durable: bool = False, maximum: int | None = None) -> None:
    """Replace a private record atomically. Durable journals sync their parent directory too."""
    _write(path, value, durable=durable, maximum=maximum)


def record_lock(path: Path):
    """Acquire one local operation lock, refusing concurrent writers."""
    return _lock(path)


def _profiles(root):
    path = root / "profiles.json"
    if not path.exists():
        return []
    value = _read(path)
    if (
        not isinstance(value, dict)
        or set(value) != {"schema", "profiles"}
        or value["schema"] != PROFILE_SCHEMA
    ):
        raise ProfileError("Profile index schema is invalid")
    profiles = value["profiles"]
    if not isinstance(profiles, list) or len(profiles) > MAX_PROFILES:
        raise ProfileError("Profile count exceeds its bound")
    seen, generations = set(), set()
    for profile in profiles:
        if not isinstance(profile, dict):
            raise ProfileError("Invalid server profile")
        expected = {"id", "label", "kind", "include_labels", "created_at", "generation"}
        if profile.get("kind") == "ssh":
            expected.add("target")
        if set(profile) != expected or profile.get("kind") not in {"ssh", "local", "offline"}:
            raise ProfileError("Profile contains unsupported connection settings")
        name = _slug(profile["id"])
        _label(profile["label"])
        generation = profile["generation"]
        if not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{32}", generation):
            raise ProfileError("Invalid profile generation")
        if name in seen or generation in generations or type(profile["include_labels"]) is not bool:
            raise ProfileError("Duplicate or invalid server profile")
        if type(profile["created_at"]) is not int or profile["created_at"] <= 0:
            raise ProfileError("Invalid profile timestamp")
        if profile["kind"] == "ssh":
            ssh_target(profile["target"])
        seen.add(name)
        generations.add(generation)
    return profiles


def _records(root, profile):
    base = root / "records"
    if base.is_symlink():
        raise ProfileError("Profile record directory cannot be a symbolic link")
    result = base / profile["generation"]
    if result.is_symlink():
        raise ProfileError("Profile record generation cannot be a symbolic link")
    return result


def _find(root, name):
    name = _slug(name)
    for profile in _profiles(root):
        if profile["id"] == name:
            return profile
    raise ProfileError("Server profile was not configured by the operator")


def _save_profiles(root, profiles):
    _write(root / "profiles.json", {"schema": PROFILE_SCHEMA, "profiles": profiles})


@contextmanager
def _lock(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid() or details.st_mode & 0o077:
            raise ProfileError("Operator lock must be a private owned regular file")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ProfileError("Another profile operation is already in progress") from error
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def add(project, name, label, *, kind, target=None, include_labels=False, first_observation=None):
    name, label = _slug(name), _label(label)
    if kind not in {"ssh", "local", "offline"} or type(include_labels) is not bool:
        raise ProfileError("Unknown profile kind or label choice")
    if kind == "ssh":
        target = ssh_target(target)
    elif target is not None:
        raise ProfileError("Only SSH profiles accept a connection target")
    root = _root(project, create=True)
    with _lock(root / ".profiles.lock"):
        profiles = _profiles(root)
        if len(profiles) >= MAX_PROFILES or any(profile["id"] == name for profile in profiles):
            raise ProfileError("Profile already exists or the 16-profile limit was reached")
        profile = {
            "id": name,
            "label": label,
            "kind": kind,
            "include_labels": include_labels,
            "created_at": int(time.time()),
            "generation": uuid4().hex,
        }
        if kind == "ssh":
            profile["target"] = target
        if first_observation is not None:
            snapshot = _validate_observation(first_observation, offline=kind == "offline")
            if not include_labels and snapshot.get("labels_included"):
                snapshot = _probe().sanitize(dict(snapshot, labels_included=False))
            _store_observation(root, profile, snapshot)
        _save_profiles(root, profiles + [profile])
    return dict(profile)


def list_profiles(project):
    return [dict(profile) for profile in _profiles(_root(project))]


def remove(project, name):
    root = _root(project)
    with _lock(root / ".profiles.lock"):
        profiles = _profiles(root)
        _find(root, name)
        _save_profiles(root, [profile for profile in profiles if profile["id"] != name])
    # Retain private historical records. A new profile receives a fresh generation
    # and can never inherit a removed machine's snapshot or connection identity.
    return {"id": name, "removed": True, "remote_changes": False}


def _remote(profile, *, connection_sample=None, timeout=TIMEOUT):
    target = ssh_target(profile["target"])
    module = _probe()
    source = Path(module.__file__).read_bytes()
    if not source or len(source) > 128 * 1024:
        raise ProfileError("Reviewed probe script is missing or oversized")
    remote_command = "python3 - --labels" if profile["include_labels"] else "python3 -"
    if connection_sample is not None:
        key, instances = connection_sample
        if not re.fullmatch(r"[a-f0-9]{64}", key) or set(instances) - {"docker", "podman"}:
            raise ProfileError("Invalid sample")
        # Send only bounded hex literals via stdin. Never interpolate shell arguments.
        approved = {}
        for engine, ids in instances.items():
            if len(ids) > 128 or any(
                type(i) is not str or not re.fullmatch(r"[a-f0-9]{12}", i) for i in ids
            ):
                raise ProfileError("Invalid instance list")
            approved[engine] = list(ids)
        source = (
            b"_EDEN_SAMPLE = "
            + json.dumps([key, approved], ensure_ascii=True).encode("ascii")
            + b"\n"
            + source
        )
        remote_command = "python3 -"
    argv = (
        "ssh",
        "-T",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "BatchMode=yes",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "PermitLocalCommand=no",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "ConnectionAttempts=1",
        "--",
        target,
        remote_command,
    )
    return _exchange(argv, source, min(12, timeout) if connection_sample else TIMEOUT, MAX_BYTES)


def _exchange(argv, source, timeout, max_output):
    """Bound the lifetime and both output streams of a fixed SSH request."""
    process = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True
    )
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    sent = 0
    deadline = time.monotonic() + timeout
    try:
        with selectors.DefaultSelector() as selector:
            for stream, event, key in (
                (process.stdin, selectors.EVENT_WRITE, "stdin"),
                (process.stdout, selectors.EVENT_READ, "stdout"),
                (process.stderr, selectors.EVENT_READ, "stderr"),
            ):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, event, key)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ProfileError("ssh-timeout")
                for key, _ in selector.select(remaining):
                    if key.data == "stdin":
                        try:
                            sent += os.write(key.fileobj.fileno(), source[sent : sent + 65536])
                        except BrokenPipeError:
                            raise ProfileError("ssh-probe-input-refused") from None
                        if sent == len(source):
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                        continue
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    buffers[key.data].extend(chunk)
                    if len(buffers[key.data]) > (max_output if key.data == "stdout" else 8192):
                        raise ProfileError("ssh-response-bound-exceeded")
            try:
                code = process.wait(timeout=max(0.001, deadline - time.monotonic()))
            except subprocess.TimeoutExpired as error:
                raise ProfileError("ssh-timeout") from error
            if code:
                raise ProfileError("ssh-probe-failed")
            return json.loads(buffers["stdout"])
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=2)
        for stream in (process.stdin, process.stdout, process.stderr):
            if not stream.closed:
                stream.close()


def _metric(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def _host_cpu(snapshot, previous):
    """Use aggregate OS counters only when a continuous same-boot pair is proven."""
    if not isinstance(previous, dict):
        return None
    current_system, prior_system = snapshot.get("system", {}), previous.get("system", {})
    if not isinstance(current_system, dict) or not isinstance(prior_system, dict):
        return None
    cpu_count = current_system.get("cpu_count")
    if type(cpu_count) is not int or cpu_count <= 0 or prior_system.get("cpu_count") != cpu_count:
        return None
    family = current_system.get("family")
    if not isinstance(family, str) or family == "Other" or prior_system.get("family") != family:
        return None
    times = (
        snapshot.get("at"),
        previous.get("at"),
        snapshot.get("clock_ns"),
        previous.get("clock_ns"),
        current_system.get("uptime_seconds"),
        prior_system.get("uptime_seconds"),
    )
    if any(type(value) is not int or value < 0 for value in times):
        return None
    wall_delta = times[0] - times[1]
    monotonic_delta = (times[2] - times[3]) / 1000000000
    uptime_delta = times[4] - times[5]
    if wall_delta <= 0 or monotonic_delta <= 0 or uptime_delta < 0:
        return None
    # Uptime counters are whole seconds. A small allowance covers their sampling
    # offset without combining counters across a restart, sleep or clock jump.
    if abs(monotonic_delta - wall_delta) > 2 or abs(uptime_delta - monotonic_delta) > 2:
        return None
    values = (
        current_system.get("cpu_ticks_total"),
        prior_system.get("cpu_ticks_total"),
        current_system.get("cpu_ticks_idle"),
        prior_system.get("cpu_ticks_idle"),
    )
    if any(type(value) is not int or value < 0 for value in values):
        return None
    if values[2] > values[0] or values[3] > values[1]:
        return None
    total_delta, idle_delta = values[0] - values[1], values[2] - values[3]
    if total_delta <= 0 or idle_delta < 0 or idle_delta > total_delta:
        return None
    return round(100 * (total_delta - idle_delta) / total_delta, 4)


def _point(snapshot, previous=None):
    memory = snapshot["memory"]
    total, available = memory.get("total_bytes"), memory.get("available_bytes")
    used = (
        total - available
        if type(total) is int and type(available) is int and 0 <= available <= total
        else None
    )
    return {
        "at": snapshot["at"],
        "cpu_pct": _host_cpu(snapshot, previous),
        "memory_bytes": used,
        "mem_available": available,
        "disk_available": snapshot["disk"].get("available_bytes"),
        "load": snapshot["system"].get("load1"),
        "state_bytes": None,
        "restarts": None,
        "health": "partial" if snapshot.get("errors") or snapshot.get("truncated") else "healthy",
        "issues": list(snapshot.get("errors", [])),
    }


def _validate_observation(value, *, offline=False, current_time=None):
    now = int(time.time()) if current_time is None else current_time
    snapshot = _probe().sanitize(value)
    at = snapshot["at"]
    if type(at) is not int or at <= 0 or at > now + 30:
        raise ProfileError("observation-timestamp-invalid")
    if not offline and now - at > MAX_AGE:
        raise ProfileError("observation-stale")
    return snapshot


def _history(value):
    if not isinstance(value, list) or len(value) > MAX_HISTORY:
        raise ProfileError("local-history-invalid")
    previous_at = 0
    expected = {
        "at",
        "cpu_pct",
        "memory_bytes",
        "mem_available",
        "disk_available",
        "load",
        "state_bytes",
        "restarts",
        "health",
        "issues",
    }
    for point in value:
        if (
            not isinstance(point, dict)
            or set(point) != expected
            or type(point["at"]) is not int
            or point["at"] <= previous_at
        ):
            raise ProfileError("local-history-invalid")
        previous_at = point["at"]
        for key in (
            "cpu_pct",
            "memory_bytes",
            "mem_available",
            "disk_available",
            "load",
            "state_bytes",
            "restarts",
        ):
            if point[key] is not None and _metric(point[key]) is None:
                raise ProfileError("local-history-invalid")
        if (
            point["health"] not in {"healthy", "partial", "unavailable", "stale"}
            or not isinstance(point["issues"], list)
            or len(point["issues"]) > 64
        ):
            raise ProfileError("local-history-invalid")
        if any(
            not isinstance(issue, str) or len(issue) > 128 or any(ord(char) < 32 for char in issue)
            for issue in point["issues"]
        ):
            raise ProfileError("local-history-invalid")
    return value


RECORD_SCHEMA = "eden.server-record/v1"


def _observation(path, profile, *, repair=False):
    """Read one generation. A legacy interrupted update is repaired only by a writer."""
    current = path / "snapshot.json"
    if not current.exists():
        return None, None, [], {}
    raw = _read(current, 3 * MAX_BYTES)
    if not isinstance(raw, dict):
        raise ProfileError("local-record-invalid")
    if raw.get("schema") == RECORD_SCHEMA:
        if raw.get("generation") != profile["generation"]:
            raise ProfileError("local-record-generation")
        snapshot, previous = raw["snapshot"], raw["previous"]
        history, success = _history(raw["history"]), raw["success"]
        if (
            not isinstance(success, dict)
            or type(success.get("at")) is not int
            or type(success.get("attempt_ns")) is not int
            or success.get("status") != "live"
        ):
            raise ProfileError("local-record-invalid")
    else:
        snapshot = raw
        prior, chart = path / "previous.json", path / "history.json"
        previous = _read(prior) if prior.exists() else None
        history = _history(_read(chart)) if chart.exists() else []
        success = {}
    snapshot = _probe().sanitize(snapshot)
    previous = _probe().sanitize(previous) if previous is not None else None
    if previous and previous["at"] >= snapshot["at"]:
        if success or not repair:
            raise ProfileError("local-previous-invalid")
        previous = None
    if not history or history[-1]["at"] != snapshot["at"]:
        if success or not repair or (history and history[-1]["at"] > snapshot["at"]):
            raise ProfileError("local-history-inconsistent")
        history = (history + [_point(snapshot, previous)])[-MAX_HISTORY:]
    if success and history[-1] != _point(snapshot, previous):
        raise ProfileError("local-chart-mismatch")
    return snapshot, previous, history, success


def _store_observation(root, profile, snapshot, *, attempt_ns=None):
    path = _records(root, profile)
    with _lock(path / ".refresh.lock"):
        previous, prior, history, success = _observation(path, profile, repair=True)
        digest = hashlib.sha256(_encoded(snapshot)).hexdigest()
        if previous is not None and snapshot["at"] < previous["at"]:
            raise ProfileError("observation-replay")
        if previous is not None and snapshot["at"] == previous["at"]:
            if hashlib.sha256(_encoded(previous)).hexdigest() != digest:
                raise ProfileError("observation-timestamp-conflict")
        else:
            history = (history + [_point(snapshot, previous)])[-MAX_HISTORY:]
            prior = previous
        # The single fsynced rename is the commit point. A reader holding the old
        # descriptor still has a complete sample, CPU baseline and chart.
        record = {
            "schema": RECORD_SCHEMA,
            "generation": profile["generation"],
            "snapshot": snapshot,
            "previous": prior,
            "history": history,
            "success": {
                "at": int(time.time()),
                "attempt_ns": max(attempt_ns or time.time_ns(), success.get("attempt_ns", 0)),
                "status": "live",
                "error": None,
                "source_sha256": digest,
            },
        }
        _write(path / "snapshot.json", record, durable=True, maximum=3 * MAX_BYTES)
    return snapshot


def _failure(path, code, attempt_ns):
    with _lock(path / ".refresh.lock"):
        target = path / "state.json"
        if target.exists() and _read(target).get("attempt_ns", 0) > attempt_ns:
            return
        _write(
            target,
            {"at": int(time.time()), "attempt_ns": attempt_ns, "status": "unavailable", "error": code},
        )


def refresh(project, name, *, snapshot_path=None):
    root = _root(project)
    profile = _find(root, name)
    path = _records(root, profile)
    attempt_ns = time.time_ns()
    try:
        if profile["kind"] == "ssh":
            if snapshot_path is not None:
                raise ProfileError("SSH profiles cannot import offline data")
            value = _remote(profile)
        elif profile["kind"] == "local":
            if snapshot_path is not None:
                raise ProfileError("Local profiles cannot import offline data")
            value = _probe().collect(include_labels=profile["include_labels"])
        else:
            if snapshot_path is None:
                raise ProfileError("Offline profiles require an explicit snapshot file")
            value = _read(Path(snapshot_path).resolve(strict=True))
        snapshot = _validate_observation(value, offline=profile["kind"] == "offline")
        if not profile["include_labels"] and snapshot.get("labels_included"):
            snapshot = _probe().sanitize(dict(snapshot, labels_included=False))
        _store_observation(root, profile, snapshot, attempt_ns=attempt_ns)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
        RecursionError,
        subprocess.SubprocessError,
    ) as error:
        code = str(error) if isinstance(error, ProfileError) else "observation-unavailable"
        _failure(path, code, attempt_ns)
        if isinstance(error, ProfileError):
            raise
        raise ProfileError(code) from error
    return _host(root, profile)


def _fleet(snapshot, previous=None):
    old = (
        {
            item["id"]: item
            for engine in previous.get("engines", [])
            for item in engine.get("containers", [])
        }
        if previous
        else {}
    )
    rows = []
    for engine in snapshot.get("engines", []):
        for container in engine.get("containers", []):
            row = dict(container)
            row["usage"] = dict(container["usage"])
            prior = old.get(container["id"])
            if (
                prior
                and prior["instance"] == container["instance"]
                and prior["started_at"] == container["started_at"]
            ):
                current_cpu, previous_cpu = (
                    container["usage"].get("cpu_usage_ns"),
                    prior["usage"].get("cpu_usage_ns"),
                )
                elapsed = snapshot["clock_ns"] - previous["clock_ns"]
                if (
                    current_cpu is not None
                    and previous_cpu is not None
                    and current_cpu >= previous_cpu
                    and elapsed > 0
                ):
                    rate = 100 * (current_cpu - previous_cpu) / elapsed
                    if math.isfinite(rate) and 0 <= rate <= 1000000:
                        row["usage"]["cpu_pct"] = round(rate, 4)
            row["availability"] = {
                "memory": "available" if row["usage"]["memory_bytes"] is not None else "unavailable",
                "cpu": "available"
                if row["usage"]["cpu_pct"] is not None
                else "first-sample"
                if row["usage"]["cpu_usage_ns"] is not None
                else "unavailable",
            }
            row["engine"] = engine["id"]
            row["kind"] = "container"
            rows.append(row)
    services = []
    for service in snapshot.get("services", []):
        row = {
            "id": service["id"],
            "instance": service["id"],
            "project": "system-services",
            "label": service["label"],
            "service": service.get("label", "Service"),
            "kind": "service",
            "engine": "system",
            "status": service.get("state", "running"),
            "health": service.get("health", "unknown"),
            "started_at": None,
            "age_seconds": None,
            "restarts": None,
            "limits": {
                key: None
                for key in (
                    "memory_bytes",
                    "memory_swap_bytes",
                    "nano_cpus",
                    "cpu_quota",
                    "cpu_period",
                    "pids",
                )
            },
            "usage": {
                "memory_bytes": None,
                "cpu_usage_ns": None,
                "cpu_pct": None,
                "clock_ns": None,
                "source": "unavailable",
            },
            "availability": {"memory": "unavailable", "cpu": "unavailable"},
        }
        rows.append(row)
        services.append(row)
    groups = []
    for project in sorted({row["project"] for row in rows}):
        members = [row for row in rows if row["project"] == project]
        known = [
            row["usage"]["memory_bytes"] for row in members if row["usage"]["memory_bytes"] is not None
        ]
        label = (
            "System services"
            if project == "system-services"
            else members[0].get("project_label", "Observed services")
        )
        groups.append(
            {
                "id": project,
                "label": label,
                "containers": [row["id"] for row in members],
                "memory_bytes": sum(known) if known else None,
                "known_memory_count": len(known),
            }
        )
    return {
        "schema": "eden.discovery-fleet/v1",
        "at": snapshot["at"],
        "containers": rows,
        "groups": groups,
        "complete": not snapshot.get("truncated", False),
        "errors": list(snapshot.get("errors", [])),
    }, services


def _host(root, profile):
    path = _records(root, profile)
    now = int(time.time())
    success = {}
    try:
        snapshot, previous, history, success = _observation(path, profile)
        state = success
        if (path / "state.json").exists():
            attempt = _read(path / "state.json")
            if (
                not isinstance(attempt, dict)
                or type(attempt.get("attempt_ns", 0)) is not int
                or attempt.get("status") not in {"live", "unavailable"}
                or (attempt.get("error") is not None and not isinstance(attempt["error"], str))
            ):
                raise ProfileError("local-state-invalid")
            if not success or attempt.get("attempt_ns", 0) > success["attempt_ns"]:
                state = attempt
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        snapshot, previous, history = None, None, []
        state = {"status": "unavailable", "error": "local-record-unavailable"}
    host = host_view(profile, snapshot, previous, history, state, now)
    host["last_success"] = success.get("at") or host["at"] or None
    host["refresh_failed"] = state.get("status") == "unavailable"
    host["sample_health"] = history[-1]["health"] if history else "unknown"
    return host


def host_view(profile, snapshot, previous, history, state, now=None):
    """Common projection for locally observed and explicitly paired servers."""
    now = int(time.time()) if now is None else now
    system = snapshot["system"] if snapshot else {}
    health = (
        "unavailable"
        if snapshot is None or state.get("status") == "unavailable"
        else "partial"
        if snapshot.get("errors") or snapshot.get("truncated")
        else "healthy"
    )
    at = snapshot["at"] if snapshot else 0
    if snapshot and now - at > MAX_AGE:
        health = "stale"
    fleet, services = (
        _fleet(snapshot, previous)
        if snapshot
        else (
            {
                "schema": "eden.discovery-fleet/v1",
                "at": 0,
                "containers": [],
                "groups": [],
                "complete": False,
                "errors": ["not-observed"],
            },
            [],
        )
    )
    incidents = []
    if health != "healthy":
        incidents.append(
            {
                "project": profile["id"],
                "label": "Server observation",
                "detail": "Last observation is "
                + health
                + (". " + state["error"] if state.get("error") else ""),
            }
        )
    return {
        "id": "server-" + profile["id"],
        "hostname": profile["label"],
        "mode": "read-only",
        "at": at,
        "system": system,
        "system_name": system.get("distribution") or system.get("family") or "Not observed",
        "source": profile["kind"],
        "health": health,
        "cpu_count": system.get("cpu_count"),
        "memory_total": snapshot["memory"].get("total_bytes") if snapshot else None,
        "disk_total": snapshot["disk"].get("total_bytes") if snapshot else None,
        "cpu_limit": None,
        "memory_limit": None,
        "pids_limit": None,
        "samples": history,
        "fleet": fleet,
        "services": services,
        "checks": {
            "observation": {
                "scope": "host",
                "label": "Read-only machine observation",
                "status": "pass" if health == "healthy" else "unknown",
            }
        },
        "incidents": incidents,
        "gates": [
            {
                "id": "read-only",
                "label": "Observation only",
                "state": "closed",
                "reasons": ["This profile grants no deployment or mutation authority"],
            }
        ],
        "last_refresh": state.get("at"),
        "labels_included": bool(snapshot.get("labels_included")) if snapshot else profile["include_labels"],
    }


def snapshots(project):
    """Pure local reads for the console. Never establish an SSH connection here."""
    root = _root(project)
    return [_host(root, profile) for profile in _profiles(root)]


def refresh_all(project):
    """Poll explicit online profiles concurrently, with at most four workers."""
    profiles = [profile for profile in list_profiles(project) if profile["kind"] != "offline"]
    if profiles:
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="eden-server") as executor:
            started_ns = time.time_ns()
            futures = {executor.submit(refresh, project, profile["id"]): profile for profile in profiles}
            for future in as_completed(futures):
                try:
                    future.result()
                except ProfileError:
                    # refresh already retained the precise bounded failure code.
                    continue
                except Exception:
                    # A failed optional connection cannot suppress observations
                    # from other configured machines or escape into its caller.
                    profile = futures[future]
                    try:
                        root = _root(project)
                        _failure(_records(root, profile), "observation-unavailable", started_ns)
                    except (OSError, ValueError, TypeError):
                        pass
    # Index order, rather than completion order, remains the stable browser order.
    return snapshots(project)


def connect(project):
    """Interactive trusted terminal entry point, with no browser-supplied arguments."""
    print("Eden Control · Connect a read-only server")
    print("Use an existing trusted SSH alias or user@host. Never enter a password or key here.")
    target = input("SSH target, or . for this computer   ").strip()
    local = target == "."
    if not local:
        ssh_target(target)
    label = _label(input("Name to show in Eden   "))
    stem = re.sub("[^a-z0-9]+", "-", label.lower()).strip("-") or "machine"
    if not stem[0].isalpha():
        stem = "machine-" + stem
    name = _slug(stem[:48])
    if any(p["id"] == name for p in list_profiles(project)):
        raise ProfileError("That name is already in use. Choose a different display name.")
    labels = input("Include service names? [y/N]   ").strip().lower() in {"y", "yes"}
    add(
        project,
        name,
        label,
        kind="local" if local else "ssh",
        target=None if local else target,
        include_labels=labels,
    )
    print("Saved profile " + name + ". Reading the first observation…")
    try:
        host = refresh(project, name)
    except ProfileError as error:
        print(
            "The console will retry automatically. Remove this profile with python3 -m deploy.servers remove "
            + name
        )
        raise ProfileError(
            "First observation unavailable. Check access and Python 3 on the selected machine."
        ) from error
    print(
        label
        + " · "
        + host["system_name"]
        + " · "
        + str(len(host["fleet"]["containers"]))
        + " observed workloads · "
        + host["health"]
    )
    print("Select this server from the server picker in Eden Control.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("connect", help="Connect a trusted SSH or local machine interactively")
    create = commands.add_parser("add")
    create.add_argument("id")
    create.add_argument("--label", required=True)
    source = create.add_mutually_exclusive_group(required=True)
    source.add_argument("--ssh")
    source.add_argument("--local", action="store_true")
    source.add_argument("--snapshot")
    create.add_argument("--labels", action="store_true")
    commands.add_parser("list")
    update = commands.add_parser("refresh")
    update.add_argument("id", nargs="?")
    update.add_argument("--snapshot")
    delete = commands.add_parser("remove")
    delete.add_argument("id")
    args = parser.parse_args(argv)
    project = Path(__file__).resolve().parents[1]
    try:
        if args.command == "connect":
            connect(project)
        elif args.command == "add":
            kind = "ssh" if args.ssh else "local" if args.local else "offline"
            result = add(
                project, args.id, args.label, kind=kind, target=args.ssh, include_labels=args.labels
            )
            if args.snapshot:
                refresh(project, args.id, snapshot_path=args.snapshot)
            print("Added " + result["id"] + ". Read-only " + result["kind"] + " profile.")
        elif args.command == "list":
            for profile in list_profiles(project):
                print(profile["id"] + "  " + profile["kind"] + "  " + profile["label"])
        elif args.command == "remove":
            remove(project, args.id)
            print("Removed " + args.id + ". No remote changes.")
        else:
            if args.id:
                host = refresh(project, args.id, snapshot_path=args.snapshot)
                print(host["hostname"] + " is " + host["health"] + ". Observation only.")
            else:
                if args.snapshot:
                    raise ProfileError("Choose one offline profile when importing a snapshot")
                hosts = refresh_all(project)
                print("Refreshed " + str(len(hosts)) + " configured read-only server profiles.")
    except (EOFError, KeyboardInterrupt):
        print("Connection setup interrupted.")
        return 1
    except (OSError, ValueError, TypeError, KeyError) as error:
        print("Server profile operation failed. " + str(error))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
