"""Validate hosted observations using protected metadata and an independent observer.

No workflow dispatch, artifact execution, cache restoration or publication occurs.
Only trusted operator code may provide clients, observer keys and artifact readers.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Literal, Protocol, TypedDict
import hmac
import json
import re
from urllib.parse import quote

from verifier.evidence import authenticate, digest, require


Record = dict[str, Any]
Reader = Callable[[str, int, str, int], bytes]


class HostedValidation(TypedDict):
    schema: Literal["eden.hosted-validation/v1"]
    kind: str
    binding: Record
    observer: str
    pr: int
    run: int
    run_attempt: int
    job: int
    check: int
    workflow_sha: str
    proof_digests: list[str]
    artifacts: list[Record]
    assertions: dict[str, bool]
    cleanup: Literal["confirmed"]
    at: int
    decision: Literal["accept", "reject"]


Validation = tuple[HostedValidation, dict[str, bytes], bool]


class Provider(Protocol):
    repository: str
    repository_id: int

    def _get(self, suffix: str) -> object: ...


class HostedEvidenceError(ValueError):
    def __init__(self, message: str, code: str = "hosted.invalid"):
        super().__init__(message)
        self.code = code


def _positive(value: object) -> int:
    if type(value) is not int or value < 1:
        raise HostedEvidenceError("Expected a positive provider identity")
    return value


def _time(value: object) -> int:
    if not isinstance(value, str):
        raise HostedEvidenceError("Missing provider timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError("Timezone required")
        return int(parsed.timestamp())
    except (ValueError, OverflowError):
        raise HostedEvidenceError("Invalid provider timestamp") from None


def _configuration(policy: Record) -> Record:
    config = policy.get("hosted_verification")
    fields = {
        "observer_repository",
        "observer_repository_id",
        "workflow_id",
        "workflow_path",
        "workflow_sha",
        "check_app_id",
        "check_name",
        "job_name",
        "runner_group_id",
        "runner_group_name",
        "runner_labels",
        "observer",
        "observer_assertions",
        "max_age_seconds",
        "max_artifact_bytes",
    }
    if not isinstance(config, dict) or set(config) != fields:
        raise HostedEvidenceError("Protected hosted-verification policy is missing or incomplete")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", config["observer_repository"]):
        raise HostedEvidenceError("Invalid observer repository")
    for field in ("observer_repository_id", "workflow_id", "check_app_id"):
        _positive(config[field])
    require(config["workflow_sha"], r"[a-f0-9]{40}")
    require(config["observer"])
    if (
        not re.fullmatch(r"\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml", config["workflow_path"])
        or type(config["runner_group_id"]) is not int
        or config["runner_group_id"] < 0
        or not isinstance(config["runner_group_name"], str)
        or not config["runner_group_name"]
        or not isinstance(config["check_name"], str)
        or not config["check_name"]
        or not isinstance(config["job_name"], str)
        or not config["job_name"]
    ):
        raise HostedEvidenceError("Protected workflow, check and runner facts are required")
    for field in ("runner_labels", "observer_assertions"):
        values = config[field]
        if (
            not isinstance(values, list)
            or not values
            or len(values) != len(set(values))
            or any(not isinstance(value, str) or not value for value in values)
        ):
            raise HostedEvidenceError("Invalid protected hosted expectations")
    if "self-hosted" in config["runner_labels"]:
        raise HostedEvidenceError("The pilot requires a disposable hosted runner")
    if (
        type(config["max_age_seconds"]) is not int
        or not 1 <= config["max_age_seconds"] <= 3600
        or type(config["max_artifact_bytes"]) is not int
        or not 1 <= config["max_artifact_bytes"] <= 8 << 20
    ):
        raise HostedEvidenceError("Invalid hosted evidence limits")
    return config


def _get(client: Provider, suffix: str) -> Record:
    # The read-only adapter exposes a fixed-origin GET transport. Candidate data
    # never controls the request origin, repository or method.
    value = client._get(suffix)
    if not isinstance(value, dict):
        raise HostedEvidenceError("Provider metadata is unavailable")
    return value


def _receipt(observer_packet: Record, observer_key: bytes) -> Record:
    if not isinstance(observer_packet, dict) or set(observer_packet) != {"body", "mac"}:
        raise HostedEvidenceError(
            "Authenticated independent observer receipt is required", "observer.authentication"
        )
    body = observer_packet["body"]
    if not isinstance(body, dict) or not isinstance(observer_packet["mac"], str):
        raise HostedEvidenceError("Invalid independent observer receipt", "observer.authentication")
    if not hmac.compare_digest(authenticate(body, observer_key), observer_packet["mac"]):
        raise HostedEvidenceError("Independent observer authentication failed", "observer.authentication")
    return body


def _identity(
    body: Record,
    config: Record,
    binding: Record,
    kind: str,
    pr_number: int,
    run_id: int,
    job_id: int,
    check_id: int,
) -> None:
    expected_body = {
        "schema",
        "observer",
        "kind",
        "binding",
        "pr",
        "hosted_run",
        "hosted_attempt",
        "hosted_job",
        "check",
        "workflow_sha",
        "at",
        "exit",
        "assertions",
        "artifacts",
        "cleanup",
        "redacted",
    }
    if (
        set(body) != expected_body
        or body["schema"] != "eden.hosted-observer/v1"
        or any(
            type(body[key]) is not int or body[key] <= 0
            for key in ("pr", "hosted_run", "hosted_attempt", "hosted_job", "check")
        )
        or body["observer"] != config["observer"]
        or body["kind"] != kind
        or body["binding"] != binding
        or body["pr"] != pr_number
        or body["hosted_run"] != run_id
        or body["hosted_job"] != job_id
        or body["check"] != check_id
        or body["workflow_sha"] != config["workflow_sha"]
    ):
        raise HostedEvidenceError(
            "Independent receipt does not identify this exact attempt", "observer.identity"
        )


def _observation(body: Record, config: Record, binding: Record, now: int) -> dict[str, bool]:
    if (
        type(body["at"]) is not int
        or not binding["started"] <= body["at"] <= now
        or now - body["at"] > config["max_age_seconds"]
        or type(body["exit"]) is not int
        or body["cleanup"] != "confirmed"
        or body["redacted"] is not True
    ):
        raise HostedEvidenceError("Observer result is stale, incomplete or unredacted", "observer.result")
    assertions = body["assertions"]
    if (
        not isinstance(assertions, dict)
        or set(assertions) != set(config["observer_assertions"])
        or any(type(value) is not bool for value in assertions.values())
    ):
        raise HostedEvidenceError(
            "Independent observer assertions differ from approved expectations", "observer.result"
        )

    return assertions


def _pull_request(
    policy: Record,
    binding: Record,
    candidate_client: Provider,
    kind: str,
    pr_number: int,
    reviewed_candidate: str | None,
) -> None:
    pr = _get(candidate_client, "/pulls/" + str(pr_number))
    expected_head = binding["candidate"]
    if kind == "merge-result":
        require(reviewed_candidate, r"[a-f0-9]{40}")
        if (
            pr.get("state") != "closed"
            or pr.get("merged") is not True
            or pr.get("merge_commit_sha") != binding["candidate"]
        ):
            raise HostedEvidenceError("The actual merge revision is required", "provider.pull_request")
        expected_head = reviewed_candidate
    elif kind != "pr-head" or pr.get("state") != "open" or pr.get("draft") is not True or pr.get("merged"):
        raise HostedEvidenceError(
            "PR-head verification requires the selected open draft PR", "provider.pull_request"
        )
    if kind == "pr-head":
        branch = policy.get("base_branch", policy.get("base", "main"))
        if not isinstance(branch, str) or not re.fullmatch(r"[A-Za-z0-9_./-]{1,100}", branch):
            raise HostedEvidenceError("Missing approved protected base branch", "provider.pull_request")
        current_base = _get(candidate_client, "/branches/" + quote(branch, safe=""))
        if current_base.get("commit", {}).get("sha") != binding["base"]:
            raise HostedEvidenceError(
                "Protected base advanced. Scope and evidence require review", "provider.pull_request"
            )
    if (
        pr.get("number") != pr_number
        or pr.get("head", {}).get("sha") != expected_head
        or pr.get("head", {}).get("repo", {}).get("id") != policy["repository_id"]
        or pr.get("base", {}).get("repo", {}).get("id") != policy["repository_id"]
        or pr.get("base", {}).get("sha") != binding["base"]
        or pr.get("base", {}).get("ref") != policy.get("base_branch", policy.get("base", "main"))
    ):
        raise HostedEvidenceError(
            "PR repository, number, base or head differs from approved candidate", "provider.pull_request"
        )


def _check(check: Record, config: Record, binding: Record, body: Record) -> None:
    check_id, kind, run_id, job_id = body["check"], body["kind"], body["hosted_run"], body["hosted_job"]
    if (
        check.get("id") != check_id
        or check.get("head_sha") != binding["candidate"]
        or check.get("name") != config["check_name"]
        or check.get("app", {}).get("id") != config["check_app_id"]
        or check.get("status") != "completed"
        or check.get("external_id")
        != "eden:" + kind + ":" + str(run_id) + ":" + str(body["hosted_attempt"]) + ":" + str(job_id)
    ):
        raise HostedEvidenceError("Check identity, app or candidate is untrusted", "provider.check")


def _workflow(run: Record, config: Record, body: Record) -> None:
    run_id = body["hosted_run"]
    if (
        run.get("id") != run_id
        or run.get("workflow_id") != config["workflow_id"]
        or run.get("path") != config["workflow_path"]
        or run.get("head_sha") != config["workflow_sha"]
        or run.get("repository", {}).get("id") != config["observer_repository_id"]
        or run.get("repository", {}).get("full_name") != config["observer_repository"]
        or run.get("head_repository", {}).get("id") != config["observer_repository_id"]
        or run.get("event") != "workflow_dispatch"
        or run.get("status") != "completed"
        or type(run.get("run_attempt")) is not int
        or run["run_attempt"] < 1
        or run["run_attempt"] != body["hosted_attempt"]
    ):
        raise HostedEvidenceError(
            "Run is not the pinned protected observer workflow attempt", "provider.workflow"
        )


def _job(job: Record, config: Record, body: Record) -> None:
    run_id, job_id = body["hosted_run"], body["hosted_job"]
    if (
        job.get("id") != job_id
        or job.get("run_id") != run_id
        or job.get("run_attempt") != body["hosted_attempt"]
        or job.get("name") != config["job_name"]
        or job.get("status") != "completed"
        or type(job.get("runner_id")) is not int
        or job["runner_id"] < 1
        or job.get("runner_group_id") != config["runner_group_id"]
        or job.get("runner_group_name") != config["runner_group_name"]
        or not isinstance(job.get("runner_name"), str)
        or not job["runner_name"]
        or not isinstance(job.get("labels"), list)
        or set(job["labels"]) != set(config["runner_labels"])
    ):
        raise HostedEvidenceError(
            "Job or disposable runner identity differs from approved facts", "provider.job"
        )


def _timeline(
    check: Record, run: Record, job: Record, binding: Record, body: Record, config: Record, now: int
) -> int:
    for result in (check, run, job):
        if result.get("conclusion") not in ("success", "failure", "timed_out", "cancelled"):
            raise HostedEvidenceError(
                "A skipped, missing or indeterminate result cannot establish acceptance",
                "provider.conclusion",
            )
    created = _time(run.get("created_at"))
    attempt_started = _time(run.get("run_started_at"))
    job_started = _time(job.get("started_at"))
    completed = [
        _time(check.get("completed_at")),
        _time(job.get("completed_at")),
        _time(run.get("updated_at")),
    ]
    if (
        not binding["started"] <= created <= attempt_started <= job_started <= min(completed)
        or not max(completed) <= body["at"] <= now
        or any(now - timestamp > config["max_age_seconds"] for timestamp in completed)
    ):
        raise HostedEvidenceError("Provider run or command output is stale", "provider.timeline")

    return attempt_started


def _artifact_metadata(
    metadata: Record, artifact: Record, config: Record, body: Record, attempt_started: int, now: int
) -> None:
    artifact_id, run_id = artifact["id"], body["hosted_run"]
    if (
        metadata.get("id") != artifact_id
        or metadata.get("name") != artifact["name"]
        or metadata.get("size_in_bytes") != artifact["bytes"]
        or metadata.get("expired") is not False
        or metadata.get("digest") != "sha256:" + artifact["sha256"]
        or metadata.get("workflow_run", {}).get("id") != run_id
        or metadata.get("workflow_run", {}).get("head_sha") != config["workflow_sha"]
        or not attempt_started <= _time(metadata.get("created_at")) <= body["at"]
        or _time(metadata.get("expires_at")) <= now
    ):
        raise HostedEvidenceError(
            "Proof metadata is expired or belongs to another run", "artifact.metadata"
        )


def _proofs(
    body: Record,
    config: Record,
    observer_client: Provider,
    artifact_reader: Reader,
    attempt_started: int,
    now: int,
) -> dict[str, bytes]:
    kind = body["kind"]
    artifacts = body["artifacts"]
    if not isinstance(artifacts, list) or not 1 <= len(artifacts) <= 8:
        raise HostedEvidenceError("Retrievable proof is required", "artifact.identity")
    files: dict[str, bytes] = {}
    artifact_ids: set[int] = set()
    artifact_names: set[str] = set()
    for artifact in artifacts:
        if not isinstance(artifact, dict) or set(artifact) != {"id", "name", "sha256", "bytes"}:
            raise HostedEvidenceError("Invalid proof identity", "artifact.identity")
        artifact_id = _positive(artifact["id"])
        require(artifact["name"])
        require(artifact["sha256"], r"[a-f0-9]{64}")
        if (
            artifact_id in artifact_ids
            or artifact["name"] in artifact_names
            or type(artifact["bytes"]) is not int
            or not 1 <= artifact["bytes"] <= config["max_artifact_bytes"]
        ):
            raise HostedEvidenceError("Duplicate, missing or oversized proof", "artifact.identity")
        artifact_ids.add(artifact_id)
        artifact_names.add(artifact["name"])
        metadata = _get(observer_client, "/actions/artifacts/" + str(artifact_id))
        _artifact_metadata(metadata, artifact, config, body, attempt_started, now)
        # The reader is trusted off-VPS code. It receives fixed identities, never
        # a URL taken from a worker, issue body or API redirect response.
        raw = artifact_reader(
            config["observer_repository"], artifact_id, artifact["sha256"], config["max_artifact_bytes"]
        )
        if not isinstance(raw, bytes) or len(raw) != artifact["bytes"] or digest(raw) != artifact["sha256"]:
            raise HostedEvidenceError(
                "Retrieved proof differs from its authenticated digest", "artifact.content"
            )
        # Store as opaque data. Never unpack archives, import modules or restore caches.
        files[kind + ".artifact-" + str(artifact_id) + ".bin"] = raw
    return files


def _validate_raw(
    policy: Record,
    binding: Record,
    candidate_client: Provider,
    observer_client: Provider,
    *,
    kind: str,
    pr_number: int,
    run_id: int,
    job_id: int,
    check_id: int,
    observer_packet: Record,
    observer_key: bytes,
    artifact_reader: Reader,
    now: int,
    reviewed_candidate: str | None = None,
) -> Validation:
    config = _configuration(policy)
    if type(now) is not int or now < binding["started"]:
        raise HostedEvidenceError("Invalid observer clock")
    if (
        binding["stage"] != kind
        or binding["project"] != policy["repository"]
        or binding["base"] != policy["base_sha"]
        or binding["policy_digest"] != digest(policy)
    ):
        raise HostedEvidenceError("Hosted verification binding differs from protected policy")
    if (candidate_client.repository, candidate_client.repository_id) != (
        policy["repository"],
        policy["repository_id"],
    ) or (observer_client.repository, observer_client.repository_id) != (
        config["observer_repository"],
        config["observer_repository_id"],
    ):
        raise HostedEvidenceError("Provider clients target the wrong repositories")
    for value in (pr_number, run_id, job_id, check_id):
        _positive(value)
    body = _receipt(observer_packet, observer_key)
    _identity(body, config, binding, kind, pr_number, run_id, job_id, check_id)
    assertions = _observation(body, config, binding, now)
    _pull_request(policy, binding, candidate_client, kind, pr_number, reviewed_candidate)
    check = _get(candidate_client, "/check-runs/" + str(check_id))
    run = _get(observer_client, "/actions/runs/" + str(run_id))
    job = _get(observer_client, "/actions/jobs/" + str(job_id))
    _check(check, config, binding, body)
    _workflow(run, config, body)
    _job(job, config, body)
    attempt_started = _timeline(check, run, job, binding, body, config, now)
    files = _proofs(body, config, observer_client, artifact_reader, attempt_started, now)
    artifacts = body["artifacts"]
    passed = (
        body["exit"] == 0
        and all(assertions.values())
        and all(result["conclusion"] == "success" for result in (check, run, job))
    )
    summary: HostedValidation = {
        "schema": "eden.hosted-validation/v1",
        "kind": kind,
        "binding": binding,
        "observer": config["observer"],
        "pr": pr_number,
        "run": run_id,
        "run_attempt": run["run_attempt"],
        "job": job_id,
        "check": check_id,
        "workflow_sha": config["workflow_sha"],
        "proof_digests": sorted(artifact["sha256"] for artifact in artifacts),
        "artifacts": sorted(artifacts, key=lambda artifact: artifact["id"]),
        "assertions": assertions,
        "cleanup": "confirmed",
        "at": now,
        "decision": "accept" if passed else "reject",
    }
    return summary, files, passed


def _validate(*args: Any, **kwargs: Any) -> Validation:
    try:
        return _validate_raw(*args, **kwargs)
    except (KeyError, TypeError, AttributeError, OverflowError) as error:
        raise HostedEvidenceError("Required hosted provider facts are missing or malformed") from error


def observe_pr_head(
    bundle: Any, policy: Record, candidate_client: Provider, observer_client: Provider, **kwargs: Any
) -> HostedValidation:
    """Record only independently verified PR-head proof in the existing bundle."""
    if set(bundle.checks.get("pr-head", [])) != {"trusted-run", "head-sha", "success"}:
        raise HostedEvidenceError("Protected PR-head assertion policy differs from this verifier")
    summary, files, passed = _validate(
        policy, bundle.binding, candidate_client, observer_client, kind="pr-head", **kwargs
    )
    bundle.observe(
        "pr-head",
        runner="github-hosted",
        exit_code=0 if passed else 1,
        assertions={"trusted-run": True, "head-sha": True, "success": passed},
        log=json.dumps(summary, sort_keys=True).encode(),
        files=files,
        check_id="github-" + str(summary["check"]) + "-" + str(summary["run_attempt"]),
        at=summary["at"],
    )
    return summary


def verify_merge_result(
    policy: Record, binding: Record, candidate_client: Provider, observer_client: Provider, **kwargs: Any
) -> HostedValidation:
    """Verify an actual merge revision separately. This cannot satisfy a PR-head gate."""
    summary, _, _ = _validate(
        policy, binding, candidate_client, observer_client, kind="merge-result", **kwargs
    )
    return summary


def merge_receipt(
    policy: Record,
    binding: Record,
    candidate_client: Provider,
    observer_client: Provider,
    *,
    reviewed_candidate: str,
    verifier_key: bytes,
    **kwargs: Any,
) -> Record:
    """Run only on the independent verifier after observing the human merge."""
    verified = verify_merge_result(
        policy, binding, candidate_client, observer_client, reviewed_candidate=reviewed_candidate, **kwargs
    )
    if verified["decision"] != "accept":
        raise HostedEvidenceError("merge checks did not pass")
    body = {
        "schema": "eden.merge-result/v1",
        "reviewed_candidate": reviewed_candidate,
        "summary_digest": digest(verified),
        "binding": verified["binding"],
        "pr": verified["pr"],
        "run": verified["run"],
        "run_attempt": verified["run_attempt"],
        "job": verified["job"],
        "check": verified["check"],
        "proof_digests": verified["proof_digests"],
        "at": verified["at"],
        "decision": verified["decision"],
        "cleanup": verified["cleanup"],
    }
    return {"body": body, "mac": authenticate(body, verifier_key)}
