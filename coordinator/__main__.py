"""Private operator CLI. Never expose this interface to candidate scripts."""

import argparse
import json
import os
from pathlib import Path
import pwd
import signal
import sqlite3
import sys
import threading
import time

from .runtime import Coordinator, DEFAULT_POLICY, REASONS, check


def load(path):
    if path == "-":
        value = sys.stdin.buffer.read(131073)
    else:
        with open(path, "rb") as f:
            value = f.read(131073)
    check(len(value) <= 131072, "oversized record")
    return json.loads(value)


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", default=os.environ.get("EDEN_DB", ".local/state/eden.sqlite3"))
    cli.add_argument("--policy", default=DEFAULT_POLICY)
    commands = cli.add_subparsers(dest="action", required=True)
    for name in ("serve", "status", "tick", "outbox", "obligations"):
        commands.add_parser(name)
    for name in ("pause", "resume"):
        sub = commands.add_parser(name)
        flag = sub.add_mutually_exclusive_group(required=True)
        for option in ("admission", "publication", "all"):
            flag.add_argument("--" + option, action="store_true")
    commands.add_parser("admit").add_argument("metadata")
    resolve = commands.add_parser("reconcile")
    resolve.add_argument("op")
    resolve.add_argument("disposition", choices=("observed", "abandoned", "absent", "withdrawn"))
    resolve.add_argument("ref")
    delivery = commands.add_parser("delivery")
    delivery.add_argument("op")
    delivery.add_argument("outcome", choices=["delivered", "uncertain", "failure"])
    delivery.add_argument("--ref")
    for action in (
        "show",
        "events",
        "binding",
        "release-history",
        "authorize",
        "claim",
        "heartbeat",
        "begin",
        "submit",
        "record",
        "draft",
        "reject",
        "approve",
        "merged",
        "observe",
        "reobserve",
        "stop",
        "cleanup",
    ):
        sub = commands.add_parser(action)
        sub.add_argument("task")
        if action in ("show", "events", "binding", "release-history"):
            continue
        sub.add_argument("version", type=int)
        if action == "authorize":
            sub.add_argument("scope")
        if action == "claim":
            sub.add_argument("runner")
            sub.add_argument("lease_file")
        if action in ("begin", "heartbeat", "submit"):
            sub.add_argument("lease_file")
        if action in ("submit", "approve", "reject", "merged"):
            sub.add_argument("head")
        if action in ("record", "draft", "approve", "merged"):
            sub.add_argument("packet")
        if action == "draft":
            sub.add_argument("reconciliation")
        if action == "merged":
            sub.add_argument("merge_sha")
        if action == "observe":
            sub.add_argument("observation")
        if action == "stop":
            sub.add_argument("reason", choices=sorted(REASONS))
        if action == "cleanup":
            sub.add_argument("--op")
        if action in ("reobserve", "cleanup"):
            sub.add_argument("digest")
    return cli


def private_key(path):
    path = Path(path)
    check(
        path.is_file() and not path.is_symlink() and path.stat().st_mode & 0o077 == 0,
        "verifier key must be private",
    )
    return path.read_bytes()


def confirm(action, value):
    with open("/dev/tty", "w") as screen, open("/dev/tty", "r") as tty:
        phrase = action + " " + value
        screen.write("To record your personal decision type " + phrase + "\n")
        screen.flush()
        check(tty.readline().rstrip("\n") == phrase, "decision not confirmed")


def dispatch(c, args):
    try:
        actor = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        actor = "uid-" + str(os.getuid())
    a = args.action
    if a == "serve":
        stop = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
        while not stop.is_set():
            c.tick()
            stop.wait(10)
        return {"stopped": True}
    if a == "status":
        report = c.status()
        if os.environ.get("EDEN_DB") == "/state/eden.sqlite3":
            check(0 <= time.time() - report["heartbeat_at"] < 120, "heartbeat missing or stale")
        return report
    if a == "outbox":
        return c.outbox()
    if a == "tick":
        return c.tick()
    if a == "obligations":
        return c.obligations()
    if a == "reconcile":
        return c.reconcile(args.op, actor, args.disposition, args.ref)
    if a == "delivery":
        return c.delivery(args.op, actor, args.outcome, args.ref)
    if a in ("pause", "resume"):
        enable = a == "resume"
        return c.switch(
            actor,
            admission=enable if args.admission or args.all else None,
            publication=enable if args.publication or args.all else None,
            cancel=args.all and not enable,
        )
    if a == "admit":
        return c.admit(load(args.metadata), actor)
    task = args.task
    if a == "show":
        return c.task(task)
    if a == "events":
        return [
            dict(row) for row in c.db.execute("SELECT * FROM events WHERE task=? ORDER BY seq", (task,))
        ]
    if a == "release-history":
        return c.release_history(task)
    if a == "binding":
        row = c.task(task)
        if row["state"] == "observing":
            return c.binding(row, "merge-result")
        check(row["state"] in ("verifying", "draft-pr"), "not ready for verification")
        return c.binding(row, "offline" if row["state"] == "verifying" else "pr-head")
    version = args.version
    if a == "authorize":
        confirm(a, args.scope)
        return c.authorize(task, version, actor, args.scope)
    if a == "claim":
        with os.fdopen(os.open(args.lease_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            row, token = c.claim(task, version, args.runner)
            f.write(token)
            return row
    if a in ("begin", "heartbeat", "submit"):
        return c.worker(
            task, version, private_key(args.lease_file).decode(), a, getattr(args, "head", None)
        )
    if a == "record":
        return c.record(task, version, load(args.packet))
    if a == "draft":
        record = load(args.reconciliation)
        check(record["status"] == "observed", "draft reconciliation required")
        return c.draft(
            task,
            version,
            actor,
            load(args.packet),
            head=record["head_sha"],
            pr=record["pr"],
            op=record["operation_key"],
        )
    if a in ("approve", "reject"):
        confirm(a, args.head)
        return c.review(
            task,
            version,
            actor,
            args.head,
            approve=a == "approve",
            packet=load(args.packet) if a == "approve" else None,
        )
    if a == "merged":
        return c.merged(task, version, actor, load(args.packet), head=args.head, merge_sha=args.merge_sha)
    if a == "observe":
        return c.observe(task, version, actor, **load(args.observation))
    if a == "stop":
        return c.stop(task, version, actor, args.reason)
    if a == "reobserve":
        return c.reobserve(task, version, actor, args.digest)
    if a == "cleanup":
        return c.cleanup(task, version, actor, args.digest, op=args.op)
    raise ValueError("unrecognized action")


def main():
    os.umask(0o077)
    args = parser().parse_args()
    try:
        key_path = os.environ.get("EDEN_VERIFIER_KEY_FILE")
        key = private_key(key_path) if key_path else None
        c = Coordinator(
            args.db,
            policy=load(args.policy),
            read_only=os.environ.get("EDEN_READ_ONLY", "1") != "0",
            key=key,
            floor=int(os.environ.get("EDEN_DISK_FLOOR_BYTES", "0")),
        )
        try:
            print(json.dumps(dispatch(c, args), sort_keys=True, indent=2))
        finally:
            c.close()
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        print("Eden-Control refused operation. " + str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
