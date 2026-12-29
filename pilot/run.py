"""Generate two local receipts for the fixed text example. Requires Git and Python only."""

import json
import os
from pathlib import Path
import secrets
import tempfile
from uuid import uuid4

from adapters.github import scope_digest, validate_snapshot
from coordinator.runtime import Coordinator, DEFAULT_POLICY, check
from pilot.fixture import BASE, HEAD, PATCH
from verifier.evidence import Bundle, encoded, receipt, private_write

HERE = Path(__file__).resolve().parent
ACTOR = "fixture-controller"
RUNNER = "fixture-runner"


def trial(c, root, message, negative):
    policy = c.policy
    snapshot = {
        "repository": {"id": policy["repository_id"], "full_name": policy["repository"]},
        "base_sha": BASE,
        "issue": {
            "number": 2 if negative else 1,
            "state": "open",
            "title": "Check the sample greeting",
            "body": "Deliberate mismatch" if negative else "Check the updated message",
        },
    }
    admitted = validate_snapshot(
        snapshot, policy, approved_scope_digest=scope_digest(snapshot, policy), actor=ACTOR
    )
    row = c.admit(admitted, ACTOR)
    task = row["id"]
    row = c.authorize(task, row["version"], ACTOR, row["scope"])
    row, token = c.claim(task, row["version"], RUNNER)
    row = c.worker(task, row["version"], token, "begin")
    row = c.worker(task, row["version"], token, "submit", HEAD)
    bundle = Bundle(root, c.binding(row, "offline"), policy)
    expected = b"Draft\n" if negative else b"Welcome to Eden\n"
    bundle.observe(
        "greeting",
        runner=RUNNER,
        exit_code=0,
        assertions={"message-matches": message == expected},
        log=encoded({"expected": expected.decode(), "observed": message.decode()}),
    )
    verdict, proof = bundle.seal("confirmed")
    packet = receipt(root, proof, c.key, candidate=HEAD, attempt=row["attempt"])
    row = c.record(task, row["version"], packet)
    check(row["state"] == ("rejected" if negative else "candidate-ready"), "unexpected trial result")
    return dict(
        task=task,
        attempt=row["attempt"],
        proof=proof,
        decision=verdict["decision"],
        state=row["state"],
        expiry=verdict["expires"],
        cleanup="confirmed",
        checks=verdict["checks"],
    )


def main():
    from orchestration.rehearsal import _git, _implementer, _private_directory
    from pilot.review import packet, review

    os.umask(0o077)
    policy = json.loads(DEFAULT_POLICY.read_bytes())
    policy.update(
        issues=[1, 2], authorized_actors=[ACTOR], reviewers=[], runners=[RUNNER], mode="rehearsal"
    )
    root = _private_directory(HERE.parent / ".local/trials" / uuid4().hex)
    with tempfile.TemporaryDirectory() as work:
        scratch = Path(work)
        result, _ = _implementer({}, scratch, [], None)
        message = _git(["--git-dir=candidate.git", "show", HEAD + ":message.txt"], scratch, [])
    check(result["patch"]["digest"] == PATCH and not scratch.exists(), "example verification failed")
    c = Coordinator(root / "state/eden.sqlite3", policy=policy, key=secrets.token_bytes(32))
    try:
        positive = trial(c, root, message, False)
        negative = trial(c, root, message, True)
        c.switch(ACTOR, admission=False, publication=False)
    finally:
        c.close()
    summary = dict(
        schema="eden.pilot-summary/v1",
        mode="fixture-only",
        candidate=HEAD,
        base=BASE,
        patch=result["patch"],
        supervised_promotion_credit=False,
        positive=positive,
        negative=negative,
        workspace_removed=True,
        publications=0,
        deployments=0,
        hosted_minutes=0,
        paid_calls=0,
    )
    private_write(root / "summary.json", encoded(summary))
    reviewed, row = review(root)
    private_write(root / "review.md", packet(reviewed, row).encode())
    print(root)


if __name__ == "__main__":
    main()
