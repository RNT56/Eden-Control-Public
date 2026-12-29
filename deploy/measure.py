"""Read-only Linux capacity sampling and operator-attested workload overlap."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import stat
import time
from uuid import uuid4

MIN_INTERVAL = 5
MAX_INTERVAL = 300
MAX_DURATION = 86400
MAX_COUNT = MAX_DURATION // MIN_INTERVAL + 1
MAX_RECORD_BYTES = 16 * 1024 * 1024
MAX_WORKLOADS = 32


def finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def positive_integer(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def parameters(interval, count=None, duration=None):
    if not finite_number(interval) or not MIN_INTERVAL <= interval <= MAX_INTERVAL:
        raise ValueError("interval must be between 5 and 300 seconds")
    if (count is None) == (duration is None):
        raise ValueError("choose exactly one sample count or duration")
    if count is not None:
        if not positive_integer(count) or not 3 <= count <= MAX_COUNT:
            raise ValueError("sample count must be between 3 and 17281")
        if interval * (count - 1) > MAX_DURATION:
            raise ValueError("sample period cannot exceed 24 hours")
        return count
    if not finite_number(duration) or not 2 * interval <= duration <= MAX_DURATION:
        raise ValueError("duration must cover three samples and cannot exceed 24 hours")
    return math.floor(duration / interval) + 1


def capacity_sample(state_path, session, interval, sequence):
    if platform.system() != "Linux":
        raise ValueError("capacity sampling requires Linux")
    memory = {}
    for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
        key, value = line.split(":", 1)
        if key in {"MemTotal", "MemAvailable"}:
            words = value.split()
            if len(words) != 2 or words[1] != "kB":
                raise ValueError("unexpected Linux memory units")
            memory[key] = int(words[0]) * 1024
    if not positive_integer(memory.get("MemTotal")) or not positive_integer(memory.get("MemAvailable")):
        raise ValueError("Linux available memory observation unavailable")
    path = Path(state_path).resolve(strict=True)
    filesystem = os.statvfs(path)
    return {
        "schema": "eden.capacity-sample/v1",
        "system": "Linux",
        "session": session,
        "sequence": sequence,
        "interval_seconds": interval,
        "at": time.time(),
        "monotonic_ns": time.monotonic_ns(),
        "filesystem_device": path.stat().st_dev,
        "disk_total": filesystem.f_blocks * filesystem.f_frsize,
        "disk_available": filesystem.f_bavail * filesystem.f_frsize,
        "mem_total": memory["MemTotal"],
        "mem_available": memory["MemAvailable"],
    }


def protected_bytes(path):
    """The SSH-authenticated operator or root owns every input record."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        details = os.fstat(stream.fileno())
        if not stat.S_ISREG(details.st_mode):
            raise ValueError("measurement record must be a regular file")
        if details.st_uid not in {0, os.geteuid()} or details.st_mode & 0o077:
            raise ValueError("measurement record must be private and operator-owned")
        if details.st_size > MAX_RECORD_BYTES:
            raise ValueError("measurement record exceeds 16 MiB")
        data = stream.read(MAX_RECORD_BYTES + 1)
        if len(data) > MAX_RECORD_BYTES:
            raise ValueError("measurement record exceeds 16 MiB")
        return data


def collect(state_path, output, interval, count=None, duration=None):
    count = parameters(interval, count, duration)
    if platform.system() != "Linux":
        raise ValueError("capacity sampling requires Linux")
    # The only writes are to the explicitly requested private observation file.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    session = str(uuid4())
    with os.fdopen(os.open(output, flags, 0o600), "w", encoding="utf-8") as stream:
        started = time.monotonic()
        for sequence in range(count):
            if sequence:
                delay = started + sequence * interval - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
            sample = capacity_sample(state_path, session, interval, sequence)
            stream.write(json.dumps(sample, sort_keys=True, allow_nan=False) + "\n")
            stream.flush()
        os.fsync(stream.fileno())
    return {"session": session, "samples": count, "output": str(output)}


