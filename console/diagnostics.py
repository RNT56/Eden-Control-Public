"""Private collector health and an independent, read-only heartbeat check."""

import argparse
import json
import os
from pathlib import Path
import time
from console.collectors import Cancellation
from typing import Any, Protocol

from deploy import servers
from deploy.threats import FRESH, Monitor

Record = dict[str, Any]


class ConsoleHealth(Protocol):
    started_at: int
    loop_at: int
    read_ms: float | None
    read_failures: int
    threats: Monitor


SCHEMA = "eden.console-heartbeat/v1"
LIMITS = {"console": 20, "sampler": 660, "observer": FRESH}


def source_samples(rows: list[Record], limit: int, now: int) -> Record:
    """Summarize sample ages without storing device identifiers in the heartbeat."""
    stamps = [r["at"] for r in rows if type(r.get("at")) is int]
    return dict(
        count=len(rows),
        at=min(stamps, default=None),
        limit=limit,
        missing=len(rows) - len(stamps),
        invalid=any(at > now + 30 for at in stamps)
        or any(r.get("health") in ("unavailable", "stale") or r.get("refresh_failed") for r in rows),
    )


def overdue(sources: dict[str, Record], now: int) -> list[str]:
    return [
        name
        for name, row in sources.items()
        if row["count"]
        and (
            row["missing"]
            or row["invalid"]
            or row["at"] is None
            or not -30 <= now - row["at"] <= row["limit"]
        )
    ]


def snapshot(server: ConsoleHealth) -> Record:
    now = int(time.time())
    status = getattr(server, "sync_status", {})
    started = server.started_at
    console = dict(
        state="current",
        last_success=server.loop_at,
        sample_at=server.loop_at,
        duration_ms=server.read_ms,
        failures=server.read_failures,
    )
    sampler = dict(
        state="disabled" if os.environ.get("EDEN_SYNC_ENABLED") == "0" else status.get("state", "pending"),
        last_success=status.get("last_success"),
        last_failure=status.get("last_failure"),
        sample_at=status.get("oldest_sample"),
        sources=status.get("sources", {}),
        transport=status.get("receiver", "pending"),
        duration_ms=round(status["duration"] * 1000, 2) if "duration" in status else None,
        failures=status.get("failures", 0),
    )
    monitor = server.threats
    with monitor.lock:
        series = list(monitor.histories.values())
        state = "disabled"
        if not monitor.readable:
            state = "unavailable"
        elif series:
            if any(row.failed for row in series):
                state = "unavailable"
            elif not all(row.at for row in series):
                state = "pending"
            else:
                state = "current"
        observer = dict(
            state=state,
            last_success=min((row.received for row in series), default=0) or None,
            sample_at=min((row.at for row in series), default=0) or None,
            duration_ms=max((row.ingest_ms for row in series if row.ingest_ms is not None), default=None),
            failures=sum(row.failures for row in series),
        )
        if series:
            observer["started"] = (
                min(row.started for row in series if not row.at) if state == "pending" else started
            )
    collectors: dict[str, Record] = getattr(server, "collector_health", dict)()
    return evaluate(
        dict(
            schema=SCHEMA,
            at=now,
            started=started,
            console=console,
            sampler=sampler,
            observer=observer,
            collectors=collectors,
            stopped=sorted(name for name, row in collectors.items() if row["failure"]),
        ),
        now,
    )


def evaluate(report: dict[str, Any], now: int) -> dict[str, Any]:
    if (
        report.get("schema") != SCHEMA
        or type(report.get("at")) is not int
        or type(report.get("started")) is not int
    ):
        raise ValueError("Invalid heartbeat")
    alerts = list(report.get("stopped", []))
    for name, collector in report.get("collectors", {}).items():
        if collector["overdue"] and name not in alerts:
            alerts.append(name)
    for key, limit in LIMITS.items():
        row = report[key]
        if not isinstance(row, dict):
            raise ValueError("Invalid collector")
        if key != "console" and row["state"] == "disabled":
            continue
        if key == "console" and not -5 <= now - report["at"] <= limit:
            alerts.append("heartbeat")
        sample = row.get("sample_at")
        stale = False
        if key == "sampler" and row.get("sources"):
            row["overdue"] = overdue(row["sources"], now)
            stale = bool(row["overdue"])
            if not any(group["count"] for group in row["sources"].values()) and row["state"] == "current":
                row["state"] = "empty"
        row["age_seconds"] = max(0, now - sample) if type(sample) is int else None
        success = row.get("last_success")
        if row["state"] == "pending":
            if -5 <= now - row.get("started", report["started"]) <= limit:
                continue
        if (
            (row["state"] != "current" and not (key == "sampler" and row["state"] == "empty"))
            or stale
            or (key == "sampler" and not row.get("sources") and sample is None)
            or type(success) is not int
            or not -5 <= now - success <= limit
            or (sample is not None and not row.get("sources") and not -30 <= now - sample <= limit)
        ):
            if key not in alerts:
                alerts.append(key)
            if row["state"] != "unavailable":
                row["state"] = "stale"
    return dict(report, alerts=alerts)


def publish(server: ConsoleHealth, directory: Path, stop: Cancellation) -> None:
    while not stop.is_set():
        try:
            servers.write_record(directory / "heartbeat.json", snapshot(server))
        except (ValueError, KeyError, TypeError, OSError):
            # The independent check detects silence, including a failed write.
            pass
        stop.wait(5)


def check(project: str | Path, now: int | None = None) -> Record:
    try:
        local = Path(project).resolve(strict=True) / ".local"
        path = local / "console"
        if local.is_symlink() or path.is_symlink():
            raise ValueError("Invalid console directory")
        report = servers.read_record(path / "heartbeat.json", 16384)
        return evaluate(report, int(time.time()) if now is None else now)
    except (ValueError, TypeError, KeyError, OSError, AttributeError, RecursionError):
        return {"schema": SCHEMA, "alerts": ["heartbeat"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    report = check(parser.parse_args().project)
    print(json.dumps({"alerts": report["alerts"], "at": report.get("at")}))
    return int(bool(report["alerts"]))


if __name__ == "__main__":
    raise SystemExit(main())
