"""Bounded fleet metadata and cgroup counters. No environment, logs or mounts are inspected."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import time

SCHEMA = "eden.fleet/v1"
MAX_CONTAINERS = 128
MAX_BYTES = 256 * 1024
CID = re.compile(r"[a-f0-9]{64}")
ID = re.compile(r"[a-z][a-z0-9-]{0,63}")
HEALTH = {"healthy", "unhealthy", "starting", "not-configured", "unknown"}
STATUS = {"running", "paused", "restarting", "created", "removing", "exited", "dead", "unknown"}
GROUPS = {"eden": "Eden-Control", "other": "Other services"}
ALIASES = ((r"eden-control-coordinator-\d+", "eden-coordinator", "eden", "Coordinator", "coordinator"),)
FORMAT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"status":{{json .State.Status}},'
    '"running":{{json .State.Running}},"started_at":{{json .State.StartedAt}},'
    '"restarts":{{json .RestartCount}},"health":{{if .State.Health}}{{json .State.Health.Status}}{{else}}null{{end}},'
    '"limits":{"memory_bytes":{{json .HostConfig.Memory}},"memory_swap_bytes":{{json .HostConfig.MemorySwap}},'
    '"nano_cpus":{{json .HostConfig.NanoCpus}},"cpu_quota":{{json .HostConfig.CpuQuota}},'
    '"cpu_period":{{json .HostConfig.CpuPeriod}},"pids":{{json .HostConfig.PidsLimit}}}}'
)
LIMIT_FIELDS = ("memory_bytes", "memory_swap_bytes", "nano_cpus", "cpu_quota", "cpu_period", "pids")
ERRORS = {
    "inventory-unavailable",
    "inventory-invalid",
    "inspect-unavailable",
    "inspect-invalid",
    "inventory-race",
    "previous-invalid",
}


def _command(*argv):
    result = subprocess.run(
        argv, shell=False, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15, check=True
    )
    if len(result.stdout.encode()) > MAX_BYTES:
        raise ValueError("fleet response exceeds bound")
    return result.stdout.strip()


def _int(value, minimum=0, maximum=2**63 - 1, optional=False):
    if value is None and optional:
        return None
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid bounded fleet integer")
    return value


def _text(value, maximum=128):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or any(ord(char) < 32 for char in value)
    ):
        raise ValueError("invalid fleet label")
    return value


def _started(value, at):
    _text(value, 64)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError("timezone missing")
        timestamp = int(parsed.timestamp())
    except (ValueError, OverflowError):
        return None, None
    if not 0 < timestamp <= at:
        return None, None
    return timestamp, at - timestamp


def _alias(name, cid):
    _text(name, 256)
    name = name.removeprefix("/")
    for pattern, alias, group, label, service in ALIASES:
        if re.fullmatch(pattern, name):
            replica = int(name.rsplit("-", 1)[-1])
            return alias if replica == 1 else alias + "-" + str(replica), group, label, service
    short = hashlib.sha256(cid.encode()).hexdigest()[:10]
    return "other-" + short, "other", "Other service " + short, "other"


def _counter(path):
    if path.is_symlink():
        return None
    try:
        with path.open("r", encoding="ascii") as stream:
            raw = stream.read(1025)
        if len(raw) > 1024 or not re.fullmatch(r"\d+\s*", raw):
            return None
        return _int(int(raw))
    except (OSError, ValueError, UnicodeError):
        return None


def _cpu_stat(path):
    if path.is_symlink():
        return None
    try:
        with path.open("r", encoding="ascii") as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            return None
        rows = [line.split() for line in raw.splitlines()]
        entries = [pair for pair in rows if len(pair) == 2 and pair[0] == "usage_usec"]
        if len(entries) != 1 or not entries[0][1].isdigit():
            return None
        return _int(int(entries[0][1]) * 1000)
    except (OSError, ValueError, UnicodeError):
        return None


def _counters(root, cid):
    # IDs come only from the bounded Docker inventory. No candidate path is accepted.
    candidates = (
        (root / "system.slice" / ("docker-" + cid + ".scope"), "cgroup-v2-systemd"),
        (root / "docker" / cid, "cgroup-v2-docker"),
    )
    for directory, source in candidates:
        if directory.is_symlink():
            continue
        memory = _counter(directory / "memory.current")
        cpu = _cpu_stat(directory / "cpu.stat")
        if memory is not None or cpu is not None:
            return memory, cpu, source
    memory = _counter(root / "memory/docker" / cid / "memory.usage_in_bytes")
    cpu = _counter(root / "cpuacct/docker" / cid / "cpuacct.usage")
    return memory, cpu, "cgroup-v1" if memory is not None or cpu is not None else "unavailable"


def _group(containers):
    values = []
    for key, label in GROUPS.items():
        members = [item for item in containers if item["project"] == key]
        if not members:
            continue
        known = [
            item["usage"]["memory_bytes"] for item in members if item["usage"]["memory_bytes"] is not None
        ]
        values.append(
            {
                "id": key,
                "label": label,
                "containers": [item["id"] for item in members],
                "memory_bytes": sum(known) if known else None,
                "known_memory_count": len(known),
            }
        )
    return values


def collect(previous=None, *, command=None, cgroup_root=Path("/sys/fs/cgroup"), now=None, clock_ns=None):
    """Two fixed Docker calls and cgroup file reads. No mutation or network request."""
    command = command or _command
    at = int(time.time()) if now is None else _int(now, minimum=1)
    clock = time.monotonic_ns() if clock_ns is None else _int(clock_ns, minimum=1)
    result = {
        "schema": SCHEMA,
        "at": at,
        "clock_ns": clock,
        "containers": [],
        "groups": [],
        "errors": [],
        "complete": True,
    }
    past = {}
    if previous is not None:
        try:
            old = validate(previous)
            past = {item["instance"]: item for item in old["containers"]}
        except (ValueError, TypeError, KeyError):
            result["errors"].append("previous-invalid")
    try:
        raw = command("docker", "ps", "-q", "--no-trunc")
    except (OSError, ValueError, subprocess.SubprocessError):
        result.update(complete=False, errors=["inventory-unavailable"])
        return result
    ids = raw.split() if isinstance(raw, str) and len(raw) <= MAX_BYTES else []
    if (
        not isinstance(raw, str)
        or len(raw) > MAX_BYTES
        or len(ids) > MAX_CONTAINERS
        or len(ids) != len(set(ids))
        or any(not CID.fullmatch(cid) for cid in ids)
    ):
        result.update(complete=False, errors=["inventory-invalid"])
        return result
    if not ids:
        return result
    try:
        raw = command("docker", "inspect", "--type", "container", "--format", FORMAT, *ids)
    except (OSError, ValueError, subprocess.SubprocessError):
        result.update(complete=False, errors=["inspect-unavailable"])
        return result
    try:
        if not isinstance(raw, str) or len(raw.encode()) > MAX_BYTES:
            raise ValueError("oversized metadata")
        rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        if len(rows) != len(ids) or set(row["id"] for row in rows) != set(ids):
            raise ValueError("inventory mismatch")
        if len({row["id"] for row in rows}) != len(rows):
            raise ValueError("duplicate instance")
        used = set()
        for row in rows:
            cid = row["id"]
            alias, project, label, service = _alias(row["name"], cid)
            if alias in used:
                alias += "-" + cid[:8]
            used.add(alias)
            status = row["status"] if row["status"] in STATUS else "unknown"
            if row["running"] is not True:
                result["complete"] = False
                if "inventory-race" not in result["errors"]:
                    result["errors"].append("inventory-race")
            health = (
                row["health"]
                if row["health"] in HEALTH
                else "not-configured"
                if row["health"] is None
                else "unknown"
            )
            started, age = _started(row["started_at"], at)
            limits = {}
            for field in LIMIT_FIELDS:
                value = row["limits"].get(field)
                if value is not None:
                    _int(value, minimum=-1)
                limits[field] = value if value is not None and value > 0 else None
            memory, cpu, source = _counters(Path(cgroup_root), cid)
            old = past.get(cid[:12])
            rate = None
            availability = "first-sample" if cpu is not None else "unavailable"
            if old and cpu is not None and old["usage"]["cpu_usage_ns"] is not None:
                elapsed = clock - old["usage"]["clock_ns"]
                delta = cpu - old["usage"]["cpu_usage_ns"]
                if elapsed > 0 and delta >= 0 and old["started_at"] == started:
                    observed_rate = 100 * delta / elapsed
                    if math.isfinite(observed_rate) and 0 <= observed_rate <= 1000000:
                        rate = round(observed_rate, 4)
                        availability = "available"
                    else:
                        availability = "counter-reset"
                else:
                    availability = "counter-reset"
            result["containers"].append(
                {
                    "id": alias,
                    "instance": cid[:12],
                    "project": project,
                    "label": label,
                    "service": service,
                    "status": status,
                    "health": health,
                    "started_at": started,
                    "age_seconds": age,
                    "restarts": _int(row["restarts"]),
                    "limits": limits,
                    "usage": {
                        "memory_bytes": memory,
                        "cpu_usage_ns": cpu,
                        "cpu_pct": rate,
                        "clock_ns": clock,
                        "source": source,
                    },
                    "availability": {
                        "memory": "available" if memory is not None else "unavailable",
                        "cpu": availability,
                    },
                }
            )
    except (ValueError, KeyError, TypeError, OverflowError):
        result.update(containers=[], groups=[], complete=False, errors=["inspect-invalid"])
        return result
    result["containers"].sort(key=lambda item: (item["project"], item["id"]))
    result["groups"] = _group(result["containers"])
    return validate(result)


def _validate(value):
    """Validate and sanitize the fixed transport schema. Extra input fields are discarded."""
    if (
        not isinstance(value, dict)
        or value.get("schema") != SCHEMA
        or type(value.get("complete")) is not bool
    ):
        raise ValueError("invalid fleet schema")
    at = _int(value["at"], minimum=1)
    clock = _int(value["clock_ns"], minimum=1)
    raw = value["containers"]
    if not isinstance(raw, list) or len(raw) > MAX_CONTAINERS:
        raise ValueError("invalid fleet size")
    errors = value["errors"]
    if (
        not isinstance(errors, list)
        or len(errors) > len(ERRORS)
        or len(errors) != len(set(errors))
        or any(item not in ERRORS for item in errors)
    ):
        raise ValueError("invalid fleet error")
    containers = []
    for item in raw:
        alias = _text(item["id"], 64)
        if (
            not ID.fullmatch(alias)
            or not re.fullmatch(r"[a-f0-9]{12}", item["instance"])
            or item["project"] not in GROUPS
            or item["status"] not in STATUS
            or item["health"] not in HEALTH
        ):
            raise ValueError("invalid fleet identity")
        # Labels and roles derive from protected aliases, never container-supplied values.
        expected = [row for row in ALIASES if row[1] == alias or alias.startswith(row[1] + "-")]
        if expected:
            _, _, group, label, service = expected[0]
            if group != item["project"]:
                raise ValueError("invalid project group")
        elif alias.startswith("other-") and item["project"] == "other":
            label, service = "Other service " + alias.removeprefix("other-"), "other"
        else:
            raise ValueError("unapproved service alias")
        start = _int(item["started_at"], minimum=1, optional=True)
        age = _int(item["age_seconds"], optional=True)
        if (start is None) != (age is None) or (start is not None and (start > at or age != at - start)):
            raise ValueError("inconsistent start age")
        limits = {field: _int(item["limits"][field], minimum=1, optional=True) for field in LIMIT_FIELDS}
        usage = item["usage"]
        memory = _int(usage["memory_bytes"], optional=True)
        cpu = _int(usage["cpu_usage_ns"], optional=True)
        sample = _int(usage["clock_ns"], minimum=1)
        rate = usage["cpu_pct"]
        if rate is not None and (
            type(rate) not in (int, float) or not math.isfinite(rate) or not 0 <= rate <= 1000000
        ):
            raise ValueError("invalid CPU rate")
        if sample != clock or usage["source"] not in {
            "cgroup-v2-systemd",
            "cgroup-v2-docker",
            "cgroup-v1",
            "unavailable",
        }:
            raise ValueError("invalid counter source")
        availability = item["availability"]
        if availability["memory"] != ("available" if memory is not None else "unavailable") or availability[
            "cpu"
        ] not in {"available", "unavailable", "first-sample", "counter-reset"}:
            raise ValueError("invalid availability")
        if (rate is not None) != (availability["cpu"] == "available") or (
            cpu is None and availability["cpu"] != "unavailable"
        ):
            raise ValueError("invalid measured CPU availability")
        containers.append(
            {
                "id": alias,
                "instance": item["instance"],
                "project": item["project"],
                "label": label,
                "service": service,
                "status": item["status"],
                "health": item["health"],
                "started_at": start,
                "age_seconds": age,
                "restarts": _int(item["restarts"]),
                "limits": limits,
                "usage": {
                    "memory_bytes": memory,
                    "cpu_usage_ns": cpu,
                    "cpu_pct": rate,
                    "clock_ns": sample,
                    "source": usage["source"],
                },
                "availability": {"memory": availability["memory"], "cpu": availability["cpu"]},
            }
        )
    if len({item["id"] for item in containers}) != len(containers) or len(
        {item["instance"] for item in containers}
    ) != len(containers):
        raise ValueError("duplicate fleet identity")
    return {
        "schema": SCHEMA,
        "at": at,
        "clock_ns": clock,
        "containers": containers,
        "groups": _group(containers),
        "errors": list(errors),
        "complete": value["complete"],
    }


def validate(value):
    """Return the bounded sanitized schema or raise ValueError for malformed transport."""
    try:
        result = _validate(value)
        if len(json.dumps(result, allow_nan=False).encode()) > MAX_BYTES:
            raise ValueError("fleet transport exceeds bound")
        return result
    except (KeyError, TypeError, AttributeError, OverflowError) as error:
        raise ValueError("invalid fleet transport") from error


sanitize = validate