def workload_definition(definition, operator, before):
    if not isinstance(definition, dict) or set(definition) != {
        "schema",
        "actor",
        "reviewed_at",
        "workloads",
    }:
        raise ValueError("explicit reviewed workload definition required")
    if (
        definition["schema"] != "eden.capacity-workloads/v1"
        or definition["actor"] != operator
        or not isinstance(operator, str)
        or not operator
    ):
        raise ValueError("workload definition requires the authenticated operator")
    reviewed = definition["reviewed_at"]
    names = definition["workloads"]
    if not finite_number(before) or not finite_number(reviewed) or not 0 < reviewed <= before:
        raise ValueError("workload definition must be reviewed before sampling")
    if (
        not isinstance(names, list)
        or not 3 <= len(names) <= MAX_WORKLOADS
        or any(
            not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", name) for name in names
        )
        or len(set(names)) != len(names)
    ):
        raise ValueError("review three to 32 distinct workload names")
    return sorted(names)


def summarize(samples, windows, operator, definition, current_time=None):
    current_time = time.time() if current_time is None else current_time
    if not isinstance(samples, list) or not 3 <= len(samples) <= MAX_COUNT:
        raise ValueError("between three and 17281 real samples required")
    if any(not isinstance(sample, dict) for sample in samples):
        raise ValueError("each sample must be an observation object")
    first = samples[0]
    names = workload_definition(definition, operator, first.get("at", 0))
    interval = first.get("interval_seconds")
    parameters(interval, count=len(samples))
    session = first.get("session")
    if not isinstance(session, str) or not session:
        raise ValueError("sample session identity missing")
    stable = ("system", "session", "interval_seconds", "filesystem_device", "disk_total", "mem_total")
    previous = None
    max_free = 0
    max_increment = 0
    minimum_memory = None
    for sequence, sample in enumerate(samples):
        if sample.get("schema") != "eden.capacity-sample/v1" or sample.get("system") != "Linux":
            raise ValueError("Linux capacity sample schema required")
        if any(sample.get(key) != first.get(key) for key in stable):
            raise ValueError("samples must share one session and filesystem")
        if sample.get("sequence") != sequence or isinstance(sample.get("sequence"), bool):
            raise ValueError("sample sequence missing, duplicate or reordered")
        at = sample.get("at")
        if not finite_number(at) or at <= 0 or at > current_time:
            raise ValueError("sample timestamp missing, invalid or from future")
        if not positive_integer(sample.get("monotonic_ns")):
            raise ValueError("monotonic sample timestamp missing")
        for key in ("disk_total", "mem_total", "mem_available"):
            if not positive_integer(sample.get(key)):
                raise ValueError("capacity observation missing or invalid")
        if not isinstance(sample.get("filesystem_device"), int) or isinstance(
            sample.get("filesystem_device"), bool
        ):
            raise ValueError("filesystem identity missing")
        free = sample.get("disk_available")
        if not isinstance(free, int) or isinstance(free, bool) or not 0 <= free <= sample["disk_total"]:
            raise ValueError("available disk observation missing or invalid")
        if sample["mem_available"] > sample["mem_total"]:
            raise ValueError("available memory exceeds total memory")
        if previous is not None:
            wall_delta = at - previous["at"]
            monotonic_delta = (sample["monotonic_ns"] - previous["monotonic_ns"]) / 1e9
            if not interval * 0.8 <= wall_delta <= interval * 1.5 + 1:
                raise ValueError("samples missing, reordered or gapped")
            if monotonic_delta <= 0 or abs(wall_delta - monotonic_delta) > 1:
                raise ValueError("sample clock changed or monotonic order invalid")
        max_free = max(max_free, free)
        max_increment = max(max_increment, max_free - free)
        minimum_memory = (
            min(minimum_memory, sample["mem_available"])
            if minimum_memory is not None
            else sample["mem_available"]
        )
        previous = sample
    if samples[-1]["at"] - first["at"] > MAX_DURATION + 1:
        raise ValueError("measurement period exceeds 24 hours")
    if not isinstance(windows, dict) or windows.get("schema") != "eden.workload-windows/v1":
        raise ValueError("protected operator workload windows required")
    if not operator or windows.get("actor") != operator:
        raise ValueError("workload window actor differs from authenticated operator")
    recorded = windows.get("recorded_at")
    if not finite_number(recorded) or recorded > current_time or recorded < samples[-1]["at"]:
        raise ValueError("operator record must follow observations and cannot be future dated")
    workload_records = windows.get("workloads", {})
    if not isinstance(workload_records, dict) or set(workload_records) != set(names):
        raise ValueError("windows must exactly match the reviewed workload definition")
    starts, ends = [], []
    for name in names:
        record = workload_records[name]
        if not isinstance(record, dict):
            raise ValueError("invalid workload window")
        start, end = record.get("start"), record.get("end")
        if (
            not finite_number(start)
            or not finite_number(end)
            or not first["at"] <= start < end <= samples[-1]["at"]
        ):
            raise ValueError(name + " window must be wholly covered by observations")
        evidence = record.get("evidence_sha256")
        if (
            not isinstance(evidence, str)
            or len(evidence) != 64
            or any(character not in "0123456789abcdef" for character in evidence)
        ):
            raise ValueError(name + " workload requires operator evidence digest")
        starts.append(start)
        ends.append(end)
    overlap_start, overlap_end = max(starts), min(ends)
    overlap_samples = [sample for sample in samples if overlap_start <= sample["at"] <= overlap_end]
    if overlap_end - overlap_start < 2 * interval or len(overlap_samples) < 3:
        raise ValueError("reviewed workloads need three observations in their common overlap")
    return {
        "peak_overlap": {
            "observed": True,
            "required_workloads": names,
            "definition_sha256": hashlib.sha256(
                json.dumps(definition, sort_keys=True, allow_nan=False).encode()
            ).hexdigest(),
            "peak_disk_increment_bytes": max_increment,
            "min_available_memory_bytes": minimum_memory,
            "session": session,
            "samples": len(samples),
            "overlap_samples": len(overlap_samples),
            "overlap_start": overlap_start,
            "overlap_end": overlap_end,
            "operator": operator,
            "measurement_start": first["at"],
            "measurement_end": samples[-1]["at"],
        }
    }


