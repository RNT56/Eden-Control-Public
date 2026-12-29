"""Fetch one private coordinator dashboard over the existing authenticated SSH route."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import selectors
import shlex
import stat
import subprocess
import tempfile
import time

from adapters.settings import COORDINATOR_IP, COORDINATOR_USER, COORDINATOR_DASHBOARD
from deploy import fleet, ops

SSH_ARGV = (
    "ssh",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "BatchMode=yes",
    "-o",
    "ForwardAgent=no",
    "-o",
    "ClearAllForwardings=yes",
    "-o",
    "ConnectTimeout=8",
    (COORDINATOR_USER or "unconfigured") + "@" + (COORDINATOR_IP or "unconfigured.invalid"),
    shlex.join(["cat", "--", COORDINATOR_DASHBOARD or "/unconfigured"]),
)
MAX_BYTES = 2 * 1024 * 1024
MAX_STDERR = 8192
TIMEOUT = 15
MAX_AGE = 900
MAX_SAMPLES = 4096
HEALTH = {"healthy", "unhealthy", "starting", "stopped", "unknown"}


class SyncError(ValueError):
    """The last good snapshot remains intact when refresh cannot be trusted."""


def _canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _text(value, label, maximum=512):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or any(ord(char) < 32 for char in value)
    ):
        raise SyncError("Invalid " + label)
    return value


def _integer(value, label, minimum=0, maximum=2**63 - 1):
    if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
        raise SyncError("Invalid " + label)
    return value


def _number(value, label, minimum=0, maximum=1e15):
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or not minimum <= value <= maximum
    ):
        raise SyncError("Invalid " + label)
    return value


def _strings(value, label, maximum=64):
    if not isinstance(value, list) or len(value) > maximum:
        raise SyncError("Invalid " + label)
    return [_text(item, label) for item in value]


def _object(value, label):
    if not isinstance(value, dict):
        raise SyncError("Invalid " + label)
    return value


def target():
    if not COORDINATOR_IP or not COORDINATOR_USER:
        raise SyncError("Configure the coordinator address and dedicated account in private settings")
    return COORDINATOR_USER + "@" + COORDINATOR_IP


def _fetch(argv=None):
    """Bound both pipes while SSH is running, including a hostile oversized file."""
    if argv is None:
        target()
        if not COORDINATOR_DASHBOARD:
            raise SyncError("Configure the coordinator dashboard path in private settings")
        argv = (*SSH_ARGV[:-2], target(), shlex.join(["cat", "--", COORDINATOR_DASHBOARD]))
    process = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    deadline = time.monotonic() + TIMEOUT
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SyncError("Coordinator snapshot fetch timed out")
                for key, _ in selector.select(remaining):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    buffers[key.data].extend(chunk)
                    limit = MAX_BYTES if key.data == "stdout" else MAX_STDERR
                    if len(buffers[key.data]) > limit:
                        raise SyncError("Coordinator snapshot response exceeded its bound")
            try:
                code = process.wait(timeout=max(0.001, deadline - time.monotonic()))
            except subprocess.TimeoutExpired as error:
                raise SyncError("Coordinator snapshot fetch timed out") from error
            if code:
                raise SyncError("Coordinator snapshot fetch failed with exit " + str(code))
            return bytes(buffers["stdout"])
    except OSError as error:
        raise SyncError("Coordinator snapshot transport unavailable") from error
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=2)
        process.stdout.close()
        process.stderr.close()


def validate(value, current_time=None):
    current_time = int(time.time()) if current_time is None else current_time
    value = _object(value, "dashboard")
    if value.get("schema") != "eden.dashboard/v1" or value.get("mode") != "read-only":
        raise SyncError("Unexpected dashboard identity or authority")
    hostname = _text(value.get("hostname"), "dashboard label", 80)
    if not hostname.isprintable() or not hostname.strip():
        raise SyncError("Invalid dashboard label")
    at = _integer(value.get("at"), "dashboard timestamp", 1)
    started = _integer(value.get("started_at"), "canary start", 1, at)
    heartbeat = _integer(value.get("heartbeat_at"), "heartbeat timestamp", 1, at + 30)
    if at > current_time + 30 or current_time - at > MAX_AGE:
        raise SyncError("Coordinator snapshot is stale or future dated")
    image = _text(value.get("image"), "image", 128)
    if not re.fullmatch(r"eden-control@sha256:[a-f0-9]{64}", image):
        raise SyncError("Dashboard image is not the fixed immutable coordinator image")
    health = value.get("health")
    if health not in HEALTH:
        raise SyncError("Invalid coordinator health")
    if health == "healthy" and at - heartbeat > 600:
        raise SyncError("Healthy coordinator has a stale heartbeat")
    memory_total = _integer(value.get("memory_total"), "host memory", 1)
    disk_total = _integer(value.get("disk_total"), "host disk", 1)
    cpu_count = _integer(value.get("cpu_count"), "host CPUs", 1, 1024)
    if (
        value.get("cpu_limit") != 0.5
        or value.get("memory_limit") != ops.SERVICE_MEMORY
        or value.get("pids_limit") != ops.SERVICE_PIDS
    ):
        raise SyncError("Unexpected coordinator resource limits")
    raw_samples = value.get("samples")
    if not isinstance(raw_samples, list) or not 1 <= len(raw_samples) <= MAX_SAMPLES:
        raise SyncError("Dashboard samples missing or excessive")
    samples = []
    previous_at = 0
    for raw in raw_samples:
        raw = _object(raw, "sample")
        sample_at = _integer(raw.get("at"), "sample timestamp", started, at)
        if sample_at <= previous_at:
            raise SyncError("Dashboard samples are duplicated or reordered")
        previous_at = sample_at
        cpu = raw.get("cpu_pct")
        if cpu is not None:
            cpu = _number(cpu, "service CPU", maximum=cpu_count * 100)
        sample_health = raw.get("health")
        if sample_health not in HEALTH:
            raise SyncError("Invalid sample health")
        samples.append(
            {
                "at": sample_at,
                "cpu_pct": cpu,
                "memory_bytes": _integer(raw.get("memory_bytes"), "service memory", maximum=memory_total),
                "mem_available": _integer(
                    raw.get("mem_available"), "available host memory", maximum=memory_total
                ),
                "disk_available": _integer(
                    raw.get("disk_available"), "available host disk", maximum=disk_total
                ),
                "state_bytes": _integer(raw.get("state_bytes"), "coordinator state bytes"),
                "load": _number(raw.get("load"), "host load", maximum=1000000),
                "restarts": _integer(raw.get("restarts"), "coordinator restarts"),
                "health": sample_health,
                "issues": _strings(raw.get("issues"), "sample issues"),
            }
        )
    if at - samples[-1]["at"] > 600:
        raise SyncError("Dashboard capacity observations are stale")
    raw_checks = _object(value.get("checks"), "checks")
    if not 1 <= len(raw_checks) <= 128:
        raise SyncError("Dashboard check count invalid")
    checks = {}
    for key, raw in raw_checks.items():
        key = _text(key, "check ID", 96)
        raw = _object(raw, "check")
        if raw.get("scope") not in {"host", "eden", "project"} or raw.get("status") not in {
            "pass",
            "fail",
            "unknown",
        }:
            raise SyncError("Invalid dashboard check scope or status")
        checks[key] = {
            "scope": raw["scope"],
            "status": raw["status"],
            "label": _text(raw.get("label"), "check label", 160),
        }
        if "fingerprint" in raw:
            checks[key]["fingerprint"] = _text(raw["fingerprint"], "check fingerprint", 256)
    canary = _object(value.get("canary"), "canary")
    count = _integer(canary.get("count"), "canary count", len(samples), 10000000)
    elapsed = _integer(canary.get("elapsed"), "canary elapsed", maximum=at - started + 30)
    if canary.get("required") != 577:
        raise SyncError("Unexpected canary observation requirement")
    canary = {
        "status": _text(canary.get("status"), "canary status", 96),
        "count": count,
        "elapsed": elapsed,
        "required": 577,
    }
    raw_gates = value.get("gates")
    if not isinstance(raw_gates, list) or not 1 <= len(raw_gates) <= 32:
        raise SyncError("Dashboard gates missing or excessive")
    gates = []
    ids = set()
    for raw in raw_gates:
        raw = _object(raw, "gate")
        gate_id = _text(raw.get("id"), "gate ID", 96)
        if gate_id in ids or raw.get("state") not in {"open", "closed", "observing"}:
            raise SyncError("Duplicate or invalid dashboard gate")
        ids.add(gate_id)
        gates.append(
            {
                "id": gate_id,
                "label": _text(raw.get("label"), "gate label", 160),
                "state": raw["state"],
                "reasons": _strings(raw.get("reasons"), "gate reasons"),
            }
        )
    incidents = value.get("incidents")
    if not isinstance(incidents, list) or len(incidents) > 128:
        raise SyncError("Invalid incident count")
    incidents = [
        {
            "label": _text(_object(raw, "incident").get("label"), "incident label", 160),
            "project": _text(raw.get("project"), "incident project", 96),
            "detail": _text(raw.get("detail"), "incident detail", 512),
        }
        for raw in incidents
    ]
    result = {
        "schema": "eden.dashboard/v1",
        "at": at,
        "started_at": started,
        "hostname": hostname,
        "mode": "read-only",
        "image": image,
        "health": health,
        "heartbeat_at": heartbeat,
        "samples": samples,
        "memory_total": memory_total,
        "disk_total": disk_total,
        "cpu_count": cpu_count,
        "cpu_limit": 0.5,
        "memory_limit": ops.SERVICE_MEMORY,
        "pids_limit": ops.SERVICE_PIDS,
        "checks": checks,
        "canary": canary,
        "gates": gates,
        "incidents": incidents,
    }
    if "fleet" in value:
        try:
            snapshot = fleet.sanitize(value["fleet"])
            if snapshot["complete"] and snapshot["at"] == at:
                result["fleet"] = snapshot
        except (ValueError, TypeError, KeyError, OverflowError):
            # Fleet display data cannot invalidate healthy coordinator evidence.
            pass
    return result


def _load_bounded(path, maximum=MAX_BYTES):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise SyncError("Snapshot input is not a regular file")
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise SyncError("Snapshot input exceeded its bound")
    return json.loads(data)


def _date(timestamp):
    return dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).isoformat(timespec="seconds")


def _notice_scope(root):
    path = root / ".local/legal/notice-scope.json"
    # Scope is an operator decision. Do not follow links or read a shared policy.
    for parent in (root / ".local", root / ".local/legal"):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise SyncError("Notice scope directory must be operator-controlled")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & 0o077
        ):
            raise SyncError("Notice scope must be a private operator-owned file")
        raw = handle.read(16385)
    if len(raw) > 16384:
        raise SyncError("Notice scope exceeded its bound")

    def unique(pairs):
        if len(pairs) != len(dict(pairs)):
            raise SyncError("Notice scope contains duplicate fields")
        return dict(pairs)

    scope = _object(json.loads(raw, object_pairs_hook=unique), "notice scope")
    if set(scope) != {"schema", "project", "checks"} or scope["schema"] != "eden.notice-scope/v1":
        raise SyncError("Invalid notice scope")
    project = scope["project"]
    if not isinstance(project, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", project):
        raise SyncError("Invalid notice project")
    checks = scope["checks"]
    if not isinstance(checks, list) or not 1 <= len(checks) <= 32:
        raise SyncError("Notice scope must list its required checks")
    expected = set()
    for check in checks:
        if (
            not isinstance(check, dict)
            or set(check) != {"surface", "locale"}
            or not isinstance(check["surface"], str)
            or not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", check["surface"])
            or not isinstance(check["locale"], str)
            or not re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,3}", check["locale"])
        ):
            raise SyncError("Invalid notice check")
        pair = check["surface"], check["locale"]
        if pair in expected:
            raise SyncError("Notice scope contains duplicate checks")
        expected.add(pair)
    return project, expected, hashlib.sha256(raw).hexdigest()


def _notice_findings(root, current_time):
    try:
        project, expected, scope_digest = _notice_scope(root)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return (
            [
                {
                    "label": "Notice scope unverified",
                    "project": "projects",
                    "detail": "Configure an independently reviewed notice scope before relying on local notice evidence.",
                }
            ],
            ["Notice check scope is unconfigured or invalid. Release readiness is unverified."],
            [],
        )
    try:
        legal = _object(_load_bounded(root / ".local/legal/public-baseline.json"), "local notice snapshot")
        if legal.get("schema") != "eden.public-notice-baseline/v1" or legal.get("project") != project:
            raise ValueError("unexpected legal snapshot binding")
        observed = dt.datetime.fromisoformat(legal["observed"])
        if observed.tzinfo is None or observed.timestamp() > current_time + 30:
            raise ValueError("invalid legal snapshot date")
        outcomes = legal["outcomes"]
        if (
            not isinstance(outcomes, list)
            or len(outcomes) != len(expected)
            or any(not isinstance(item, dict) for item in outcomes)
            or {(item.get("surface"), item.get("locale")) for item in outcomes} != expected
        ):
            raise ValueError("incomplete legal snapshot coverage")
        for item in outcomes:
            _integer(item.get("http_status"), "notice HTTP status", 100, 599)
            _strings(item.get("failures"), "notice failures", 32)
        failed = sum(item.get("http_status") != 200 or bool(item.get("failures")) for item in outcomes)
        evidence = [
            {
                "source": ".local/legal/public-baseline.json",
                "observed_at": int(observed.timestamp()),
                "project": project,
                "scope_sha256": scope_digest,
            }
        ]
        if failed:
            return (
                [
                    {
                        "label": "Notice snapshot failures",
                        "project": project,
                        "detail": "Snapshot "
                        + observed.isoformat(timespec="seconds")
                        + " recorded "
                        + str(failed)
                        + " of "
                        + str(len(outcomes))
                        + " configured notice checks failing. Current production status is unverified.",
                    }
                ],
                [
                    project
                    + " needs fresh notice checks and approved operator facts. The retained notice snapshot contains failures."
                ],
                evidence,
            )
        return [], [], evidence
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return (
            [
                {
                    "label": "Notice evidence unavailable",
                    "project": project,
                    "detail": "The retained local notice snapshot does not match the reviewed scope or cannot be verified.",
                }
            ],
            [project + " notice evidence is unavailable and needs review before release."],
            [],
        )


def _local_findings(root, current_time):
    incidents, reasons, evidence = _notice_findings(root, current_time)
    try:
        catalog = _object(_load_bounded(root / ".local/catalog.json"), "local catalog")
        if catalog.get("schema") != "eden.catalog/v1":
            raise ValueError("unexpected catalog")
        generated = _integer(catalog.get("generated_at"), "catalog timestamp", 1, current_time + 30)
        projects = _object(catalog.get("projects"), "catalog projects")
        if not 1 <= len(projects) <= 128:
            raise ValueError("invalid catalog count")
        evidence.append({"source": ".local/catalog.json", "observed_at": generated})
        for name, project in sorted(projects.items()):
            name = _text(name, "catalog project", 96)
            project = _object(project, "catalog project")
            if project.get("branch_protected") is not True:
                incidents.append(
                    {
                        "label": "Branch protection requires confirmation",
                        "project": name,
                        "detail": "Repository inventory snapshot "
                        + _date(generated)
                        + " did not confirm protected-branch controls. Current GitHub rules require review.",
                    }
                )
                reasons.append(
                    name + " branch protection was unconfirmed in the retained repository snapshot."
                )
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        incidents.append(
            {
                "label": "Repository release evidence unavailable",
                "project": "projects",
                "detail": "The retained local repository catalog could not establish branch protection.",
            }
        )
        reasons.append(
            "Repository branch-protection evidence is unavailable and needs review before release."
        )
    return incidents, reasons, evidence


def _check_replay(previous, current, source_digest):
    old_at = previous.get("at")
    if not isinstance(old_at, int):
        raise SyncError("Previous local dashboard timestamp is invalid")
    if current["at"] < old_at:
        raise SyncError("Coordinator snapshot moved backwards")
    old_digest = previous.get("sync", {}).get("source_sha256")
    if current["at"] == old_at and old_digest != source_digest:
        raise SyncError("Coordinator snapshot conflicts at an existing timestamp")
    old_started = previous.get("started_at", 0)
    if current["started_at"] < old_started:
        raise SyncError("Coordinator canary start moved backwards")
    if current["started_at"] == old_started:
        if current["image"] != previous.get("image"):
            raise SyncError("Coordinator image changed without a new canary")
        if (
            current["heartbeat_at"] < previous.get("heartbeat_at", 0)
            or current["canary"]["count"] < previous.get("canary", {}).get("count", 0)
            or current["canary"]["elapsed"] < previous.get("canary", {}).get("elapsed", 0)
        ):
            raise SyncError("Coordinator observation counters moved backwards")
    return current["at"] == old_at


def _save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".live-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(_canonical(value) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def _refresh_lock(destination):
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = destination.parent / ".refresh.lock"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(lock_path, flags, 0o600)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid() or details.st_mode & 0o077:
            raise SyncError("Local refresh lock must be private and operator-owned")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise SyncError("Another dashboard refresh is already saving") from error
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def refresh(project_root):
    root = Path(project_root).resolve(strict=True)
    if not root.is_dir():
        raise SyncError("Project root must be a directory")
    destination = root / ".local/coordinator/live.json"
    try:
        from deploy import secure

        data = _fetch(secure.ssh(root, "dashboard")) if secure.configured(root) else _fetch()
        if len(data) > MAX_BYTES:
            raise SyncError("Coordinator snapshot exceeded its bound")
        current_time = int(time.time())
        snapshot = validate(json.loads(data), current_time)
        source_digest = hashlib.sha256(_canonical(snapshot)).hexdigest()
        with _refresh_lock(destination):
            unchanged = (
                _check_replay(_load_bounded(destination), snapshot, source_digest)
                if destination.exists()
                else False
            )
            incidents, reasons, evidence = _local_findings(root, current_time)
            snapshot["incidents"].extend(incidents)
            if any(gate["id"] == "local-project-release-evidence" for gate in snapshot["gates"]):
                raise SyncError("Remote dashboard uses the reserved local release gate")
            snapshot["gates"].append(
                {
                    "id": "local-project-release-evidence",
                    "label": "Local project release evidence",
                    "state": "closed" if reasons else "open",
                    "reasons": reasons,
                }
            )
            snapshot["sync"] = {
                "status": "unchanged" if unchanged else "live",
                "fetched_at": current_time,
                "source_at": snapshot["at"],
                "age_seconds": max(0, current_time - snapshot["at"]),
                "source": "Coordinator SSH",
                "source_sha256": source_digest,
                "local_evidence": evidence,
            }
            _save(destination, snapshot)
        return snapshot
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as error:
        if isinstance(error, SyncError):
            raise
        raise SyncError("Coordinator dashboard refresh could not be validated") from error


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    try:
        snapshot = refresh(Path(__file__).resolve().parents[1])
    except SyncError as error:
        print("Eden-Control refresh failed. " + str(error) + ". Last good snapshot preserved.")
        return 2
    print(
        "Eden-Control "
        + snapshot["health"]
        + ". "
        + str(snapshot["canary"]["count"])
        + "/577 canary samples. Snapshot "
        + _date(snapshot["at"])
        + "."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
