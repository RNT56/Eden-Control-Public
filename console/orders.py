"""Private, local record of provider dispatches. No credentials or replayable plans."""

from contextlib import contextmanager
import hashlib
import re
import secrets
import time

from console import cloud
from console.hostinger import SetupError
from deploy import servers

VENDORS = frozenset({"hostinger", *cloud.PROVIDERS})
SCHEMA = "eden.provider-operations/v1"
LIMIT = 64


def _load(path):
    try:
        record = servers.read_record(path, 128 * 1024)
    except FileNotFoundError:
        return []
    if not isinstance(record, dict) or record.get("schema") != SCHEMA:
        raise SetupError("Check the private provider operation history.")
    rows = record.get("operations")
    if not isinstance(rows, list) or len(rows) > LIMIT:
        raise SetupError("Provider operation history unavailable.")
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row)
            != {"operation", "vendor", "label", "plan_digest", "started", "updated", "outcome", "reference"}
            or row["vendor"] not in VENDORS
            or not re.fullmatch("[a-f0-9]{32}", row["operation"])
            or not re.fullmatch("[a-f0-9]{64}", row["plan_digest"])
            or row["outcome"] not in {"unconfirmed", "confirmed", "found", "absent"}
            or type(row["started"]) is not int
            or type(row["updated"]) is not int
            or not isinstance(row["label"], str)
            or (row["reference"] is not None and cloud._id(row["reference"]) != row["reference"])
        ):
            raise SetupError("Provider operation history unavailable.")
    return rows


def _save(path, rows):
    # Never prune a possible outstanding charge.
    pending = [row for row in rows if row["outcome"] == "unconfirmed"]
    finished = [row for row in rows if row["outcome"] != "unconfirmed"]
    servers.write_record(
        path,
        {"schema": SCHEMA, "operations": pending + finished[: LIMIT - len(pending)]},
        durable=True,
        maximum=128 * 1024,
    )


def history(project):
    rows = _load(servers._root(project) / "operations.json")
    return [{k: v for k, v in row.items() if k != "plan_digest"} for row in rows]


def check(rows, vendor):
    if any(row["vendor"] == vendor and row["outcome"] == "unconfirmed" for row in rows):
        raise SetupError("Check the previous request in the provider console and record its outcome first.")


@contextmanager
def dispatch(project, plan):
    """Hold the cross-process lock through the response, including the final commit."""
    root = servers._root(project, create=True)
    path = root / "operations.json"
    with servers.record_lock(root / ".operations.lock"):
        rows = _load(path)
        check(rows, plan["kind"])
        now = int(time.time())
        row = dict(
            operation=secrets.token_hex(16),
            vendor=plan["kind"],
            label=plan["label"],
            plan_digest=hashlib.sha256(servers._encoded(plan)).hexdigest(),
            started=now,
            updated=now,
            outcome="unconfirmed",
            reference=None,
        )
        if plan["kind"] == "hostinger":
            row["reference"] = cloud._id(plan["selection"]["plans"]["id"])
        rows.insert(0, row)

        def before_send():
            _save(path, rows)

        yield before_send, row
        if row["outcome"] == "confirmed":
            row["updated"] = int(time.time())
            _save(path, rows)


def reconcile(project, payload):
    if set(payload) != {"action", "operation", "outcome", "reference", "label"}:
        raise SetupError("Review the exact request and its provider outcome.")
    root = servers._root(project)
    path = root / "operations.json"
    with servers.record_lock(root / ".operations.lock"):
        rows = _load(path)
        for row in rows:
            if row["operation"] != payload["operation"] or row["outcome"] != "unconfirmed":
                continue
            if payload["label"] != row["label"]:
                raise SetupError("Enter the reviewed server name.")
            if payload["outcome"] == "found":
                reference = cloud._id(payload["reference"])
                if row["reference"] and row["reference"] != reference:
                    raise SetupError("Check the purchased VPS reference.")
                row["reference"] = reference
            elif payload["outcome"] != "absent" or payload["reference"] != "":
                raise SetupError("Confirm the outcome in your provider console.")
            row.update(outcome=payload["outcome"], updated=int(time.time()))
            _save(path, rows)
            return {"state": "recorded"}
    raise SetupError("The operation changed. Check setup again.")
