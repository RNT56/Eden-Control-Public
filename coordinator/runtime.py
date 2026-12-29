"""One private operator, one SQLite writer, no execution or repository credentials."""

from __future__ import annotations

from contextlib import contextmanager
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
from uuid import uuid4

from deploy.ops import inventory, STATE_BUDGET, GIB
from verifier.evidence import context, digest, require, HEX, validate_receipt, validate_merge_receipt

DEFAULT_POLICY = Path(__file__).resolve().parents[1] / "policies/example.json"
ACTIVE = ("leased", "building", "verifying")
TERMINAL = ("closed", "cancelled", "rejected")
REASONS = {
    "missing-proof",
    "no-runner",
    "source-blocked",
    "operator-fact",
    "scope-change",
    "candidate-change",
    "base-change",
    "comment",
    "policy-change",
    "declined",
    "timeout",
    "budget",
    "worker-lost",
    "cancelled",
    "cleanup-failed",
    "review-expired",
    "delivery-failure",
    "technical-rejection",
    "observation-failed",
}
OBSERVATIONS = {"health", "content", "functional", "privacy"}


def uid():
    return uuid4().hex


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


class Coordinator:
    def __init__(
        self, path, *, policy=None, read_only=False, clock=time.time, key=None, floor=0, capacity=None
    ):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.policy = (
            json.loads(json.dumps(policy)) if policy is not None else json.loads(DEFAULT_POLICY.read_text())
        )
        self.project = digest(self.policy)
        self.clock, self.key, self.floor = clock, key, floor
        self.capacity = inventory if capacity is None else capacity
        self.recovery = any(
            (self.path.parent / marker).exists()
            for marker in [".reconciliation-required", ".restore-failed"]
        )
        self.read_only = self.recovery or read_only
        if self.recovery:
            check(self.path.exists(), "restore is quarantined")
            self.db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
        else:
            self.db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
            os.chmod(self.path, 0o600)
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            check(version in (0, 1, 2, 3), "incompatible schema")
            if version == 0 or (version < 3 and not self.read_only):
                schema = Path(__file__).with_name("schema.sql").read_text()
                try:
                    self.db.executescript(
                        "PRAGMA foreign_keys=ON; BEGIN IMMEDIATE;\n" + schema + "\nCOMMIT;"
                    )
                except BaseException:
                    self.db.rollback()
                    self.db.close()
                    raise
        self.schema_version = self.db.execute("PRAGMA user_version").fetchone()[0]
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")

    def now(self):
        return int(self.clock())

    def close(self):
        self.db.close()

    def one(self, sql, *args):
        row = self.db.execute(sql, args).fetchone()
        check(row is not None, "record not found")
        return dict(row)

    @contextmanager
    def write(self):
        check(not self.read_only, "read-only or recovery mode")
        check(self.project == digest(self.policy), "policy mutated")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.rollback()
            raise
        self.db.commit()

    def task(self, task):
        return self.one("SELECT * FROM tasks WHERE id=?", task)

    def controls(self):
        return self.one("SELECT * FROM controls WHERE id=1")

    def room(self):
        sample = self.capacity(self.path.parent)
        check(sample["state_bytes"] < STATE_BUDGET - (4 << 20), "state budget exhausted")
        check(
            sample["disk_available"]
            >= max(
                self.floor,
                0.2 * sample["disk_total"] + STATE_BUDGET if sample["system"] == "Linux" else 0,
                12 * GIB,
            ),
            "disk floor breached",
        )

    def event(self, row, action, actor, state, *, effect="audit", ref=None, op=None, **changes):
        now = self.now()
        op = op or digest([row["id"], row["version"], action])
        changes.update(state=state, updated=now)
        # Column names only come from the internal callers below.
        result = self.db.execute(
            "UPDATE tasks SET version=version+1,"
            + ",".join(k + "=?" for k in changes)
            + " WHERE id=? AND version=?",
            (*changes.values(), row["id"], row["version"]),
        )
        check(result.rowcount == 1, "concurrent transition")
        self.db.execute(
            "INSERT INTO events(task,op,action,actor,expected,state,ref,at) VALUES (?,?,?,?,?,?,?,?)",
            (row["id"], op, action, actor, row["version"], state, ref, now),
        )
        self.db.execute(
            "INSERT INTO outbox(op,effect,status,at) VALUES(?,?,?,?)",
            (op, effect, "done" if effect == "audit" else "pending", now),
        )
        if effect == "cancel-cleanup":
            self.db.execute(
                """INSERT INTO cleanup_obligations(op,task,attempt,run,stage,pool,opened)
                SELECT ?,task,id,run,?,'shared',? FROM attempts WHERE id=?""",
                (op, "pr-head" if row["state"] == "draft-pr" else "offline", now, row["attempt"]),
            )
        return self.task(row["id"])

    def current(self, task, version, *states):
        row = self.task(task)
        check(row["version"] == version, "stale state version")
        check(not states or row["state"] in states, "illegal state transition")
        return row

    def admit(self, metadata, actor):
        """Accept only the protected operator's metadata export, never a raw issue."""
        p = self.policy
        check(actor in p["authorized_actors"] and actor == metadata["approved_actor"], "unauthorized actor")
        check(type(metadata["issue"]) is int and metadata["issue"] in p["issues"], "unselected issue")
        check(
            all(p[k] == metadata[k] for k in ("repository_id", "repository", "base_sha"))
            and metadata["policy_digest"] == self.project
            and p["version"] == metadata["policy"],
            "project mismatch",
        )
        scope = require(metadata["scope_digest"], HEX + "{64}")
        op = digest({"repository": p["repository_id"], "issue": metadata["issue"], "scope": scope})
        check(metadata["operation_key"] == op, "bad operation key")
        with self.write():
            seen = self.db.execute("SELECT task FROM events WHERE op=?", (op,)).fetchone()
            if seen:
                return self.task(seen[0])
            self.room()
            check(self.controls()["admission"], "intake paused")
            count = self.one(
                "SELECT count(*) n FROM tasks WHERE state NOT IN ('closed','rejected','cancelled')"
            )["n"]
            existing = self.db.execute(
                """SELECT t.* FROM tasks t JOIN projects p ON t.project=p.digest
                WHERE p.repository_id=? AND t.issue=? AND t.state NOT IN ('closed','rejected','cancelled')
                ORDER BY t.created DESC LIMIT 1""",
                (p["repository_id"], metadata["issue"]),
            ).fetchone()
            check(count < 5 or existing is not None, "queue full")
            generation = 1
            if existing:
                check(
                    existing["state"] == "blocked" and existing["resume"] == "rescope",
                    "invalidate old scope first",
                )
                generation = existing["scope_version"] + 1
                self.event(dict(existing), "superseded", actor, "cancelled")
            self.db.execute(
                "INSERT OR IGNORE INTO projects VALUES(?,?,?,?,?,?)",
                (
                    self.project,
                    p["repository_id"],
                    p["repository"],
                    p["base_sha"],
                    p["version"],
                    json.dumps(p),
                ),
            )
            task = uid()
            self.db.execute(
                """INSERT INTO tasks(id,project,issue,base,scope,scope_version,actor,state,version,created,updated)
                VALUES(?,?,?,?,?,?,?,'new',0,?,?)""",
                (
                    task,
                    self.project,
                    metadata["issue"],
                    p["base_sha"],
                    scope,
                    generation,
                    actor,
                    self.now(),
                    self.now(),
                ),
            )
            row = self.event(self.task(task), "receive", actor, "received", op=op)
            row = self.event(row, "freeze", actor, "scoped", ref=scope)
            return row

    def operator(self, actor):
        check(actor in self.policy["authorized_actors"], "not an authorized operator")

    def decision(self, row, actor, action, decision, reason=None):
        self.db.execute(
            "INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,NULL,?)",
            (
                row["id"],
                actor,
                action,
                decision,
                row["candidate"],
                row["scope"],
                row["project"],
                row["proof"],
                self.now(),
                reason,
            ),
        )

    def authorize(self, task, version, actor, scope):
        self.operator(actor)
        with self.write():
            row = self.current(task, version, "scoped")
            check(row["scope"] == scope and row["project"] == self.project, "scope changed")
            check(self.controls()["admission"], "admission paused")
            self.decision(row, actor, "work", "authorized")
            row = self.event(row, "authorize", actor, "authorized")
            return self.event(row, "enqueue", actor, "queued")

    def claim(self, task, version, runner):
        require(runner)
        with self.write():
            row = self.current(task, version, "queued")
            check(self.controls()["admission"] and row["project"] == self.project, "paused or stale policy")
            check(
                not self.db.execute(
                    "SELECT 1 FROM cleanup_obligations WHERE pool='shared' AND resolved IS NULL"
                ).fetchone(),
                "worker active or prior cleanup pending",
            )
            check(runner in self.policy.get("runners", []), "runner is not allowed")
            check(
                not self.db.execute(
                    "SELECT 1 FROM attempts WHERE status IN ('leased','building','verifying','quarantine')"
                ).fetchone(),
                "worker active or prior cleanup pending",
            )
            self.room()
            generation = self.one("SELECT count(*) n FROM attempts WHERE task=?", task)["n"] + 1
            check(generation <= 2, "attempt limit reached")
            attempt, token, now = uid(), secrets.token_hex(32), self.now()
            self.db.execute(
                "INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    attempt,
                    uid(),
                    task,
                    row["base"],
                    None,
                    runner,
                    self.policy["flow_pin"],
                    json.dumps(self.policy["test_profiles"]),
                    generation,
                    digest(token.encode()),
                    now,
                    now + 90,
                    now,
                    now + 2700,
                    None,
                    "leased",
                    "pending",
                    0,
                ),
            )
            return self.event(row, "claim", runner, "leased", ref=attempt, attempt=attempt), token

    def lease(self, row, token):
        a = self.one("SELECT * FROM attempts WHERE id=?", row["attempt"])
        check(
            a["status"] in ACTIVE
            and a["expires"] > self.now()
            and a["deadline"] > self.now()
            and hmac.compare_digest(a["token_hash"], digest(token.encode())),
            "expired or invalid lease",
        )
        check(row["project"] == self.project, "policy changed")
        return a

    def worker(self, task, version, token, action, head=None):
        with self.write():
            row = self.current(task, version, *ACTIVE)
            a = self.lease(row, token)
            state = row["state"]
            if action == "begin":
                check(state == "leased", "expected lease")
                state = "building"
            elif action == "submit":
                check(state == "building", "expected build")
                require(head, HEX + "{40}")
                check(head != row["base"], "no change")
                state = "verifying"
            else:
                check(action == "heartbeat", "unknown worker action")
            self.db.execute(
                "UPDATE attempts SET heartbeat=?,expires=?,status=?,head=? WHERE id=?",
                (
                    self.now(),
                    min(a["deadline"], self.now() + 90),
                    state,
                    head if action == "submit" else a["head"],
                    a["id"],
                ),
            )
            return self.event(
                row, action, a["runner"], state, candidate=head if action == "submit" else row["candidate"]
            )

    def binding(self, row, stage):
        attempt = self.one("SELECT * FROM attempts WHERE id=?", row["attempt"])
        check(row["project"] == self.project, "stale policy")
        return context(
            self.policy,
            row["id"],
            row["merge_sha"] if stage == "merge-result" else row["candidate"],
            row["scope"],
            stage=stage,
            attempt=attempt["id"],
            run=attempt["run"],
            started=attempt["started"],
        )

    def revoke(self, row):
        self.db.execute(
            "UPDATE decisions SET revoked=? WHERE task=? AND revoked IS NULL AND action!='work'",
            (self.now(), row["id"]),
        )
        self.db.execute(
            """UPDATE outbox SET status='reconcile' WHERE status='pending'
            AND op IN (SELECT op FROM events WHERE task=?) AND effect='manual-draft'""",
            (row["id"],),
        )

    def halt(self, row, actor, reason, *, target="blocked", resume="rescope"):
        check(reason in REASONS, "invalid reason")
        check(
            row["state"] not in TERMINAL and row["state"] not in ("merged", "observing"), "already decided"
        )
        self.revoke(row)
        effect = "notify"
        if self.db.execute(
            "SELECT 1 FROM cleanup_obligations WHERE task=? AND resolved IS NULL", (row["id"],)
        ).fetchone():
            resume = "confirm-cleanup"
        if row["state"] in ACTIVE:
            self.db.execute(
                "UPDATE attempts SET status='quarantine',token_hash=NULL,ended=? WHERE id=?",
                (self.now(), row["attempt"]),
            )
            effect, resume = "cancel-cleanup", "confirm-cleanup"
        return self.event(
            row,
            "halt",
            actor,
            target,
            reason=reason,
            owner=self.policy["release_owner"],
            resume=resume,
            effect=effect,
        )

    def stop(self, task, version, actor, reason):
        self.operator(actor)
        with self.write():
            row = self.current(task, version)
            check(reason not in ("worker-lost", "technical-rejection"), "reserved fault")
            target = "cancelled" if reason in ("cancelled", "budget", "timeout") else "blocked"
            return self.halt(row, actor, reason, target=target)

    def cleanup(self, task, version, actor, cleanup_digest, *, op=None):
        self.operator(actor)
        require(cleanup_digest, HEX + "{64}")
        with self.write():
            row = self.current(task, version, "blocked", "cancelled", "rejected")
            obligation = self.one(
                """SELECT * FROM cleanup_obligations WHERE task=? AND attempt=? AND resolved IS NULL""",
                task,
                row["attempt"],
            )
            check(
                op == obligation["op"] or (op is None and obligation["stage"] == "offline"),
                "cleanup operation mismatch",
            )
            a = self.one("SELECT * FROM attempts WHERE id=? AND run=?", row["attempt"], obligation["run"])
            check(
                cleanup_digest != row["proof"]
                and not self.db.execute(
                    "SELECT 1 FROM evidence WHERE digest=?", (cleanup_digest,)
                ).fetchone()
                and not self.db.execute(
                    "SELECT 1 FROM cleanup_obligations WHERE receipt=?", (cleanup_digest,)
                ).fetchone(),
                "unrelated or reused cleanup receipt",
            )
            if obligation["stage"] == "offline":
                check(a["status"] == "quarantine", "cleanup mismatch")
                self.db.execute(
                    "UPDATE attempts SET status='revoked',cleanup=? WHERE id=?", (cleanup_digest, a["id"])
                )
            self.db.execute(
                "UPDATE cleanup_obligations SET resolved=?,receipt=? WHERE op=?",
                (self.now(), cleanup_digest, obligation["op"]),
            )
            self.db.execute(
                "UPDATE outbox SET status='done',external_ref=?,at=? WHERE op=?",
                (cleanup_digest, self.now(), obligation["op"]),
            )
            retry = (
                obligation["stage"] == "offline"
                and row["reason"] == "worker-lost"
                and a["generation"] < 2
                and self.controls()["admission"]
                and row["project"] == self.project
            )
            return self.event(
                row,
                "cleanup",
                actor,
                "queued" if retry else row["state"],
                ref=cleanup_digest,
                reason=None if retry else row["reason"],
                resume=None if retry else "rescope",
                candidate=None if retry else row["candidate"],
                proof=None if retry else row["proof"],
            )

    def record(self, task, version, packet):
        with self.write():
            row = self.current(task, version, "verifying", "draft-pr")
            stage = "offline" if row["state"] == "verifying" else "pr-head"
            v = validate_receipt(packet, self.binding(row, stage), self.policy, self.key, self.now())
            proof = packet["proof"]
            if stage == "offline":
                a = self.one("SELECT * FROM attempts WHERE id=?", row["attempt"])
                check(
                    a["status"] == "verifying" and min(a["expires"], a["deadline"]) > self.now(),
                    "lease expired",
                )
                self.db.execute(
                    "UPDATE attempts SET status=?,ended=?,cleanup=?,token_hash=NULL WHERE id=?",
                    (
                        v["decision"] if v["cleanup"] == "confirmed" else "quarantine",
                        self.now(),
                        v["cleanup"],
                        a["id"],
                    ),
                )
            else:
                check(v["created"] >= row["updated"], "pre-PR evidence")
            self.db.execute(
                "INSERT INTO evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    proof,
                    task,
                    v["attempt"],
                    v["run"],
                    stage,
                    v["candidate"],
                    v["verifier"],
                    "private://" + stage + "/" + v["attempt"],
                    v["created"],
                    v["expires"],
                    v["visibility"],
                    v["redaction"],
                    v["decision"],
                    json.dumps(v["checks"]),
                ),
            )
            if v["decision"] != "accept":
                self.revoke(row)
                rejected = v["decision"] == "reject"
                clean = v["cleanup"] == "confirmed"
                return self.event(
                    row,
                    "verdict",
                    "observer",
                    "rejected" if rejected else "blocked",
                    reason="technical-rejection" if rejected else "missing-proof",
                    proof=proof,
                    owner=self.policy["release_owner"],
                    resume="rescope" if clean else "confirm-cleanup",
                    effect="notify" if clean else "cancel-cleanup",
                )
            return self.event(
                row,
                "verdict",
                "observer",
                "candidate-ready" if stage == "offline" else "review",
                proof=proof,
                effect="manual-draft" if stage == "offline" else "notify",
            )

    def fresh(self, row, packet, stage):
        v = validate_receipt(packet, self.binding(row, stage), self.policy, self.key, self.now())
        check(packet["proof"] == row["proof"] and v["decision"] == "accept", "wrong evidence")

    def draft(self, task, version, actor, packet, *, head, pr, op):
        self.operator(actor)
        with self.write():
            row = self.current(task, version, "candidate-ready")
            check(
                self.controls()["publication"] and self.policy.get("mode") != "rehearsal",
                "publication paused",
            )
            self.fresh(row, packet, "offline")
            check(row["candidate"] == head and type(pr) is int and pr > 0, "PR mismatch")
            result = self.db.execute(
                """UPDATE outbox SET status='done',external_ref=? WHERE op=? AND
                effect='manual-draft' AND status IN ('pending','reconcile') AND
                op IN (SELECT op FROM events WHERE task=? AND expected=?)""",
                (str(pr), op, task, version - 1),
            )
            check(result.rowcount == 1, "unreconciled operation")
            return self.event(row, "observe-draft", actor, "draft-pr", pr=pr, ref=str(pr))

    def review(self, task, version, actor, head, *, approve, packet=None):
        # A local rehearsal can only be declined by its operator, never approved.
        rehearsal = self.policy.get("mode") == "rehearsal"
        check(
            (not rehearsal and actor in self.policy["reviewers"]) or (rehearsal and not approve),
            "unauthorized reviewer",
        )
        with self.write():
            row = self.current(task, version, "review", "candidate-ready", "draft-pr")
            check(row["project"] == self.project, "stale release policy")
            check(row["candidate"] == head, "wrong candidate")
            if not approve:
                self.revoke(row)
                self.decision(row, actor, "merge", "reject", "declined")
                return self.event(row, "decline", actor, "rejected", reason="declined", effect="notify")
            check(row["state"] == "review" and self.controls()["publication"], "review unavailable")
            check(
                self.policy.get("branch_enforced") is True
                or self.policy.get("manual_release_confirmed") is True,
                "repository release policy not confirmed",
            )
            self.fresh(row, packet, "pr-head")
            self.decision(row, actor, "merge", "approve")
            return self.event(row, "approve", actor, "human-approved", ref=head)

    def merged(self, task, version, actor, packet, *, head, merge_sha):
        self.operator(actor)
        with self.write():
            row = self.current(task, version, "human-approved")
            check(
                self.controls()["publication"] and self.policy.get("mode") != "rehearsal",
                "publication paused",
            )
            self.fresh(row, packet, "pr-head")
            check(head == row["candidate"], "unreviewed head")
            self.one(
                """SELECT 1 FROM decisions WHERE task=? AND decision='approve' AND action='merge'
                        AND head=? AND scope=? AND policy=? AND proof=? AND revoked IS NULL""",
                task,
                head,
                row["scope"],
                row["project"],
                row["proof"],
            )
            require(merge_sha, HEX + "{40}")
            row = self.event(row, "observe-merge", actor, "merged", merge_sha=merge_sha)
            self.db.execute(
                "INSERT INTO deployments(task,project,merge_sha,deadline,owner) VALUES(?,?,?,?,?)",
                (task, row["project"], merge_sha, self.now() + 3600, self.policy["release_owner"]),
            )
            return self.event(row, "observe-release", actor, "observing")

    def release_history(self, task):
        check(self.schema_version >= 3, "release history requires migration")
        rows = []
        for record in self.db.execute(
            "SELECT * FROM release_history WHERE task=? ORDER BY version", (task,)
        ):
            row = dict(record)
            for name in ("outcomes", "merge_receipt"):
                if row[name]:
                    row[name] = json.loads(row[name])
            rows.append(row)
        return rows

    def observe(self, task, version, actor, *, deployed, release, rollback, outcomes, merge_receipt=None):
        self.operator(actor)
        with self.write():
            row = self.current(task, version, "observing")
            check(row["project"] == self.project, "stale policy")
            require(deployed, HEX + "{40}")
            require(release)
            require(rollback)
            check(
                set(outcomes) == OBSERVATIONS and all(type(x) is bool for x in outcomes.values()),
                "missing observations",
            )
            deadline = self.one("SELECT deadline FROM deployments WHERE task=?", task)["deadline"]
            now = self.now()
            if merge_receipt is not None:
                validate_merge_receipt(
                    merge_receipt,
                    self.binding(row, "merge-result"),
                    row["candidate"],
                    row["pr"],
                    self.key,
                    row["updated"],
                    now,
                )
            if now >= deadline:
                reason = "deadline"
            elif deployed != row["merge_sha"]:
                reason = "revision"
            elif not all(outcomes.values()):
                reason = "checks"
            elif merge_receipt is None:
                reason = "missing-merge-proof"
            else:
                reason = None
            ok = reason is None
            self.db.execute(
                """INSERT INTO release_history
                (task,version,actor,at,deployed,release,rollback,outcomes,deadline,merge_receipt,reason)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    task,
                    version,
                    actor,
                    now,
                    deployed,
                    release,
                    rollback,
                    json.dumps(outcomes),
                    deadline,
                    json.dumps(merge_receipt) if merge_receipt else None,
                    reason,
                ),
            )
            self.db.execute(
                "UPDATE deployments SET observed=?,release=?,rollback=?,outcomes=? WHERE task=?",
                (deployed, release, rollback, json.dumps(outcomes), task),
            )
            return self.event(
                row,
                "deployed",
                actor,
                "closed" if ok else "blocked",
                ref=deployed,
                reason=None if ok else "observation-failed",
                owner=self.policy["release_owner"],
                resume=None if ok else "inspect-deployment",
                effect="audit" if ok else "notify",
            )

    def tick(self):
        """No network effects. Only the operator can confirm off-host cleanup."""
        if self.recovery:
            return []
        now, changed = self.now(), []
        self.db.execute("UPDATE controls SET heartbeat=? WHERE id=1", (now,))
        if self.read_only:
            return changed
        with self.write():
            for record in self.db.execute("""SELECT t.*, a.expires AS lease_until, a.deadline,
                       e.expires AS proof_until, d.deadline AS observe_until FROM tasks t
                       LEFT JOIN attempts a ON a.id=t.attempt LEFT JOIN evidence e ON e.digest=t.proof
                       LEFT JOIN deployments d ON d.task=t.id
                       WHERE t.state NOT IN ('closed','rejected','cancelled','blocked')""").fetchall():
                row = dict(record)
                if row["state"] == "observing":
                    if now >= row["observe_until"]:
                        self.db.execute(
                            """INSERT INTO release_history
                            (task,version,actor,at,deadline,reason) VALUES(?,?,'system',?,?,'deadline')""",
                            (row["id"], row["version"], now, row["observe_until"]),
                        )
                        changed.append(
                            self.event(
                                row,
                                "deadline",
                                "system",
                                "blocked",
                                effect="notify",
                                reason="observation-failed",
                                owner=self.policy["release_owner"],
                                resume="inspect-deployment",
                            )
                        )
                    continue
                reason = None
                if row["project"] != self.project:
                    reason = "policy-change"
                elif row["state"] in ACTIVE:
                    if now >= row["deadline"]:
                        reason = "timeout"
                    elif now >= row["lease_until"]:
                        reason = "worker-lost"
                elif row["proof_until"] and now >= row["proof_until"]:
                    reason = "review-expired"
                if reason:
                    changed.append(self.halt(row, "system", reason))
        return changed

    def switch(self, actor, *, admission=None, publication=None, cancel=False):
        if admission or publication:
            self.operator(actor)
        with self.write():
            now = self.now()
            check(not publication or self.policy.get("mode") != "rehearsal", "rehearsal cannot publish")
            if admission is not None:
                self.db.execute("UPDATE controls SET admission=?", (int(admission),))
            if publication is not None:
                self.db.execute("UPDATE controls SET publication=?", (int(publication),))
            if cancel:
                check(not admission and not publication, "cannot cancel while enabling")
                for row in self.db.execute("""SELECT * FROM tasks WHERE state NOT IN
                    ('closed','rejected','cancelled','merged','observing')""").fetchall():
                    self.halt(dict(row), actor, "cancelled", target="cancelled")
            self.db.execute(
                "INSERT INTO events(op,action,actor,state,at) VALUES(?,?,?,?,?)",
                (uid(), "switch", actor, json.dumps(self.controls()), now),
            )
            return self.controls()

    def pending_count(self):
        return self.db.execute("""SELECT count(*) FROM outbox o JOIN events e ON e.op=o.op
                               WHERE o.status!='done'""").fetchone()[0]

    def outbox(self):
        return [
            dict(row)
            for row in self.db.execute("""SELECT o.*,e.task,e.expected FROM outbox o
                JOIN events e ON e.op=o.op WHERE o.status!='done' ORDER BY e.seq""")
        ]

    def obligations(self):
        check(self.schema_version >= 3, "cleanup ledger requires migration")
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT * FROM cleanup_obligations WHERE resolved IS NULL ORDER BY opened,op"
            )
        ]

    def reconcile(self, op, actor, disposition, ref):
        self.operator(actor)
        require(op, HEX + "{64}")
        require(ref)
        with self.write():
            record = self.one("SELECT o.*,e.task FROM outbox o JOIN events e USING(op) WHERE op=?", op)
            check(record["status"] == "reconcile", "operation no longer outstanding")
            if record["effect"] == "manual-draft":
                # Never turn a withdrawn operation into a published draft.
                row = self.task(record["task"])
                check(
                    row["state"] in ("blocked", "cancelled", "rejected") and row["pr"] is None,
                    "use observed draft identity",
                )
                check(disposition in ("absent", "withdrawn"), "verify the original draft disposition")
                require(ref, HEX + "{64}")
                action = "resolve-withdrawn-draft"
            else:
                check(
                    record["effect"] == "notify" and disposition in ("observed", "abandoned"),
                    "use effect-specific confirmation",
                )
                action = "resolve-notification"
            now = self.now()
            self.db.execute(
                "UPDATE outbox SET status='done',external_ref=?,at=? WHERE op=?", (ref, now, op)
            )
            self.db.execute(
                """INSERT INTO events(task,op,action,actor,state,ref,at)
                            VALUES(?,?,?,?,?,?,?)""",
                (record["task"], uid(), action, actor, disposition, json.dumps([op, ref]), now),
            )
            return self.one("SELECT * FROM outbox WHERE op=?", op)

    def delivery(self, op, actor, outcome, ref=None):
        self.operator(actor)
        require(op, HEX + "{64}")
        with self.write():
            event = self.one("SELECT * FROM outbox WHERE op=?", op)
            check(event["status"] == "pending", "already delivered or requires reconciliation")
            if outcome == "delivered":
                check(event["effect"] != "manual-draft", "use observed draft identity")
                check(event["effect"] != "cancel-cleanup", "use cleanup confirmation")
                require(ref)
                status = "done"
            else:
                check(outcome in ("uncertain", "failure"), "invalid delivery outcome")
                status = (
                    "pending"
                    if event["effect"] == "notify" and outcome == "failure" and event["retries"] < 2
                    else "reconcile"
                )
                ref = None
            self.db.execute(
                "UPDATE outbox SET status=?,retries=retries+1,external_ref=?,at=? WHERE op=?",
                (status, ref, self.now(), op),
            )
            return self.one("SELECT * FROM outbox WHERE op=?", op)

    def status(self):
        controls, now = self.controls(), self.now()
        counts = dict(self.db.execute("SELECT state,count(*) FROM tasks GROUP BY state"))
        times = self.one("""SELECT MIN(CASE WHEN state='blocked' THEN updated END) blocked,
                          MIN(CASE WHEN state IN ('leased','building','verifying') THEN a.heartbeat END) lease
                          FROM tasks LEFT JOIN attempts a ON tasks.attempt=a.id""")
        orphaned = self.one(
            "SELECT count(*) n FROM cleanup_obligations WHERE resolved IS NULL"
            if self.schema_version >= 3
            else "SELECT count(*) n FROM attempts WHERE status='quarantine'"
        )["n"]
        return dict(
            schema="eden.status/v1",
            at=now,
            heartbeat_at=controls["heartbeat"],
            recovery=self.recovery,
            read_only=self.read_only,
            counts=counts,
            admission="enabled" if controls["admission"] and not self.read_only else "disabled",
            publication="manual-only"
            if controls["publication"] and not self.read_only and self.policy.get("mode") != "rehearsal"
            else "disabled",
            blocked_queue_age_seconds=now - (times["blocked"] or now),
            lease_age_seconds=now - (times["lease"] or now),
            orphaned_previews=orphaned,
            cost_limit_ok=self.policy.get("paid_budget_cents") == 0,
            public_checks_pending=counts.get("observing", 0),
            public_check_failures=self.one(
                "SELECT count(*) n FROM tasks WHERE reason='observation-failed'"
            )["n"],
            pending_operations=self.pending_count(),
        )

    def reobserve(self, task, version, actor, reason_digest):
        self.operator(actor)
        require(reason_digest, HEX + "{64}")
        with self.write():
            row = self.current(task, version, "blocked")
            check(
                row["resume"] == "inspect-deployment"
                and row["merge_sha"]
                and row["project"] == self.project,
                "not awaiting inspection",
            )
            self.db.execute("UPDATE deployments SET deadline=? WHERE task=?", (self.now() + 3600, task))
            return self.event(
                row, "recheck-release", actor, "observing", ref=reason_digest, reason=None, resume=None
            )
