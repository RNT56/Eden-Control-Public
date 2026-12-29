"""Print aggregate engineering measures for a private release review. No operator defaults."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
from typing import Any

Record = dict[str, Any]


def ledger(path: Path, now: int) -> Record:
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] != 3:
            raise ValueError("use a schema v3 ledger copy")
        pending, oldest = db.execute("""SELECT count(*), min(e.at) FROM outbox o JOIN events e USING(op)
                                     WHERE o.status!='done'""").fetchone()
        unresolved, count, maximum, average = db.execute("""SELECT count(*)-count(resolved),
            count(resolved),max(resolved-opened),avg(resolved-opened) FROM cleanup_obligations""").fetchone()
        attempts, missing, legacy, expired = db.execute("""SELECT count(*),
            count(CASE WHEN merge_receipt IS NULL AND deployed IS NOT NULL AND version>=0 THEN 1 END),
            count(CASE WHEN version<0 THEN 1 END), count(CASE WHEN reason='deadline' THEN 1 END)
            FROM release_history""").fetchone()
        if oldest is not None and oldest > now:
            raise ValueError("future outbox operation")
        return dict(
            open_operations=pending,
            oldest_open_seconds=now - oldest if oldest is not None else None,
            cleanup_open=unresolved,
            cleanup_completed=count,
            cleanup_max_seconds=maximum,
            cleanup_mean_seconds=average,
            observation_records=attempts,
            missing_merge_receipts=missing,
            legacy_observations=legacy,
            expired_windows=expired,
        )


def build(
    run: Record,
    *,
    now: int,
    database: Path | None = None,
    sites: list[Record] | None = None,
    heartbeat: Record | None = None,
    recovery: Record | None = None,
) -> Record:
    if (
        run.get("schema") != "eden.quality/v1"
        or not isinstance(run.get("results"), list)
        or not run.get("manifest_sha256")
    ):
        raise ValueError("use the JSON report from a completed quality check")
    results = run["results"]
    output: Record = dict(
        schema="eden.release-review/v1",
        at=now,
        revision=run["revision"],
        manifest_sha256=run["manifest_sha256"],
        dirty=run["dirty"],
        mode=run["mode"],
        checks=len(results),
        passed=run["passed"],
        failed_checks=sum(r["status"] != "passed" for r in results),
        skipped_test_executions=sum(r.get("skipped", 0) for r in results),
        omitted_exercises=run.get("not_run"),
        release_authorized=False,
        coordinator=ledger(database, now) if database else None,
        sites=None,
        monitoring=None,
        independent_recovery=None,
        duplicate_external_effects=None,
        alert_delivery=None,
        browser_suites=[s for r in results if r["status"] == "passed" for s in r.get("suites", [])],
        cold_start=next((r.get("cold_start") for r in results if r["name"] == "browser"), None),
        graphics_resources=next(
            (r.get("graphics_resources") for r in results if r["name"] == "browser"), None
        ),
        controls=next((r.get("controls") for r in results if r["name"] == "performance"), None),
    )
    if sites is not None:
        if not isinstance(sites, list) or any(
            row["result"] not in {"pending", "verified", "cancelled", "unverified", "reconciled"}
            for row in sites
        ):
            raise ValueError("invalid availability records")
        opened = [row["at"] for row in sites if row["result"] in {"pending", "unverified"}]
        if any(type(at) is not int or at > now for at in opened):
            raise ValueError("invalid dispatch timestamp")
        output["sites"] = dict(
            retained=len(sites),
            outstanding=len(opened),
            oldest_open_seconds=now - min(opened) if opened else None,
        )
    if heartbeat is not None:
        from console.diagnostics import evaluate

        observation = evaluate(heartbeat, now)
        output["monitoring"] = dict(
            alert_count=len(observation["alerts"]),
            overdue_sources=len(observation["sampler"].get("overdue", [])),
            sampled_at=observation["at"],
        )
    if recovery is not None:
        if (
            recovery.get("schema") != "eden.recovery-check/v1"
            or recovery.get("offhost") is not True
            or recovery.get("scheduling_resumed") is not False
            or not 0 < recovery["at"] <= now
        ):
            raise ValueError("independent recovery receipt required")
        output["independent_recovery"] = {
            k: recovery[k]
            for k in ("at", "backup_age_seconds", "elapsed_seconds", "prior_image_compatibility")
        }
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--database", type=Path)
    for name in ("sites", "heartbeat", "recovery"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()

    def read(path: Path | None) -> Any:
        return json.loads(path.read_bytes()) if path is not None else None

    try:
        summary = build(
            read(args.run),
            now=int(time.time()),
            database=args.database,
            sites=read(args.sites),
            heartbeat=read(args.heartbeat),
            recovery=read(args.recovery),
        )
        print(json.dumps(summary, indent=2, allow_nan=False))
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error) as error:
        parser.error("cannot evaluate supplied records (" + type(error).__name__ + ")")


if __name__ == "__main__":
    main()
