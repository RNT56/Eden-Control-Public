"""Opt-in observer for a reviewed read-only Compose deployment."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import stat
import time

from deploy import fleet, ops

STATE = Path("state")
INTERVAL = 300
WINDOW = 577
MEMORY = ops.SERVICE_MEMORY
PEERS = "{{.Name}} {{.State.StartedAt}} {{.RestartCount}} {{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}"


def command(*args):
    return subprocess.run(
        args, check=True, capture_output=True, timeout=25, text=True, stdin=subprocess.DEVNULL
    ).stdout.strip()


def require(value, message):
    if not value:
        raise ValueError(message)


def profile():
    path = STATE / "observer-profile.json"
    require(path.is_file() and not path.is_symlink(), "observer profile required")
    meta = path.stat()
    require(
        meta.st_uid == os.getuid() and not meta.st_mode & 0o077 and meta.st_size <= 65536,
        "observer profile must be private and operator-owned",
    )
    data = ops.read_json(path)
    require(
        isinstance(data, dict)
        and set(data) == {"compose_project", "label", "configuration_files", "service_checks"},
        "invalid observer profile",
    )
    require(
        isinstance(data["compose_project"], str)
        and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", data["compose_project"]),
        "invalid Compose project",
    )
    for key in ("configuration_files", "service_checks"):
        require(isinstance(data[key], dict) and 0 < len(data[key]) <= 32, "observer checks required")
    require(len(data["service_checks"]) >= 2, "backup and independent restore checks required")
    identities = {"services", "observer-profile"}
    for section in ("configuration_files", "service_checks"):
        for key, row in data[section].items():
            require(
                isinstance(key, str)
                and re.fullmatch(r"[a-z][a-z0-9-]{0,62}", key)
                and key not in identities,
                "invalid check identity",
            )
            identities.add(key)
            member = "path" if section == "configuration_files" else "unit"
            require(isinstance(row, dict) and set(row) == {member, "label"}, "invalid check")
            require(
                isinstance(row["label"], str)
                and 0 < len(row["label"]) <= 80
                and not any(ord(c) < 32 for c in row["label"]),
                "invalid check label",
            )
            require(isinstance(row[member], str), "invalid check target")
            if member == "path":
                file = Path(row[member])
                require(
                    file.is_absolute() and file.resolve() == file and file.is_file(),
                    "configuration check needs a local regular file",
                )
                meta = file.stat()
                require(
                    stat.S_ISREG(meta.st_mode)
                    and meta.st_uid in {0, os.getuid()}
                    and not meta.st_mode & 0o022
                    and meta.st_size <= 1048576,
                    "configuration file must be owner-controlled",
                )
            else:
                require(
                    re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@:-]{0,120}\.service", row[member]),
                    "invalid service unit",
                )
    require(
        isinstance(data["label"], str)
        and 0 < len(data["label"]) <= 80
        and not any(ord(c) < 32 for c in data["label"]),
        "invalid observer label",
    )
    units = [row["unit"] for row in data["service_checks"].values()]
    require(len(set(units)) == len(units), "service checks must use independent units")
    return data


def names(settings):
    project = settings["compose_project"]
    return project + "-coordinator-1", project + "_eden-state"


def project_checks(settings=None):
    settings = settings if settings is not None else profile()
    checks = {}
    for key, row in settings["service_checks"].items():
        try:
            result = command(
                "systemctl",
                "show",
                row["unit"],
                "-p",
                "Result,ExecMainStatus,ExecMainExitTimestamp",
            )
            fields = dict(line.split("=", 1) for line in result.splitlines())
            code = int(fields["ExecMainStatus"])
            status = "pass" if fields["Result"] == "success" and code == 0 else "fail"
            if not fields.get("ExecMainExitTimestamp"):
                status = "unknown"
            value = "exit-" + str(code)
        except (OSError, KeyError, ValueError, subprocess.SubprocessError):
            status, value = "unknown", "unavailable"
        checks[key] = {
            "scope": "project",
            "label": row["label"],
            "status": status,
            "fingerprint": value,
        }
    return checks


def host_checks():
    settings = profile()
    name, _ = names(settings)
    ids = command("docker", "ps", "-q", "--no-trunc").split()
    if not ids or not all(re.fullmatch(r"[a-f0-9]{64}", part) for part in ids):
        raise ValueError("running container inventory unavailable")
    peers = sorted(
        line
        for line in command("docker", "inspect", "-f", PEERS, *ids).splitlines()
        if not line.startswith("/" + name + " ")
    )
    ok = peers and all(line.endswith(" healthy") for line in peers)
    checks = {
        "observer-profile": dict(
            scope="host",
            label="Observer configuration",
            status="pass",
            fingerprint=ops.baseline_digest(settings),
        ),
        "services": dict(
            scope="host",
            label=f"{len(peers)} existing services",
            status="pass" if ok else "fail",
            fingerprint=ops.baseline_digest(peers),
        ),
        **project_checks(settings),
    }
    for key, row in settings["configuration_files"].items():
        try:
            digest, status = ops.digest(Path(row["path"])), "pass"
        except OSError:
            digest, status = "unavailable", "unknown"
        checks[key] = dict(scope="host", label=row["label"], status=status, fingerprint=digest)
    return checks, peers


def image_id(image):
    require(re.fullmatch(r"eden-control@sha256:[0-9a-f]{64}", image), "immutable release required")
    return command("docker", "image", "inspect", image, "--format", "{{.Id}}")


def capture_baseline():
    require(not (STATE / "baseline.json").exists(), "baseline already frozen")
    settings = profile()
    name, volume = names(settings)
    require(
        not command("docker", "ps", "-aq", "--filter", "name=^/" + re.escape(name) + "$"),
        "existing Eden service",
    )
    require(
        not command("docker", "volume", "ls", "-q", "--filter", "name=^" + re.escape(volume) + "$"),
        "existing volume",
    )
    checks, peers = host_checks()
    baseline = {
        "schema": "eden.passive-baseline/v1",
        "at": ops.now(),
        "actor": command("id", "-un"),
        "checks": checks,
    }
    inventory = ops.inventory(STATE)
    inventory["state_bytes"] = 0  # No volume exists, as verified above.
    ops.atomic_json(STATE / "peers.json", peers)
    ops.atomic_json(STATE / "inventory.json", inventory)
    ops.atomic_json(STATE / "baseline.json", baseline)
    return {"inventory": inventory, "baseline": baseline}


def inspect_service(release):
    settings = profile()
    name, volume = names(settings)
    # Inspect the explicitly selected coordinator.
    cfg = json.loads(command("docker", "inspect", "--type", "container", name))[0]
    host, process, runtime = cfg["HostConfig"], cfg["Config"], cfg["State"]
    mounts = cfg["Mounts"]
    env = dict(item.split("=", 1) for item in process["Env"])
    safe = (
        cfg["Image"] == release["config"]
        and process["Image"] == release["image"]
        and not host["Privileged"]
        and host["ReadonlyRootfs"]
        and host["NetworkMode"] == "none"
        and not host["PortBindings"]
        and not host["CapAdd"]
        and host["CapDrop"] == ["ALL"]
        and host["SecurityOpt"] in (["no-new-privileges:true"], ["no-new-privileges"])
        and host["Memory"] == MEMORY
        and host["MemorySwap"] == MEMORY
        and host["NanoCpus"] == 500000000
        and host["PidsLimit"] == ops.SERVICE_PIDS
        and process["User"] == "10001:10001"
        and process["Cmd"] == ["python3", "-m", "coordinator", "serve"]
        and not process["Entrypoint"]
        and env.get("EDEN_READ_ONLY") == "1"
        and env.get("EDEN_DB") == "/state/eden.sqlite3"
        and not (
            set(env)
            - {
                "PATH",
                "LANG",
                "GPG_KEY",
                "PYTHON_VERSION",
                "PYTHON_SHA256",
                "EDEN_READ_ONLY",
                "EDEN_DB",
                "PYTHONDONTWRITEBYTECODE",
                "PYTHONUNBUFFERED",
            }
        )
        and len(mounts) == 1
        and mounts[0]["Type"] == "volume"
        and mounts[0]["Name"] == volume
        and mounts[0]["Destination"] == "/state"
        and host.get("Tmpfs", {}).get("/tmp")
        == "rw,noexec,nosuid,nodev,size=16777216,uid=10001,gid=10001,mode=0700"
    )
    require(safe, "unexpected container authority, resources or release identity")
    require(runtime["Running"], "coordinator is not running")
    return {
        "canary_id": cfg["Id"],
        "restarts": cfg["RestartCount"],
        "pid": runtime["Pid"],
        "started": runtime["StartedAt"],
        "health": runtime["Health"]["Status"],
    }


def measure(release, baseline, previous):
    identity = inspect_service(release)
    cid = identity["canary_id"]
    require(cid == release["canary_id"], "container replaced during observation")
    # Prefer cgroup counters over running a continuous docker stats process.
    group = Path("/sys/fs/cgroup/system.slice") / ("docker-" + cid + ".scope")
    memory = int((group / "memory.current").read_text())
    usage = int(dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())["usage_usec"])
    timestamp = time.monotonic_ns()
    metrics = ops.inventory(STATE)
    status = json.loads(command("docker", "exec", cid, "python3", "-m", "coordinator", "status"))
    size = int(
        command(
            "docker",
            "exec",
            cid,
            "python3",
            "-c",
            "from deploy.ops import directory_bytes; print(directory_bytes('/state'))",
        )
    )
    checks, peers = host_checks()
    ctrl = status["read_only"] is True and status["counts"] == {} and status["pending_operations"] == 0
    healthy = identity["health"] == "healthy"
    if previous:
        healthy &= previous["started"] == identity["started"] and previous["canary_id"] == cid
    elapsed = timestamp - previous["clock_ns"] if previous else 0
    cpu = (
        round(100000 * (usage - previous["usage_us"]) / elapsed, 4)
        if previous and elapsed > 0 and usage >= previous["usage_us"]
        else None
    )
    return dict(
        metrics,
        at=ops.now(),
        state_bytes=size,
        canary_id=cid,
        image=release["image"],
        started=identity["started"],
        health=identity["health"],
        heartbeat_at=status["heartbeat_at"],
        unexpected_restarts=identity["restarts"] if healthy else None,
        credentials="read-only" if ctrl else "invalid",
        admission=status["admission"],
        publication=status["publication"],
        checks=checks,
        baseline_digest=ops.baseline_digest(baseline),
        evidence_integrity="verified" if ctrl else "unknown",
        credential_incident=not ctrl,
        required_free_disk_bytes=max(10 * ops.GIB, metrics["disk_total"] // 5) + ops.STATE_BUDGET,
        peers_unchanged=peers == ops.read_json(STATE / "peers.json"),
        load=os.getloadavg()[0],
        memory_bytes=memory,
        clock_ns=timestamp,
        usage_us=usage,
        cpu_pct=cpu,
        restarts=identity["restarts"],
    )


def dashboard(samples, verdict):
    settings = profile()
    latest = samples[-1]
    elapsed = latest["at"] - samples[0]["at"]
    incidents = []
    for key, check in latest["checks"].items():
        if check["status"] != "pass":
            incidents.append(
                {
                    "project": "Project" if check["scope"] == "project" else settings["label"],
                    "label": check["label"],
                    "detail": check["fingerprint"]
                    if check["scope"] == "project"
                    else "Health check failed",
                }
            )
    for key in latest["watchdog"]["comparison"]["critical_differences"]:
        incidents.append(
            {
                "project": settings["label"],
                "label": latest["checks"][key]["label"],
                "detail": "Changed since startup",
            }
        )
    for issue in latest["watchdog"]["issues"]:
        incidents.append({"project": "Eden", "label": "Observer", "detail": issue})
    points = [
        dict(
            at=s["at"],
            cpu_pct=s["cpu_pct"],
            memory_bytes=s["memory_bytes"],
            mem_available=s["memory"]["MemAvailable"],
            disk_available=s["disk_available"],
            load=s["load"],
            state_bytes=s["state_bytes"],
            restarts=s["restarts"],
            health=s["health"],
            issues=s["watchdog"]["issues"],
        )
        for s in samples
    ]
    problems = [
        f
        for f in verdict["failures"]
        if f not in ("at least 577 five-minute samples required", "48-hour observation window incomplete")
    ]
    progress = "blocked" if problems else "observing" if verdict["failures"] else "operator-review-required"
    gates = [
        dict(
            id="installation",
            label="Private installation",
            state="open",
            reasons=["Isolated read-only service"],
        ),
        dict(
            id="observation",
            label="48-hour observation",
            state="closed" if problems else "observing",
            reasons=problems
            or (
                ["Awaiting 577 measurements over 48 hours"]
                if progress == "observing"
                else ["Human review required"]
            ),
        ),
        dict(
            id="workload",
            label="Live workloads",
            state="closed",
            reasons=[
                "Read-only mode",
                "Peak overlap and independent recovery unverified",
                "Worker qualification pending",
            ],
        ),
        dict(
            id="publication",
            label="Publication",
            state="closed",
            reasons=["No publisher credential", "Human approval required"],
        ),
        dict(
            id="release",
            label="App deployment",
            state="closed",
            reasons=["Separate project release approval required"],
        ),
    ]
    return dict(
        schema="eden.dashboard/v1",
        at=latest["at"],
        started_at=samples[0]["at"],
        hostname=settings["label"],
        mode="read-only",
        image=latest["image"],
        health=latest["health"],
        heartbeat_at=latest["heartbeat_at"],
        samples=points,
        memory_total=latest["memory"]["MemTotal"],
        disk_total=latest["disk_total"],
        cpu_count=latest["cpu_count"],
        cpu_limit=0.5,
        memory_limit=MEMORY,
        pids_limit=ops.SERVICE_PIDS,
        checks=latest["checks"],
        canary=dict(status=progress, count=len(samples), elapsed=elapsed, required=WINDOW),
        incidents=incidents,
        gates=gates,
    )


def collect_fleet(sample):
    """Optional display telemetry cannot affect the protected canary decision."""
    path = STATE / "fleet.json"
    try:
        try:
            previous = ops.read_json(path) if path.exists() else None
        except (OSError, ValueError, TypeError):
            previous = None
        snapshot = fleet.sanitize(
            fleet.collect(previous=previous, command=command, now=sample["at"], clock_ns=sample["clock_ns"])
        )
        if (
            not snapshot["complete"]
            or snapshot["at"] != sample["at"]
            or snapshot["clock_ns"] != sample["clock_ns"]
        ):
            return None
        ops.atomic_json(path, snapshot)
        return snapshot
    except Exception:
        # Container display metadata has no authority over checks, stop decisions,
        # candidate evidence or the original 48-hour sample sequence.
        return None


def collect(release):
    baseline = ops.read_json(STATE / "baseline.json")
    require(release["baseline_digest"] == ops.baseline_digest(baseline), "baseline changed")
    path = STATE / "samples.json"
    samples = ops.read_json(path) if path.exists() else []
    previous = samples[-1] if samples else None
    if previous and ops.now() - previous["at"] < INTERVAL - 5:
        return None
    sample = measure(release, baseline, previous)
    fleet_snapshot = collect_fleet(sample)
    sample["watchdog"] = ops.passive_watchdog(
        sample, previous["watchdog"] if previous else None, baseline=baseline
    )
    samples.append(sample)
    window = STATE / "window.json"
    if window.exists():
        # Preserve the first complete window unchanged and roll the live telemetry.
        sealed = ops.read_json(window)
        verdict = sealed["verdict"]
        samples = samples[-WINDOW:]
        view = dashboard(samples, verdict)
        view["started_at"] = sealed["start"]
        view["canary"].update(count=sealed["count"], elapsed=sealed["elapsed"])
    else:
        verdict = ops.passive_canary(samples, baseline)
        view = dashboard(samples, verdict)
        ops.atomic_json(STATE / "verdict.json", verdict)
        if len(samples) >= WINDOW and view["canary"]["elapsed"] >= 48 * 3600:
            ops.atomic_json(STATE / "initial-samples.json", samples)
            ops.atomic_json(
                window,
                dict(
                    start=view["started_at"],
                    count=len(samples),
                    elapsed=view["canary"]["elapsed"],
                    verdict=verdict,
                    sha256=ops.digest(STATE / "initial-samples.json"),
                ),
            )
    if fleet_snapshot is not None:
        view["fleet"] = fleet_snapshot
    ops.atomic_json(path, samples)
    ops.atomic_json(STATE / "dashboard.json", view)
    return sample


def run_observer(once=False):
    profile()
    release = ops.read_json(STATE / "release.json")
    require(image_id(release["image"]) == release["config"], "loaded image identity changed")
    with (STATE / "observer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ops.atomic_json(STATE / "observer.json", {"pid": os.getpid(), "at": ops.now()})
        failures = 0
        while True:
            try:
                sample = collect(release)
                failures = 0
            except (OSError, subprocess.SubprocessError) as error:
                # Retry temporary Docker or storage outages without inventing a sample.
                failures += 1
                if once or failures >= 5:
                    raise
                ops.atomic_json(STATE / "last-error.json", {"at": ops.now(), "kind": type(error).__name__})
                time.sleep(30)
                continue
            if sample and sample["watchdog"]["stop_service"]:
                # Preserve the volume. Never act on another compose project.
                if sample["canary_id"] == release["canary_id"]:
                    command("docker", "stop", "-t", "15", sample["canary_id"])
                raise ValueError("watchdog halted the passive trial")
            if once:
                return sample
            last = ops.read_json(STATE / "dashboard.json")
            # Use the original five-minute grid to avoid accumulating probe latency.
            due = last["started_at"] + INTERVAL * (1 + (last["at"] - last["started_at"]) // INTERVAL)
            if due - last["at"] < INTERVAL - 5:
                due = last["at"] + INTERVAL
            time.sleep(max(1, due - ops.now()))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["baseline", "check", "once", "observe"])
    action = parser.parse_args().action
    if action == "baseline":
        result = capture_baseline()
    elif action == "check":
        result = inspect_service(ops.read_json(STATE / "release.json"))
    else:
        result = run_observer(once=action == "once")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
