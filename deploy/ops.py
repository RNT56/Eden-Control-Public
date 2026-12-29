"""Bounded host observations, admission, canary and encrypted metadata recovery."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shutil
from contextlib import closing
import sqlite3
import subprocess
import tempfile
import time

GIB = 1024**3
# The public Compose example caps the service and reserves an equal amount for host overhead.
SERVICE_MEMORY = 256 * 1024**2
SERVICE_PIDS = 64
HOST_RESERVE = SERVICE_MEMORY * 2
STATE_BUDGET = 2 * GIB
SCHEMA = "eden.host-preflight/v1"


def now():
    return int(time.time())


def read_json(path):
    with open(path, encoding="utf-8") as stream:
        return json.load(stream)


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as stream:
        os.chmod(stream.name, 0o600)
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")
        temporary = stream.name
    os.replace(temporary, path)


def digest(path):
    with open(path, "rb") as stream:
        return (
            hashlib.file_digest(stream, "sha256").hexdigest()
            if hasattr(hashlib, "file_digest")
            else hashlib.sha256(stream.read()).hexdigest()
        )


def number(value, default=0):
    return (
        value
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        else default
    )


def directory_bytes(root):
    total = 0
    for directory, _, filenames in os.walk(root, followlinks=False):
        for filename in filenames:
            path = Path(directory) / filename
            if path.is_file() and not path.is_symlink():
                total += path.stat().st_size
    return total


def inventory(path):
    """Read aggregate capacity only. Docker config and environment are excluded."""
    path = Path(path).resolve(strict=True)
    disk = shutil.disk_usage(path)
    filesystem = os.statvfs(path)
    memory = {}
    if Path("/proc/meminfo").exists():
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, raw = line.split(":", 1)
            if key in {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}:
                memory[key] = int(raw.split()[0]) * 1024
    return {
        "schema": "eden.host-inventory/v1",
        "at": now(),
        "system": os.uname().sysname,
        "cpu_count": os.cpu_count(),
        "disk_total": disk.total,
        "disk_available": disk.free,
        "inode_total": filesystem.f_files,
        "inode_available": filesystem.f_favail,
        "memory": memory,
        "state_bytes": directory_bytes(path),
    }


def preflight(sample, attestations, current_time=None, *, mode="workload", baseline=None):
    """Keep passive installation separate from permission to run workloads."""
    if mode == "passive":
        return passive_preflight(sample, attestations, baseline, current_time)
    if mode != "workload":
        raise ValueError("unknown preflight mode")
    current_time = now() if current_time is None else current_time
    failures = []
    if sample.get("schema") != "eden.host-inventory/v1" or sample.get("system") != "Linux":
        failures.append("fresh Linux inventory required")
    if not 0 <= current_time - sample.get("at", 0) <= 900:
        failures.append("inventory older than 15 minutes or from future")
    overlap = attestations.get("peak_overlap", {})
    peak = overlap.get("peak_disk_increment_bytes")
    if (
        not isinstance(peak, int)
        or isinstance(peak, bool)
        or peak < 0
        or overlap.get("observed") is not True
        or not isinstance(overlap.get("required_workloads"), list)
        or not 3 <= len(overlap["required_workloads"]) <= 32
        or any(
            not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", name)
            for name in overlap["required_workloads"]
        )
        or len(set(overlap["required_workloads"])) != len(overlap["required_workloads"])
        or not isinstance(overlap.get("definition_sha256"), str)
        or not re.fullmatch(r"[a-f0-9]{64}", overlap["definition_sha256"])
    ):
        failures.append("measured overlap of explicitly reviewed workloads required")
        peak = 0
    disk_floor = max(number(sample.get("disk_total")) * 0.20, 10 * GIB, 2 * peak)
    # Reserve the full permitted coordinator data budget before admitting it.
    if number(sample.get("disk_available")) - STATE_BUDGET < disk_floor:
        failures.append("disk reserve below required floor")
    if number(sample.get("memory", {}).get("MemAvailable")) - HOST_RESERVE < GIB:
        failures.append("available memory below 1 GiB after coordinator reserve")
    if number(overlap.get("min_available_memory_bytes")) - HOST_RESERVE < GIB:
        failures.append("measured peak available memory below reserve")
    if number(sample.get("state_bytes"), STATE_BUDGET) >= STATE_BUDGET:
        failures.append("coordinator state reaches 2 GiB budget")
    if number(sample.get("inode_total")) <= 0 or number(sample.get("inode_available")) < max(
        10000, number(sample.get("inode_total")) * 0.05
    ):
        failures.append("insufficient free inodes")
    requirements = (
        "local_pilot",
        "sample_recovery",
        "database_recovery",
        "offhost_encrypted_backup",
        "recovery_access",
        "private_access",
        "service_isolation",
        "proxy_inventory",
        "deploy_locks_inventory",
        "alert_delivery",
        "external_observer",
    )
    records = attestations.get("records", {})
    for key in requirements:
        record = records.get(key, {})
        if (
            record.get("status") != "verified"
            or not record.get("actor")
            or not record.get("evidence_sha256")
        ):
            failures.append(key + " lacks verified operator evidence")
        elif not isinstance(record.get("at"), int) or not 0 <= current_time - record["at"] <= 30 * 86400:
            failures.append(key + " evidence stale or from future")
        elif len(record["evidence_sha256"]) != 64 or any(
            c not in "0123456789abcdef" for c in record["evidence_sha256"]
        ):
            failures.append(key + " has invalid evidence digest")
    return {
        "schema": SCHEMA,
        "mode": "workload",
        "at": current_time,
        "decision": "blocked" if failures else "canary-ready",
        "failures": failures,
        "required_free_disk_bytes": int(disk_floor + STATE_BUDGET),
        "publication": "disabled",
        "admission": "disabled",
    }


def baseline_digest(baseline):
    """Bind every observation to the operator's frozen pre-installation facts."""
    return hashlib.sha256(
        json.dumps(baseline, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _baseline_errors(baseline, current_time, fresh=False):
    errors = []
    if not isinstance(baseline, dict) or baseline.get("schema") != "eden.passive-baseline/v1":
        return ["protected passive baseline required"]
    at = number(baseline.get("at"), -1)
    if at <= 0 or at > current_time or (fresh and current_time - at > 900):
        errors.append("baseline missing, stale or future timestamp")
    if not isinstance(baseline.get("actor"), str) or not baseline["actor"].strip():
        errors.append("baseline operator missing")
    checks = baseline.get("checks")
    if not isinstance(checks, dict) or not checks:
        return errors + ["baseline checks missing"]
    if not any(
        isinstance(record, dict) and record.get("scope") in {"host", "eden"} for record in checks.values()
    ):
        errors.append("baseline requires at least one host or coordinator safety check")
    for key, record in checks.items():
        if not isinstance(key, str) or not key or not isinstance(record, dict):
            errors.append("invalid baseline check")
            continue
        if record.get("scope") not in {"host", "eden", "project"} or record.get("status") not in {
            "pass",
            "fail",
            "unknown",
        }:
            errors.append(key + " has invalid baseline scope or status")
        if "fingerprint" in record and (
            not isinstance(record["fingerprint"], str) or not record["fingerprint"]
        ):
            errors.append(key + " has invalid baseline fingerprint")
    try:
        baseline_digest(baseline)
    except (TypeError, ValueError):
        errors.append("baseline is not a canonical finite JSON record")
    return errors


def compare_baseline(baseline, observation, current_time=None):
    """Report original incidents separately without claiming they are healthy."""
    current_time = now() if current_time is None else current_time
    errors = _baseline_errors(baseline, current_time)
    report = {
        "schema": "eden.baseline-comparison/v1",
        "regressions": [],
        "differences": [],
        "baseline_incidents": [],
        "unknowns": [],
        "critical_unknowns": [],
        "critical_differences": [],
        "missing_observations": [],
        "improvements": [],
        "errors": errors,
    }
    if errors:
        return report
    if not isinstance(observation, dict):
        errors.append("observation record missing")
        return report
    expected_digest = baseline_digest(baseline)
    report["baseline_digest"] = expected_digest
    if observation.get("baseline_digest") != expected_digest:
        errors.append("observation baseline digest mismatch")
    at = number(observation.get("at"), -1)
    if at < baseline["at"] or at > current_time:
        errors.append("observation timestamp invalid or before baseline")
    observed = observation.get("checks")
    if not isinstance(observed, dict):
        errors.append("observation checks missing")
        observed = {}
    for key, original in baseline["checks"].items():
        scope = original["scope"]
        before = original["status"]
        if before == "fail":
            report["baseline_incidents"].append(key)
        current = observed.get(key)
        current = current if isinstance(current, dict) else {}
        after = current.get("status", "unknown")
        if after not in {"pass", "fail", "unknown"}:
            after = "unknown"
        if current.get("scope", scope) != scope:
            errors.append(key + " observation changes protected scope")
        fingerprint_missing = "fingerprint" in original and not current.get("fingerprint")
        if key not in observed or after == "unknown" or fingerprint_missing:
            report["unknowns"].append(key)
            if scope in {"host", "eden"}:
                report["critical_unknowns"].append(key)
            if before != "unknown":
                report["missing_observations"].append(key)
        if before == "unknown" and key not in report["unknowns"]:
            # Learning the current status cannot reconstruct the pre-install state.
            report["unknowns"].append(key)
        if before == "pass" and after == "fail":
            report["regressions"].append(key)
        fingerprints_differ = (
            "fingerprint" in original and current.get("fingerprint") != original["fingerprint"]
        )
        if before != after or fingerprints_differ:
            report["differences"].append(key)
            if scope in {"host", "eden"}:
                report["critical_differences"].append(key)
        if before != "pass" and after == "pass":
            report["improvements"].append(key)
    for key in sorted(set(observed) - set(baseline["checks"])):
        report["differences"].append(key)
        report["unknowns"].append(key)
    return report


def _operator_record_errors(records, requirements, current_time):
    errors = []
    for key in requirements:
        record = records.get(key, {})
        if not isinstance(record, dict) or record.get("status") != "verified" or not record.get("actor"):
            errors.append(key + " lacks verified operator evidence")
            continue
        at = number(record.get("at"), -1)
        evidence = record.get("evidence_sha256")
        if not 0 <= current_time - at <= 30 * 86400:
            errors.append(key + " evidence stale or from future")
        if not isinstance(evidence, str) or not re.fullmatch(r"[a-f0-9]{64}", evidence):
            errors.append(key + " has invalid evidence digest")
    return errors


def passive_preflight(sample, attestations, baseline, current_time=None):
    """Admission for an isolated observer with no task or publication authority."""
    current_time = now() if current_time is None else current_time
    failures = _baseline_errors(baseline, current_time, fresh=True)
    if sample.get("schema") != "eden.host-inventory/v1" or sample.get("system") != "Linux":
        failures.append("fresh Linux inventory required")
    if not 0 <= current_time - number(sample.get("at"), -1) <= 900:
        failures.append("inventory older than 15 minutes or from future")
    disk_floor = max(number(sample.get("disk_total")) * 0.20, 10 * GIB)
    if number(sample.get("disk_available")) - STATE_BUDGET < disk_floor:
        failures.append("disk reserve below required floor")
    if number(sample.get("memory", {}).get("MemAvailable")) - HOST_RESERVE < GIB:
        failures.append("available memory below 1 GiB after coordinator reserve")
    if number(sample.get("state_bytes"), STATE_BUDGET) >= STATE_BUDGET:
        failures.append("coordinator state reaches 2 GiB budget")
    if number(sample.get("inode_total")) <= 0 or number(sample.get("inode_available")) < max(
        10000, number(sample.get("inode_total")) * 0.05
    ):
        failures.append("insufficient free inodes")
    records = attestations.get("records", {})
    if not isinstance(records, dict):
        records = {}
    failures.extend(
        _operator_record_errors(
            records, ("private_access", "service_isolation", "coordinator_recovery"), current_time
        )
    )
    open_findings = []
    if not _baseline_errors(baseline, current_time):
        for key, record in baseline["checks"].items():
            if record["status"] != "pass":
                open_findings.append({"id": key, "scope": record["scope"], "status": record["status"]})
                if record["scope"] in {"host", "eden"}:
                    failures.append(key + " host or coordinator baseline is not passing")
    return {
        "schema": SCHEMA,
        "mode": "passive",
        "at": current_time,
        "decision": "blocked" if failures else "canary-ready",
        "failures": failures,
        "required_free_disk_bytes": int(disk_floor + STATE_BUDGET),
        "baseline_digest": baseline_digest(baseline)
        if not _baseline_errors(baseline, current_time)
        else None,
        "open_findings": open_findings,
        "admission": "disabled",
        "publication": "disabled",
        "workload": "disabled",
        "scope": "read-only-coordinator-only",
        "workload_preflight": "separately-required",
    }


def passive_watchdog(sample, previous=None, current_time=None, *, baseline):
    current_time = now() if current_time is None else current_time
    previous = previous or {}
    comparison = compare_baseline(baseline, sample, current_time)
    issues = list(comparison["errors"])
    issues.extend("baseline regression " + key for key in comparison["regressions"])
    issues.extend(
        "host or coordinator observation unavailable " + key for key in comparison["critical_unknowns"]
    )
    at = number(sample.get("at"), -1)
    if not 0 <= current_time - at <= 600:
        issues.append("passive observation missing or stale")
    heartbeat = number(sample.get("heartbeat_at"), -1)
    if not 0 <= current_time - heartbeat <= 600:
        issues.append("coordinator heartbeat missing or stale")
    if number(sample.get("disk_available")) < number(sample.get("required_free_disk_bytes"), 12 * GIB):
        issues.append("disk floor breached")
    if number(sample.get("memory", {}).get("MemAvailable")) < GIB:
        issues.append("available host memory below 1 GiB")
    if number(sample.get("state_bytes"), STATE_BUDGET) >= STATE_BUDGET:
        issues.append("state budget reached")
    if (
        not isinstance(sample.get("unexpected_restarts"), int)
        or isinstance(sample.get("unexpected_restarts"), bool)
        or sample["unexpected_restarts"] != 0
    ):
        issues.append("coordinator restart present or unavailable")
    authority_exceeded = (
        sample.get("credentials") != "read-only"
        or sample.get("admission") != "disabled"
        or sample.get("publication") != "disabled"
    )
    immediate = (
        any(
            "digest mismatch" in error or "changes protected scope" in error
            for error in comparison["errors"]
        )
        or authority_exceeded
        or sample.get("evidence_integrity") != "verified"
        or sample.get("credential_incident") is not False
    )
    if authority_exceeded:
        issues.append("passive authority exceeded or unavailable")
    if sample.get("evidence_integrity") != "verified" or sample.get("credential_incident") is not False:
        issues.append("coordinator evidence integrity or credential incident")
    failures = number(previous.get("consecutive_failures")) + 1 if issues else 0
    alerted = bool(issues) and (immediate or failures >= 2)
    return {
        "schema": "eden.watchdog/v1",
        "mode": "passive",
        "at": current_time,
        "issues": issues,
        "comparison": comparison,
        "consecutive_failures": failures,
        "alert": alerted,
        "recovery_notification": not issues and bool(previous.get("alert")),
        "stop_admission": True,
        "stop_publication": True,
        "stop_service": immediate or alerted,
        "stop_canary": immediate or alerted,
        "workload": "disabled",
        "independent_findings": comparison["baseline_incidents"],
        "unknowns": comparison["unknowns"],
    }


def watchdog(sample, previous=None, current_time=None, *, mode="workload", baseline=None):
    if mode == "passive":
        return passive_watchdog(sample, previous, current_time, baseline=baseline)
    if mode != "workload":
        raise ValueError("unknown watchdog mode")
    current_time = now() if current_time is None else current_time
    previous = previous or {}
    issues = []
    age_limits = {"heartbeat_at": 600, "backup_at": 26 * 3600, "restore_at": 32 * 86400}
    for field, limit in age_limits.items():
        value = sample.get(field)
        if not isinstance(value, int) or value > current_time or current_time - value > limit:
            issues.append(field + " missing or stale")
    if number(sample.get("disk_available")) < number(sample.get("required_free_disk_bytes"), 12 * GIB):
        issues.append("disk floor breached")
    if number(sample.get("state_bytes"), STATE_BUDGET) >= STATE_BUDGET:
        issues.append("state budget reached")
    for key in ("blocked_queue_age_seconds", "lease_age_seconds"):
        if sample.get(key) is None:
            issues.append(key + " unavailable")
    if number(sample.get("lease_age_seconds"), 91) > 90:
        issues.append("lease expired")
    if number(sample.get("blocked_queue_age_seconds"), 3601) > 3600:
        issues.append("blocked queue exceeds one hour")
    for key in ("orphaned_previews", "public_check_failures", "unexpected_restarts"):
        if not isinstance(sample.get(key), int) or sample[key] > 0:
            issues.append(key + " present or unavailable")
    if sample.get("cost_limit_ok") is not True:
        issues.append("cost limit missing or exceeded")
    immediate = (
        sample.get("evidence_integrity") != "verified" or sample.get("credential_incident") is not False
    )
    if immediate:
        issues.append("evidence integrity or credential incident")
    failures = previous.get("consecutive_failures", 0) + 1 if issues else 0
    alerted = bool(issues) and (immediate or failures >= 2)
    return {
        "schema": "eden.watchdog/v1",
        "at": current_time,
        "issues": issues,
        "consecutive_failures": failures,
        "alert": alerted,
        "recovery_notification": not issues and bool(previous.get("alert")),
        "stop_admission": bool(issues),
        "stop_publication": bool(issues),
        "stop_service": immediate,
    }


def canary(samples, current_time=None, *, mode="workload", baseline=None):
    if mode == "passive":
        return passive_canary(samples, baseline, current_time)
    if mode != "workload":
        raise ValueError("unknown canary mode")
    current_time = now() if current_time is None else current_time
    failures = []
    if len(samples) < 577:
        failures.append("at least 577 five-minute samples required")
    times = [number(sample.get("at")) for sample in samples]
    if any(at > current_time + 60 for at in times):
        failures.append("future observations cannot complete a canary")
    identities = {(sample.get("canary_id"), sample.get("image")) for sample in samples}
    if len(identities) != 1 or any(not part for pair in identities for part in pair):
        failures.append("all observations must name the same canary and image")
    if not times or times[-1] - times[0] < 48 * 3600:
        failures.append("48-hour observation window incomplete")
    if any(b <= a or b - a > 660 for a, b in zip(times, times[1:])):
        failures.append("samples unordered or monitoring gap exceeds eleven minutes")
    for sample in samples:
        if (
            sample.get("credentials") != "read-only"
            or sample.get("admission") != "disabled"
            or sample.get("publication") != "disabled"
        ):
            failures.append("canary authority exceeded")
            break
        if (
            sample.get("application_regression") is not False
            or sample.get("backup_ok") is not True
            or sample.get("proxy_routes_unchanged") is not True
            or sample.get("watchdog_issues") != []
        ):
            failures.append("degradation, backup, proxy or monitoring failure")
            break
    return {
        "schema": "eden.canary/v1",
        "decision": "blocked" if failures else "operator-review-required",
        "failures": failures,
        "samples": len(samples),
        "automatic_promotion": False,
    }


def passive_canary(samples, baseline, current_time=None):
    """Qualify only the passive observation window, keeping workloads disabled."""
    current_time = now() if current_time is None else current_time
    if not isinstance(samples, list) or any(not isinstance(sample, dict) for sample in samples):
        return {
            "schema": "eden.canary/v1",
            "mode": "passive",
            "decision": "blocked",
            "failures": ["passive observations must be a list of records"],
            "automatic_promotion": False,
            "workload_promotion": False,
        }
    # Reuse the original time/identity/authority contract, then independently
    # evaluate scoped observations without inheriting unrelated application gates.
    timeline = [
        dict(
            sample,
            application_regression=False,
            backup_ok=True,
            proxy_routes_unchanged=True,
            watchdog_issues=[],
        )
        for sample in samples
    ]
    result = canary(timeline, current_time)
    failures = result["failures"]
    failures.extend(_baseline_errors(baseline, current_time))
    if not failures:
        for key, check in baseline["checks"].items():
            if check["scope"] in {"host", "eden"} and check["status"] != "pass":
                failures.append(key + " lacks passing host or coordinator baseline")
    if samples and current_time - number(samples[-1].get("at"), -1) > 660:
        failures.append("latest passive observation older than eleven minutes")
    findings, unknowns, differences = set(), set(), set()
    if not _baseline_errors(baseline, current_time):
        for sample in samples:
            verdict = passive_watchdog(sample, current_time=number(sample.get("at")), baseline=baseline)
            if verdict["issues"]:
                failures.extend(verdict["issues"])
            comparison = verdict["comparison"]
            # Missing a previously observed project check prevents proving the
            # window even though an existing unknown remains an independent item.
            if comparison["critical_differences"]:
                failures.append("host or coordinator baseline differences need review")
            if comparison["missing_observations"]:
                failures.append("previously observed baseline checks unavailable")
            findings.update(comparison["baseline_incidents"])
            unknowns.update(comparison["unknowns"])
            differences.update(comparison["differences"])
    result.update(
        mode="passive",
        decision="blocked" if failures else "operator-review-required",
        failures=list(dict.fromkeys(failures)),
        baseline_digest=baseline_digest(baseline) if not _baseline_errors(baseline, current_time) else None,
        independent_findings=sorted(findings),
        unknowns=sorted(unknowns),
        differences=sorted(differences),
        automatic_promotion=False,
        workload_promotion=False,
        admission="disabled",
        publication="disabled",
        permitted_next_action="human review of passive canary only",
        workload_preflight="separately-required",
    )
    return result


def snapshot_sqlite(source, destination):
    source = Path(source).resolve(strict=True)
    destination = Path(destination)
    if destination.exists():
        raise ValueError("snapshot destination must be absent")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(destination)) as snapshot:
            original.backup(snapshot)
            if snapshot.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("SQLite integrity check failed")
    os.chmod(destination, 0o600)


def repository_identity(repository: str) -> str:
    """Identify an explicitly supported remote endpoint without recording login details."""
    if not isinstance(repository, str) or not re.fullmatch(
        r"(?:sftp:(?:[\w.-]+@)?[\w.-]+:/[^\s]+|rest:https://[\w.-]+(?::[0-9]+)?/[^\s]*"
        r"|(?:s3|gs|azure|b2|swift):[A-Za-z0-9][^\s]*)",
        repository,
    ):
        raise ValueError("use a supported remote restic destination")
    return hashlib.sha256(repository.encode()).hexdigest()


def backup(source, output, recipient, restic_repository, *, expected_repository=None):
    output = Path(output).resolve()
    if output.exists() or not output.name.endswith(".age"):
        raise ValueError("encrypted destination must be absent and end in .age")
    if not recipient.startswith("age1") or any(char.isspace() for char in recipient):
        raise ValueError("use an age public recipient")
    destination = repository_identity(restic_repository)
    if destination != expected_repository:
        raise ValueError("backup destination differs from approved repository")
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="eden-backup-") as temporary:
        snapshot = Path(temporary) / "coordinator.sqlite3"
        snapshot_sqlite(source, snapshot)
        # Only established age and restic perform encryption and repository storage.
        subprocess.run(
            ["age", "--encrypt", "--recipient", recipient, "--output", str(output), str(snapshot)],
            check=True,
            timeout=120,
        )
        os.chmod(output, 0o600)
    with output.open("rb") as encrypted_stream:
        upload = subprocess.run(
            [
                "restic",
                "--repo",
                restic_repository,
                "backup",
                "--json",
                "--tag",
                "eden-control",
                "--stdin",
                "--stdin-filename",
                "coordinator.sqlite3.age",
            ],
            stdin=encrypted_stream,
            check=True,
            capture_output=True,
            text=True,
            timeout=900,
        )
    summaries = [json.loads(line) for line in upload.stdout.splitlines() if line.strip()]
    summary = next((entry for entry in summaries if entry.get("message_type") == "summary"), {})
    if not re.fullmatch("[a-f0-9]{64}", summary.get("snapshot_id") or ""):
        raise ValueError("off-host backup returned no snapshot identity")
    return {
        "schema": "eden.backup/v2",
        "repository_sha256": destination,
        "stored": True,
        "placement": "unverified",
        "at": now(),
        "encrypted_sha256": digest(output),
        "snapshot_id": summary["snapshot_id"],
        "offhost": False,
    }


