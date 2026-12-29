"""Rehash the local rehearsal and check coordinator records without granting authority."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import sqlite3

from coordinator.__main__ import confirm
from coordinator.runtime import check, Coordinator
from verifier.evidence import digest, private_write, read_file, recheck, require, HEX
from .run import HEAD, PATCH, HERE


def review(directory, *, reject=False):
    root = Path(directory).resolve(strict=True)
    data = json.loads(read_file(root, "summary.json"))
    check(
        data["schema"] == "eden.pilot-summary/v1"
        and data["mode"] == "fixture-only"
        and data["candidate"] == HEAD
        and not data["supervised_promotion_credit"],
        "unexpected rehearsal",
    )
    check(
        data["patch"]["digest"] == PATCH == digest((HERE / "example.patch").read_bytes()),
        "reviewed patch changed",
    )
    db = root / "state/eden.sqlite3"
    audit = sqlite3.connect(db.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    try:
        audit.row_factory = sqlite3.Row
        check(audit.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "invalid database")
        policy = json.loads(audit.execute("SELECT policy FROM projects").fetchone()[0])
        check(policy["mode"] == "rehearsal" and policy["base_sha"] == data["base"], "wrong policy")
        check(
            audit.execute("SELECT count(*) FROM deployments").fetchone()[0] == 0
            and audit.execute(
                "SELECT count(*) FROM tasks WHERE pr IS NOT NULL OR merge_sha IS NOT NULL"
            ).fetchone()[0]
            == 0
            and audit.execute("SELECT count(*) FROM decisions WHERE decision='approve'").fetchone()[0] == 0
            and audit.execute("SELECT publication FROM controls").fetchone()[0] == 0,
            "unexpected release action",
        )
        for label, expected in [("positive", "accept"), ("negative", "reject")]:
            item = data[label]
            attempt = require(item["attempt"], HEX + "{32}")
            row = audit.execute(
                """SELECT t.*,e.decision,e.expires FROM tasks t JOIN evidence e
                          ON e.task=t.id AND e.digest=t.proof WHERE t.id=? AND t.attempt=?""",
                (item["task"], attempt),
            ).fetchone()
            check(
                row is not None
                and row["candidate"] == HEAD
                and row["proof"] == item["proof"]
                and row["project"] == digest(policy),
                "trial differs from coordinator ledger",
            )
            v = recheck(root, row["proof"], candidate=HEAD, attempt=attempt)
            check(
                v["task"] == item["task"]
                and v["decision"] == row["decision"] == expected == item["decision"]
                and v["cleanup"] == "confirmed"
                and v["checks"] == item["checks"]
                and v["expires"] == item["expiry"]
                and v["scope"] == row["scope"]
                and v["policy_digest"] == digest(policy),
                "proof binding failed",
            )
            if label == "positive":
                candidate = dict(row)
        check(data["positive"]["attempt"] != data["negative"]["attempt"], "attempt collision")
    finally:
        audit.close()
    if reject:
        actor = pwd.getpwuid(os.getuid()).pw_name
        confirm("reject", HEAD)
        c = Coordinator(db, policy=policy)
        try:
            candidate = c.review(candidate["id"], candidate["version"], actor, HEAD, approve=False)
        finally:
            c.close()
    return data, candidate


def packet(data, row):
    good, bad = data["positive"], data["negative"]
    expires = datetime.fromtimestamp(good["expiry"], timezone.utc).isoformat()
    return f"""# Local fixture review

The candidate `{HEAD}` changes one text file. Its positive check returned
{good["decision"]} and its deliberate mismatch returned {bad["decision"]}.
The candidate state is {row["state"]}. Evidence expires at {expires}.

This exercise grants no release or deployment authority.
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--reject", action="store_true", help="Record a human refusal after interactive confirmation"
    )
    parser.add_argument(
        "--packet", action="store_true", help="Write the private Markdown review packet once"
    )
    args = parser.parse_args()
    data, row = review(args.directory, reject=args.reject)
    if args.packet:
        private_write(args.directory / "review.md", packet(data, row).encode())
    print(
        json.dumps(
            {
                "candidate": HEAD,
                "state": row["state"],
                "accepted_proof": data["positive"]["proof"],
                "negative": "rejected",
                "deployed_by_eden": False,
                "publication_enabled": False,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