def summarize_files(sample_path, windows_path, operator, definition_path):
    sample_bytes = protected_bytes(sample_path)
    windows_bytes = protected_bytes(windows_path)
    definition_bytes = protected_bytes(definition_path)
    if not sample_bytes.endswith(b"\n"):
        raise ValueError("sample record is incomplete")
    samples = [json.loads(line) for line in sample_bytes.splitlines()]
    result = summarize(samples, json.loads(windows_bytes), operator, json.loads(definition_bytes))
    result["peak_overlap"]["sample_sha256"] = hashlib.sha256(sample_bytes).hexdigest()
    result["peak_overlap"]["windows_sha256"] = hashlib.sha256(windows_bytes).hexdigest()
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("sample")
    sample.add_argument("--state-path", required=True)
    sample.add_argument("--output", required=True)
    sample.add_argument("--interval", type=float, default=5)
    length = sample.add_mutually_exclusive_group(required=True)
    length.add_argument("--count", type=int)
    length.add_argument("--duration", type=float)
    summary = commands.add_parser("summarize")
    summary.add_argument("--samples", required=True)
    summary.add_argument("--windows", required=True)
    summary.add_argument("--operator", required=True)
    summary.add_argument("--definition", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "sample":
            result = collect(args.state_path, args.output, args.interval, args.count, args.duration)
        else:
            result = summarize_files(args.samples, args.windows, args.operator, args.definition)
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"decision": "blocked", "reason": str(error)}))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