def verify_recovery(receipt, placement, repository, target, identity):
    """Run on the independent recovery host with a separately reviewed placement record."""
    started = time.monotonic()
    destination = repository_identity(repository)
    if not isinstance(receipt, dict) or not isinstance(placement, dict):
        raise ValueError("backup and placement records required")
    snapshot = receipt.get("snapshot_id")
    if (
        receipt.get("schema") != "eden.backup/v2"
        or receipt.get("stored") is not True
        or receipt.get("repository_sha256") != destination
        or not isinstance(snapshot, str)
        or not re.fullmatch("[a-f0-9]{64}", snapshot)
        or type(receipt.get("at")) is not int
        or not 0 <= now() - receipt["at"]
        or placement.get("repository_sha256") != destination
        or placement.get("status") != "verified"
        or placement.get("independent") is not True
        or type(placement.get("at")) is not int
        or not 0 <= now() - placement["at"] < 86400
        or not isinstance(placement.get("actor"), str)
        or not placement["actor"].strip()
        or not isinstance(placement.get("evidence_sha256"), str)
        or not re.fullmatch("[a-f0-9]{64}", placement["evidence_sha256"])
    ):
        raise ValueError("verified independent placement and matching backup receipt required")
    with tempfile.TemporaryDirectory(prefix="eden-retrieve-") as work:
        archive = Path(work) / "coordinator.sqlite3.age"
        with archive.open("xb") as handle:
            subprocess.run(
                ["restic", "--repo", repository, "dump", snapshot, "/coordinator.sqlite3.age"],
                stdout=handle,
                stderr=subprocess.PIPE,
                check=True,
                timeout=900,
            )
        if digest(archive) != receipt.get("encrypted_sha256"):
            raise ValueError("retrieved archive differs from backup receipt")
        result = restore(archive, target, identity)
    return dict(
        result,
        schema="eden.recovery-check/v1",
        snapshot_id=snapshot,
        repository_sha256=destination,
        placement_evidence=placement["evidence_sha256"],
        placement_actor=placement["actor"],
        placement_at=placement["at"],
        at=now(),
        archive_sha256=receipt["encrypted_sha256"],
        offhost=True,
        backup_age_seconds=now() - receipt["at"],
        elapsed_seconds=round(time.monotonic() - started, 3),
        prior_image_compatibility="unverified",
        scheduling_resumed=False,
    )


