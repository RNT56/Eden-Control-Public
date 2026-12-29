"""Private, attempt-scoped evidence. Only a trusted observer can create receipts."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import time
from typing import Any, Callable
from uuid import uuid4

TTL = 7 * 86400
VERSION = "eden-verifier-v1"
BINDINGS = (
    "project",
    "task",
    "attempt",
    "run",
    "candidate",
    "base",
    "scope",
    "policy",
    "policy_digest",
    "stage",
    "started",
)
HEX = r"[a-f0-9]"
NAME = r"[a-z0-9][a-z0-9._-]{0,95}"


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(data: object) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else encoded(data)).hexdigest()


def require(value: object, pattern: str = NAME) -> str:
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError("invalid identifier")
    return value


def private_write(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o400), "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def read_file(root, name, limit=8 << 20):
    require(name)
    path = root / name
    if root.is_symlink() or not stat.S_ISREG(path.lstat().st_mode) or path.stat().st_nlink != 1:
        raise ValueError("unsafe evidence path")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
        data = file.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError("empty or oversized evidence")
    return data


def required(policy, stage):
    if stage not in ("offline", "pr-head"):
        raise ValueError("unknown verification stage")
    checks = dict(policy["required_checks"])
    if stage == "pr-head":
        if not policy["release_checks"] or set(checks) & set(policy["release_checks"]):
            raise ValueError("ambiguous release checks")
        checks.update(policy["release_checks"])
    if not checks or any(not v or len(v) != len(set(v)) for v in checks.values()):
        raise ValueError("invalid protected checks")
    return checks


def context(policy, task, candidate, scope, *, stage="offline", attempt=None, run=None, started=None):
    return dict(
        project=policy["repository"],
        task=require(task),
        policy=policy["version"],
        policy_digest=digest(policy),
        scope=require(scope, HEX + "{64}"),
        base=require(policy["base_sha"], HEX + "{40}"),
        candidate=require(candidate, HEX + "{40}"),
        attempt=require(attempt or uuid4().hex, HEX + "{32}"),
        run=require(run or uuid4().hex, HEX + "{32}"),
        stage=stage,
        started=int(time.time()) if started is None else started,
    )


def verify(records, binding, checks, directory, cleanup, now, *, capture=None):
    """Derive a decision without trusting reported statuses or worker-supplied check sets."""
    found, invalid, failed = {}, False, False
    if not isinstance(records, list) or not records or len(records) > 64:
        records, invalid = [], True
    references = set()
    for item in records:
        try:
            key = item["id"]
            if key not in checks or key in found or item["binding"] != binding:
                raise ValueError("unexpected record")
            if item["schema"] != "eden.observation/v1" or item["redacted"] is not True:
                raise ValueError("untrusted record")
            if (
                type(item["at"]) is not int
                or not binding["started"] <= item["at"] <= now < binding["started"] + TTL
            ):
                raise ValueError("stale observation")
            require(item["runner"])
            require(item["check_id"])
            if item["check_id"] in references:
                raise ValueError("duplicate observation")
            references.add(item["check_id"])
            if type(item["exit"]) is not int or not item["files"] or key + ".log" not in item["files"]:
                raise ValueError("missing command")
            for name, sha in item["files"].items():
                content = read_file(directory, name)
                if digest(content) != sha:
                    raise ValueError("changed artifact")
                if capture is not None:
                    capture(name, content)
            # A failed command is a rejection, even if it did not reach later assertions.
            if item["exit"] != 0:
                failed = True
                found[key] = "fail"
                continue
            assertions = item["assertions"]
            if set(assertions) != set(checks[key]) or any(type(v) is not bool for v in assertions.values()):
                raise ValueError("missing assertion")
            passed = all(assertions.values())
            failed |= not passed
            found[key] = "pass" if passed else "fail"
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            invalid = True
    complete = not invalid and set(found) == set(checks) and cleanup == "confirmed"
    decision = "reject" if failed else "accept" if complete else "incomplete"
    return dict(
        schema="eden.verdict/v1",
        **binding,
        verifier=VERSION,
        decision=decision,
        created=now,
        expires=binding["started"] + TTL,
        visibility="private",
        redaction="passed" if not invalid else "unverified",
        cleanup="confirmed" if cleanup == "confirmed" else "unconfirmed",
        checks=[
            {
                "id": k,
                "result": found.get(k, "missing"),
                "evidence": digest(next(x for x in records if isinstance(x, dict) and x.get("id") == k))
                if k in found
                else None,
            }
            for k in sorted(checks)
        ],
    )


class Bundle:
    def __init__(self, root, binding, policy):
        if digest(policy) != binding["policy_digest"]:
            raise ValueError("policy changed")
        self.binding, self.checks = binding, required(policy, binding["stage"])
        self.path = Path(root) / require(binding["attempt"], HEX + "{32}")
        self.path.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.records = []

    def observe(self, key, *, runner, exit_code, assertions, log, files=None, check_id=None, at=None):
        """Inputs are a trusted process exit and observer assertions, never issue fields."""
        require(key)
        require(runner)
        if check_id is not None:
            require(check_id)
        if key not in self.checks or (self.path / "index.json").exists():
            raise ValueError("unexpected check or sealed bundle")
        attachments = dict(files or {})
        attachments[key + ".log"] = log
        for name, data in attachments.items():
            require(name)
            if not name.startswith(key + ".") or not isinstance(data, bytes) or len(data) > 8 << 20:
                raise ValueError("invalid attachment")
            # For a substring search the last name byte before _dev= is sufficient.
            # Matching a variable-length prefix would rescan long logs at every byte.
            if re.search(
                rb"(?i)(?:authorization:|set-cookie:|-----BEGIN [^\n]*PRIVATE KEY|gh[pousr]_[A-Za-z0-9]{20,}|[a-z0-9_]_dev=)",
                data,
            ):
                raise ValueError("sensitive artifact")
        for name, data in attachments.items():
            private_write(self.path / name, data)
        self.records.append(
            dict(
                schema="eden.observation/v1",
                id=key,
                runner=require(runner),
                check_id=require(check_id or uuid4().hex),
                binding=self.binding,
                at=int(time.time()) if at is None else at,
                redacted=True,
                assertions=assertions,
                exit=exit_code,
                files={n: digest(v) for n, v in attachments.items()},
            )
        )

    def seal(self, cleanup, now=None):
        at = int(time.time()) if now is None else now
        verdict = verify(self.records, self.binding, self.checks, self.path, cleanup, at)
        index = encoded(
            dict(schema="eden.bundle/v1", verdict=verdict, required=self.checks, observations=self.records)
        )
        private_write(self.path / "index.json", index)
        return verdict, digest(index)


def recheck(
    root: Path | str,
    proof_digest: str,
    *,
    candidate: str,
    attempt: str,
    now: int | None = None,
    capture: Callable[[str, bytes], None] | None = None,
) -> dict[str, Any]:
    """Re-open files using the digest stored separately by the trusted coordinator."""
    now = int(time.time()) if now is None else now
    try:
        path = Path(root) / require(attempt, HEX + "{32}")
        raw = read_file(path, "index.json", 512 * 1024)
        if digest(raw) != proof_digest:
            raise ValueError("proof changed")
        data = json.loads(raw)
        v = data["verdict"]
        if data["schema"] != "eden.bundle/v1" or v["candidate"] != candidate or v["attempt"] != attempt:
            raise ValueError("evidence binding mismatch")
        if not v["created"] <= now < v["expires"]:
            raise ValueError("expired evidence")
        binding = {k: v[k] for k in BINDINGS}
        result = verify(
            data["observations"],
            binding,
            data["required"],
            path,
            v["cleanup"],
            v["created"],
            capture=capture,
        )
        if result != v:
            raise ValueError("observations no longer match verdict")
        if capture is not None:
            capture("index.json", raw)
        return v
    except (OSError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("evidence unavailable") from exc


def authenticate(message: object, key: bytes) -> str:
    """MAC for the private observer-to-coordinator channel. Never provision in a worker."""
    if not isinstance(key, bytes) or len(key) != 32:
        raise ValueError("expected an independent 32-byte verifier key")
    return hmac.digest(key, encoded(message), "sha256").hex()


def receipt(root, proof_digest, key, *, candidate, attempt, now=None):
    now = int(time.time()) if now is None else now
    v = recheck(root, proof_digest, candidate=candidate, attempt=attempt, now=now)
    body = {"verdict": v, "proof": proof_digest, "retrieved": now}
    return dict(body, mac=authenticate(body, key))


def validate_receipt(packet, binding, policy, key, now):
    try:
        body = {k: packet[k] for k in ("verdict", "proof", "retrieved")}
        if not hmac.compare_digest(authenticate(body, key), packet["mac"]):
            raise ValueError("unauthenticated receipt")
        require(body["proof"], HEX + "{64}")
        v = body["verdict"]
        if set(v) != set(BINDINGS) | {
            "schema",
            "verifier",
            "created",
            "expires",
            "decision",
            "visibility",
            "redaction",
            "cleanup",
            "checks",
        }:
            raise ValueError("unexpected verdict shape")
        if any(v[k] != binding[k] for k in BINDINGS) or v["policy_digest"] != digest(policy):
            raise ValueError("foreign attempt or policy")
        if v["schema"] != "eden.verdict/v1" or v["verifier"] != VERSION or v["visibility"] != "private":
            raise ValueError("unknown verifier or visibility")
        if not (
            v["started"] <= v["created"] <= body["retrieved"] <= now < v["expires"]
            and now - body["retrieved"] <= 300
            and v["expires"] == v["started"] + TTL
        ):
            raise ValueError("stale receipt")
        if v["decision"] not in ("accept", "reject", "incomplete"):
            raise ValueError("invalid decision")
        if v["decision"] == "accept":
            if v["redaction"] != "passed" or v["cleanup"] != "confirmed":
                raise ValueError("unconfirmed cleanup or redaction")
            if [x["id"] for x in v["checks"]] != sorted(required(policy, binding["stage"])):
                raise ValueError("missing or duplicate check")
            for check in v["checks"]:
                require(check["evidence"], HEX + "{64}")
                if check["result"] != "pass":
                    raise ValueError("failed check")
        return v
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("invalid receipt") from exc


def validate_merge_receipt(packet, binding, head, pr, key, since, now):
    """The protected verifier authenticates an accepted merge independently of PR-head approval."""
    try:
        body = packet["body"]
        if (
            set(packet) != {"body", "mac"}
            or set(body)
            != {
                "schema",
                "reviewed_candidate",
                "summary_digest",
                "binding",
                "pr",
                "run",
                "run_attempt",
                "job",
                "check",
                "proof_digests",
                "at",
                "decision",
                "cleanup",
            }
            or not hmac.compare_digest(authenticate(body, key), packet["mac"])
        ):
            raise ValueError("invalid merge receipt")
        if (
            body["schema"] != "eden.merge-result/v1"
            or body["binding"] != binding
            or binding["stage"] != "merge-result"
            or body["reviewed_candidate"] != head
            or body["pr"] != pr
            or body["cleanup"] != "confirmed"
            or body["decision"] != "accept"
            or any(
                type(body[k]) is not int or body[k] <= 0
                for k in ("pr", "run", "run_attempt", "job", "check")
            )
            or type(body["at"]) is not int
            or not since <= body["at"] <= now
            or now - body["at"] > 300
            or not isinstance(body["proof_digests"], list)
            or not 1 <= len(body["proof_digests"]) <= 64
        ):
            raise ValueError("stale, mismatched or incomplete merge result")
        for value in [body["summary_digest"], *body["proof_digests"]]:
            require(value, HEX + "{64}")
        return body
    except (TypeError, KeyError, AttributeError) as exc:
        raise ValueError("invalid merge receipt") from exc
