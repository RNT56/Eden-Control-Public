"""Private operator retention, with dry-run planning and separate removal audit."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import time
from uuid import uuid4

from .evidence import HEX, TTL, digest, encoded, private_write, recheck, require

METADATA_DAYS = 30
STAGES = ("offline", "pr-head")
TERMINAL = {"closed", "rejected", "cancelled"}


def _directory(path):
    path = Path(os.path.abspath(path))
    for ancestor in (*reversed(path.parents), path):
        value = ancestor.lstat()
        if not stat.S_ISDIR(value.st_mode):
            raise ValueError("unsafe directory path")
    value = path.stat()
    if value.st_uid != os.getuid() or value.st_mode & 0o077:
        raise ValueError("operator directory must be private and operator-owned")
    return path


def _database(path):
    path = Path(os.path.abspath(path))
    for ancestor in reversed(path.parents):
        if not stat.S_ISDIR(ancestor.lstat().st_mode):
            raise ValueError("unsafe database path")
    value = path.lstat()
    if (
        not stat.S_ISREG(value.st_mode)
        or value.st_nlink != 1
        or value.st_uid != os.getuid()
        or value.st_mode & 0o077
    ):
        raise ValueError("unsafe database file")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    connection.row_factory = sqlite3.Row
    return connection


def _files(directory):
    found = {}
    for path in directory.iterdir():
        require(path.name)
        value = path.lstat()
        if (
            not stat.S_ISREG(value.st_mode)
            or value.st_nlink != 1
            or value.st_uid != os.getuid()
            or value.st_mode & 0o077
            or not 0 < value.st_size <= 8 << 20
        ):
            raise ValueError("unsafe attempt entry")
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != (value.st_dev, value.st_ino):
                raise ValueError("attempt entry changed")
            content = stream.read((8 << 20) + 1)
        if len(content) != value.st_size:
            raise ValueError("attempt entry changed")
        found[path.name] = {
            "sha256": digest(content),
            "bytes": len(content),
            "device": value.st_dev,
            "inode": value.st_ino,
        }
    return found


def _eligible(row, root, stage, now):
    attempt = require(row["attempt"], HEX + "{32}")
    require(row["digest"], HEX + "{64}")
    if row["stage"] != stage or row["uri"] != f"private://{stage}/{attempt}":
        raise ValueError("foreign stage or URI")
    directory = _directory(root / attempt)
    inventory = _files(directory)
    if "index.json" not in inventory or inventory["index.json"]["bytes"] > 512 * 1024:
        raise ValueError("missing or oversized sealed index")
    if inventory["index.json"]["sha256"] != row["digest"]:
        raise ValueError("coordinator proof mismatch")
    data = json.loads((directory / "index.json").read_bytes())
    verdict = data["verdict"]
    for field in ("created", "expires", "started"):
        if type(verdict[field]) is not int:
            raise ValueError("invalid proof timestamp")
    if not verdict["started"] <= verdict["created"] < verdict["expires"] == verdict["started"] + TTL:
        raise ValueError("invalid proof retention interval")
    if now < verdict["expires"]:
        raise ValueError("proof is fresh")
    for field in (
        "task",
        "attempt",
        "run",
        "stage",
        "candidate",
        "created",
        "expires",
        "verifier",
        "visibility",
        "redaction",
        "decision",
    ):
        if verdict[field] != row[field]:
            raise ValueError("coordinator metadata mismatch")
    # Expiry prevents future acceptance. Recheck at creation authenticates the
    # historical bundle and all of its artifact contents before removal.
    recheck(root, row["digest"], candidate=row["candidate"], attempt=attempt, now=verdict["created"])
    expected = {"index.json"}
    for observation in data["observations"]:
        expected.update(observation["files"])
    if set(inventory) != expected:
        raise ValueError("unexpected or missing attempt files")
    return {
        "attempt": attempt,
        "proof": row["digest"],
        "candidate": row["candidate"],
        "expires": row["expires"],
        "files": inventory,
    }


def plan(database, stage_root, stage, *, now=None):
    """Plan only. Unknown or invalid entries are retained for operator review."""
    if stage not in STAGES:
        raise ValueError("unknown stage")
    now = int(time.time()) if now is None else now
    if type(now) is not int:
        raise ValueError("invalid clock")
    root = _directory(stage_root)
    with closing(_database(database)) as connection:
        connection.execute("BEGIN")
        tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        unresolved = set()
        if "cleanup_obligations" in tables:
            unresolved.update(
                row[0]
                for row in connection.execute("SELECT task FROM cleanup_obligations WHERE resolved IS NULL")
            )
        if {"outbox", "events"} <= tables:
            unresolved.update(
                row[0]
                for row in connection.execute(
                    """SELECT e.task FROM events e JOIN outbox o USING(op)
                WHERE o.status!='done'"""
                )
            )
        rows = [dict(row) for row in connection.execute("SELECT * FROM evidence WHERE stage=?", (stage,))]
        tasks = [dict(row) for row in connection.execute("SELECT id,state,created,updated FROM tasks")]
    eligible, retained = [], []
    for entry in sorted(root.iterdir()):
        matching = [row for row in rows if row["attempt"] == entry.name]
        try:
            if len(matching) != 1:
                raise ValueError("unknown or ambiguous coordinator evidence")
            if matching[0]["task"] in unresolved:
                raise ValueError("unresolved cleanup or publication")
            eligible.append(_eligible(matching[0], root, stage, now))
        except (ValueError, KeyError, TypeError, OSError, AttributeError) as error:
            retained.append({"attempt": entry.name, "reason": str(error)})
    due = []
    for task in tasks:
        if type(task["updated"]) is int and task["updated"] <= now - METADATA_DAYS * 86400:
            due.append(
                {
                    "task": task["id"],
                    "state": task["state"],
                    "updated": task["updated"],
                    "signal": "archive-due" if task["state"] in TERMINAL else "review-active",
                    "automatic_deletion": False,
                }
            )
    return {
        "schema": "eden.retention-plan/v1",
        "stage": stage,
        "at": now,
        "mode": "dry-run",
        "eligible": eligible,
        "retained": retained,
        "metadata_review": due,
    }


def _remove(root, candidate):
    """Use directory descriptors so a replaced pathname cannot redirect unlink."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root_fd = os.open(root, flags)
    try:
        attempt_fd = os.open(candidate["attempt"], flags, dir_fd=root_fd)
        try:
            if set(os.listdir(attempt_fd)) != set(candidate["files"]):
                raise ValueError("attempt changed before removal")
            for name, expected in candidate["files"].items():
                value = os.stat(name, dir_fd=attempt_fd, follow_symlinks=False)
                if (value.st_dev, value.st_ino) != (expected["device"], expected["inode"]):
                    raise ValueError("attempt file changed before removal")
            # Keep index until all artifacts are removed, aiding recovery after a
            # filesystem error. Every unlink is confined to this opened directory.
            ordered = sorted(candidate["files"], key=lambda name: name == "index.json")
            for name in ordered:
                expected = candidate["files"][name]
                file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=attempt_fd)
                try:
                    value = os.fstat(file_fd)
                    content = os.read(file_fd, (8 << 20) + 1)
                    if (
                        not stat.S_ISREG(value.st_mode)
                        or value.st_nlink != 1
                        or value.st_uid != os.getuid()
                        or value.st_mode & 0o077
                        or digest(content) != expected["sha256"]
                        or (value.st_dev, value.st_ino) != (expected["device"], expected["inode"])
                    ):
                        raise ValueError("attempt file changed before removal")
                finally:
                    os.close(file_fd)
                os.unlink(name, dir_fd=attempt_fd)
            os.fsync(attempt_fd)
            os.rmdir(candidate["attempt"], dir_fd=root_fd)
            os.fsync(root_fd)
        finally:
            os.close(attempt_fd)
    finally:
        os.close(root_fd)