def restore(encrypted, target, identity):
    target = Path(target).resolve()
    if target.exists() and any(target.iterdir()):
        raise ValueError("restore target must be empty")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = target / "coordinator.sqlite3"
    try:
        subprocess.run(
            [
                "age",
                "--decrypt",
                "--identity",
                str(Path(identity).resolve(strict=True)),
                "--output",
                str(db),
                str(Path(encrypted).resolve(strict=True)),
            ],
            check=True,
            timeout=120,
        )
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
            if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("restored database failed integrity check")
        os.chmod(db, 0o400)
        atomic_json(
            target / ".reconciliation-required",
            {
                "schema": "eden.restore/v1",
                "at": now(),
                "read_only": True,
                "side_effects": "disabled",
                "database_sha256": digest(db),
            },
        )
    except BaseException:
        # Preserve evidence but make every partial restore unusable by scheduling.
        atomic_json(target / ".restore-failed", {"at": now(), "side_effects": "disabled"})
        raise
    return read_json(target / ".reconciliation-required")


def rehearse_recovery(source, target, recipient, identity):
    started = time.monotonic()
    target = Path(target).resolve()
    if target.exists() and any(target.iterdir()):
        raise ValueError("recovery rehearsal target must be empty")
    with tempfile.TemporaryDirectory(prefix="eden-rehearsal-") as temporary:
        snapshot = Path(temporary) / "coordinator.sqlite3"
        archive = Path(temporary) / "coordinator.sqlite3.age"
        snapshot_sqlite(source, snapshot)
        subprocess.run(
            ["age", "--encrypt", "--recipient", recipient, "--output", str(archive), str(snapshot)],
            check=True,
            timeout=120,
        )
        result = restore(archive, target, identity)
        if result["database_sha256"] != digest(snapshot):
            raise ValueError("recovery rehearsal digest mismatch")
    return dict(
        result,
        schema="eden.recovery-rehearsal/v1",
        elapsed_seconds=round(time.monotonic() - started, 3),
        independent_offhost_recovery=False,
        prior_image_compatibility="unverified",
    )


def kill_switch(image):
    compose = str(Path(__file__).with_name("compose.yaml").resolve())
    environment = dict(os.environ, EDEN_IMAGE=image, EDEN_READ_ONLY="1")
    command = ["docker", "compose", "--project-name", "eden-control", "-f", compose]
    # Stopping the sole coordinator is effective even when SQLite or pause fails.
    try:
        paused = subprocess.run(
            command + ["exec", "-T", "coordinator", "python3", "-m", "coordinator", "pause", "--all"],
            env=environment,
            timeout=30,
            check=False,
            capture_output=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        paused = None
    subprocess.run(command + ["stop", "coordinator"], env=environment, timeout=60, check=True)
    return {
        "schema": "eden.kill-switch/v1",
        "at": now(),
        "service": "coordinator",
        "pause_recorded": paused is not None and paused.returncode == 0,
        "stopped": True,
        "state_preserved": True,
        "token_revocation": "operator-required",
        "external_compute_cleanup": "operator-required",
    }


def validate_compose(config, expected_image):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[a-f0-9]{64}", expected_image):
        raise ValueError("reviewed immutable image digest required")
    services = config.get("services", {})
    if set(services) != {"coordinator"}:
        raise ValueError("only the coordinator service is allowed")
    service = services["coordinator"]
    required = {
        "image": expected_image,
        "network_mode": "none",
        "read_only": True,
        "user": "10001:10001",
        "pids_limit": SERVICE_PIDS,
    }
    for key, value in required.items():
        if service.get(key) != value:
            raise ValueError("unsafe Compose property " + key)
    if service.get("command") != ["python3", "-m", "coordinator", "serve"]:
        raise ValueError("coordinator command changed")
    if service.get("cpus") not in (0.5, "0.5") or str(service.get("mem_limit")) != str(SERVICE_MEMORY):
        raise ValueError("CPU or memory limits changed")
    if str(service.get("memswap_limit")) != str(SERVICE_MEMORY):
        raise ValueError("swap limit changed")
    if service.get("environment", {}).get("EDEN_READ_ONLY") != "1":
        raise ValueError("initial canary must be read only")
    if service.get("environment", {}).get("EDEN_DB") != "/state/eden.sqlite3":
        raise ValueError("unexpected state database")
    if {str(item).upper() for item in service.get("cap_drop", [])} != {"ALL"}:
        raise ValueError("capabilities must all be dropped")
    if service.get("security_opt") not in (["no-new-privileges:true"], ["no-new-privileges"]):
        raise ValueError("no-new-privileges required")
    if service.get("healthcheck", {}).get("test", ["CMD", "python3", "-m", "coordinator", "status"]) != [
        "CMD",
        "python3",
        "-m",
        "coordinator",
        "status",
    ]:
        raise ValueError("unexpected health probe")
    for key in (
        "cap_add",
        "userns_mode",
        "post_start",
        "pre_stop",
        "device_cgroup_rules",
        "gpus",
        "ports",
        "privileged",
        "devices",
        "networks",
        "build",
        "pid",
        "ipc",
        "uts",
        "volumes_from",
        "env_file",
        "secrets",
        "configs",
        "entrypoint",
        "container_name",
        "group_add",
    ):
        if service.get(key):
            raise ValueError("forbidden Compose authority " + key)
    if set(service.get("environment", {})) - {
        "EDEN_READ_ONLY",
        "EDEN_DB",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONUNBUFFERED",
    }:
        raise ValueError("unexpected environment or credential injection")
    if service.get("tmpfs") != ["/tmp:rw,noexec,nosuid,nodev,size=16777216,uid=10001,gid=10001,mode=0700"]:
        raise ValueError("bounded private temporary space required")
    logging = service.get("logging", {})
    if logging != {"driver": "local", "options": {"max-size": "5m", "max-file": "2"}}:
        raise ValueError("bounded local logs required")
    if set(config.get("volumes", {})) != {"eden-state"}:
        raise ValueError("unexpected project volumes")
    volumes = service.get("volumes", [])
    if (
        len(volumes) != 1
        or volumes[0].get("type") != "volume"
        or volumes[0].get("source") != "eden-state"
        or volumes[0].get("target") != "/state"
    ):
        raise ValueError("only dedicated state volume allowed")
    definition = config["volumes"]["eden-state"]
    if (
        definition.get("name", "eden-control_eden-state") != "eden-control_eden-state"
        or definition.get("driver", "local") != "local"
    ):
        raise ValueError("dedicated local coordinator volume required")
    if config.get("volumes", {}).get("eden-state", {}).get("external") or config.get("volumes", {}).get(
        "eden-state", {}
    ).get("driver_opts"):
        raise ValueError("state volume cannot import host paths or external volumes")
    return True


def start_canary(inventory_path, attestations_path, image, *, mode="workload", baseline_path=None):
    baseline = read_json(baseline_path) if baseline_path else None
    result = preflight(
        read_json(inventory_path), read_json(attestations_path), mode=mode, baseline=baseline
    )
    if result["decision"] != "canary-ready":
        return result
    compose = str(Path(__file__).with_name("compose.yaml").resolve())
    environment = dict(os.environ, EDEN_IMAGE=image, EDEN_READ_ONLY="1")
    command = ["docker", "compose", "--project-name", "eden-control", "-f", compose]
    rendered = subprocess.run(
        command + ["config", "--format", "json"],
        env=environment,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    validate_compose(json.loads(rendered.stdout), image)
    subprocess.run(
        command + ["up", "-d", "--no-build", "--pull", "never", "coordinator"],
        env=environment,
        check=True,
        timeout=120,
    )
    return {
        "schema": "eden.canary-start/v1",
        "mode": mode,
        "baseline_digest": result.get("baseline_digest"),
        "at": now(),
        "image": image,
        "read_only": True,
        "admission": "disabled",
        "publication": "disabled",
        "promotion": "pending-48h-observation",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    kill = commands.add_parser("kill-switch")
    kill.add_argument("--image", required=True)
    rehearsal = commands.add_parser("rehearse-recovery")
    rehearsal.add_argument("--database", required=True)
    rehearsal.add_argument("--target", required=True)
    rehearsal.add_argument("--recipient", required=True)
    rehearsal.add_argument("--identity", required=True)
    start = commands.add_parser("start-canary")
    start.add_argument("--inventory", required=True)
    start.add_argument("--attestations", required=True)
    start.add_argument("--image", required=True)
    inv = commands.add_parser("inventory")
    inv.add_argument("--state", required=True)
    gate = commands.add_parser("preflight")
    gate.add_argument("--inventory", required=True)
    gate.add_argument("--attestations", required=True)
    watch = commands.add_parser("watchdog")
    watch.add_argument("--sample", required=True)
    watch.add_argument("--state", required=True)
    observe = commands.add_parser("canary")
    observe.add_argument("--samples", required=True)
    save = commands.add_parser("backup")
    save.add_argument("--database", required=True)
    save.add_argument("--output", required=True)
    save.add_argument("--recipient", required=True)
    save.add_argument("--repository", required=True)
    save.add_argument("--repository-sha256", required=True)
    verify = commands.add_parser("verify-recovery")
    for option in ("receipt", "placement", "repository", "target", "identity"):
        verify.add_argument("--" + option, required=True)
    recover = commands.add_parser("restore")
    recover.add_argument("--encrypted", required=True)
    recover.add_argument("--target", required=True)
    recover.add_argument("--identity", required=True)
    for scoped in (start, gate, watch, observe):
        scoped.add_argument("--mode", choices=("workload", "passive"), default="workload")
        scoped.add_argument("--baseline")
    args = parser.parse_args(argv)
    if (
        args.command in {"start-canary", "preflight", "watchdog", "canary"}
        and args.mode == "passive"
        and not args.baseline
    ):
        parser.error("passive mode requires --baseline")
    if args.command == "kill-switch":
        result = kill_switch(args.image)
    elif args.command == "rehearse-recovery":
        result = rehearse_recovery(args.database, args.target, args.recipient, args.identity)
    elif args.command == "start-canary":
        result = start_canary(
            args.inventory, args.attestations, args.image, mode=args.mode, baseline_path=args.baseline
        )
    elif args.command == "inventory":
        result = inventory(args.state)
    elif args.command == "preflight":
        result = preflight(
            read_json(args.inventory),
            read_json(args.attestations),
            mode=args.mode,
            baseline=read_json(args.baseline) if args.baseline else None,
        )
    elif args.command == "watchdog":
        result = watchdog(
            read_json(args.sample),
            read_json(args.state) if Path(args.state).exists() else None,
            mode=args.mode,
            baseline=read_json(args.baseline) if args.baseline else None,
        )
        atomic_json(args.state, result)
    elif args.command == "canary":
        result = canary(
            read_json(args.samples),
            mode=args.mode,
            baseline=read_json(args.baseline) if args.baseline else None,
        )
    elif args.command == "backup":
        result = backup(
            args.database,
            args.output,
            args.recipient,
            args.repository,
            expected_repository=args.repository_sha256,
        )
    elif args.command == "verify-recovery":
        result = verify_recovery(
            read_json(args.receipt), read_json(args.placement), args.repository, args.target, args.identity
        )
    else:
        result = restore(args.encrypted, args.target, args.identity)
    print(json.dumps(result, indent=2, sort_keys=True))
    unhealthy = (
        bool(result.get("issues")) if result.get("mode") == "passive" else result.get("stop_admission")
    )
    return 2 if result.get("decision") == "blocked" or unhealthy else 0


if __name__ == "__main__":
    raise SystemExit(main())