def retain(database, stage_root, stage, *, apply=False, actor=None, audit_root=None, now=None):
    """Physical removal needs an operator actor and a separate private audit root."""
    result = plan(database, stage_root, stage, now=now)
    if not apply:
        return result
    require(actor)
    if audit_root is None:
        raise ValueError("a separate private audit directory is required")
    root = _directory(stage_root)
    audit = _directory(audit_root)
    if audit == root or root in audit.parents or audit in root.parents:
        raise ValueError("audit directory must be independent of evidence root")
    result.update(mode="apply", outcomes=[])
    for candidate in result["eligible"]:
        operation = uuid4().hex
        intent = {
            "schema": "eden.retention-audit/v1",
            "operation": operation,
            "event": "removal-intent",
            "actor": actor,
            "at": result["at"],
            "stage": stage,
            **candidate,
        }
        private_write(audit / f"{operation}.intent.json", encoded(intent))
        audit_fd = os.open(audit, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(audit_fd)
        finally:
            os.close(audit_fd)
        try:
            # Re-read trusted metadata and every file after the durable intent.
            fresh = plan(database, root, stage, now=result["at"])
            if candidate not in fresh["eligible"]:
                raise ValueError("retention eligibility changed")
            _remove(root, candidate)
            outcome = "removed"
        except (ValueError, OSError) as error:
            outcome = "blocked-or-partial"
            detail = str(error)
        record = {
            "schema": "eden.retention-audit/v1",
            "operation": operation,
            "event": "removal-outcome",
            "actor": actor,
            "at": result["at"],
            "stage": stage,
            "attempt": candidate["attempt"],
            "proof": candidate["proof"],
            "outcome": outcome,
        }
        if outcome != "removed":
            record["reason"] = detail
        private_write(audit / f"{operation}.outcome.json", encoded(record))
        audit_fd = os.open(audit, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(audit_fd)
        finally:
            os.close(audit_fd)
        result["outcomes"].append(record)
        if outcome != "removed":
            break
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--stage-root", type=Path, required=True)
    parser.add_argument("--stage", choices=STAGES, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--actor")
    parser.add_argument("--audit-root", type=Path)
    args = parser.parse_args()
    try:
        result = retain(
            args.db,
            args.stage_root,
            args.stage,
            apply=args.apply,
            actor=args.actor,
            audit_root=args.audit_root,
        )
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.exit(2, f"Retention blocked. {error}\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
