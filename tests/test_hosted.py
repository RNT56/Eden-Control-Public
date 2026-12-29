import copy
from datetime import datetime, timezone
import tempfile
import unittest

from verifier.evidence import Bundle, authenticate, context, digest, validate_merge_receipt
from verifier.hosted import HostedEvidenceError, observe_pr_head, verify_merge_result, merge_receipt


BASE, HEAD, WORKFLOW, MERGE = (character * 40 for character in "abcd")
KEY = b"i" * 32
NOW = 1100
RAW = b'{"synthetic":true,"assertions":["stale-write","cleanup"]}\n'


def timestamp(seconds):
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()


def fixture(kind="pr-head"):
    config = {
        "observer_repository": "owner/protected-observer",
        "observer_repository_id": 99,
        "workflow_id": 4,
        "workflow_path": ".github/workflows/observe.yml",
        "workflow_sha": WORKFLOW,
        "check_app_id": 7,
        "check_name": "Independent candidate observation",
        "job_name": "observe",
        "runner_group_id": 1,
        "runner_group_name": "Verified hosted group",
        "runner_labels": ["ubuntu-latest"],
        "observer": "protected-observer-v1",
        "observer_assertions": ["stale-write", "cleanup"],
        "max_age_seconds": 300,
        "max_artifact_bytes": 1024,
    }
    policy = {
        "repository": "owner/app",
        "repository_id": 12,
        "base": "main",
        "base_sha": BASE,
        "version": "v1",
        "required_checks": {"offline": ["done"]},
        "release_checks": {"pr-head": ["trusted-run", "head-sha", "success"]},
        "hosted_verification": config,
    }
    binding = context(
        policy, "task-1", HEAD if kind == "pr-head" else MERGE, "a" * 64, stage=kind, started=1000
    )
    pr = {
        "number": 5,
        "draft": kind == "pr-head",
        "state": "open" if kind == "pr-head" else "closed",
        "merged": kind == "merge-result",
        "merge_commit_sha": MERGE if kind == "merge-result" else None,
        "head": {"sha": HEAD, "repo": {"id": 12}},
        "base": {"sha": BASE, "ref": "main", "repo": {"id": 12}},
    }
    check = {
        "id": 8,
        "head_sha": binding["candidate"],
        "name": config["check_name"],
        "app": {"id": 7},
        "status": "completed",
        "conclusion": "success",
        "completed_at": timestamp(1040),
        "external_id": "eden:" + kind + ":10:1:11",
    }
    run = {
        "id": 10,
        "workflow_id": 4,
        "path": config["workflow_path"],
        "head_sha": WORKFLOW,
        "repository": {"id": 99, "full_name": config["observer_repository"]},
        "head_repository": {"id": 99},
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": "success",
        "run_attempt": 1,
        "created_at": timestamp(1001),
        "run_started_at": timestamp(1002),
        "updated_at": timestamp(1045),
    }
    job = {
        "id": 11,
        "run_id": 10,
        "run_attempt": 1,
        "name": "observe",
        "status": "completed",
        "conclusion": "success",
        "runner_id": 13,
        "runner_group_id": 1,
        "runner_group_name": config["runner_group_name"],
        "runner_name": "Disposable runner 1",
        "labels": ["ubuntu-latest"],
        "started_at": timestamp(1003),
        "completed_at": timestamp(1040),
    }
    artifact = {
        "id": 20,
        "name": "redacted-proof",
        "size_in_bytes": len(RAW),
        "expired": False,
        "digest": "sha256:" + digest(RAW),
        "workflow_run": {"id": 10, "head_sha": WORKFLOW},
        "created_at": timestamp(1040),
        "expires_at": timestamp(10000),
    }
    body = {
        "schema": "eden.hosted-observer/v1",
        "observer": config["observer"],
        "kind": kind,
        "binding": binding,
        "pr": 5,
        "hosted_run": 10,
        "hosted_attempt": 1,
        "hosted_job": 11,
        "check": 8,
        "workflow_sha": WORKFLOW,
        "at": 1050,
        "exit": 0,
        "assertions": {"stale-write": True, "cleanup": True},
        "artifacts": [{"id": 20, "name": "redacted-proof", "sha256": digest(RAW), "bytes": len(RAW)}],
        "cleanup": "confirmed",
        "redacted": True,
    }
    return policy, binding, {"pr": pr, "check": check, "run": run, "job": job, "artifact": artifact}, body


class Client:
    def __init__(self, repository, repository_id, responses):
        self.repository, self.repository_id, self.responses = repository, repository_id, responses
        self.requests = []

    def _get(self, suffix):
        self.requests.append(suffix)
        return copy.deepcopy(self.responses[suffix])


def clients(records):
    return (
        Client(
            "owner/app",
            12,
            {
                "/pulls/5": records["pr"],
                "/check-runs/8": records["check"],
                "/branches/main": {"commit": {"sha": BASE}},
            },
        ),
        Client(
            "owner/protected-observer",
            99,
            {
                "/actions/runs/10": records["run"],
                "/actions/jobs/11": records["job"],
                "/actions/artifacts/20": records["artifact"],
            },
        ),
    )


def arguments(body, *, reader=None):
    return {
        "pr_number": 5,
        "run_id": 10,
        "job_id": 11,
        "check_id": 8,
        "observer_packet": {"body": body, "mac": authenticate(body, KEY)},
        "observer_key": KEY,
        "artifact_reader": reader or (lambda repository, identity, sha, limit: RAW),
        "now": NOW,
    }


class HostedTests(unittest.TestCase):
    def test_stable_reasons_do_not_change_signed_records(self):
        for entity, field, value, code in [
            ("pr", "draft", False, "provider.pull_request"),
            ("check", "name", "different", "provider.check"),
            ("job", "runner_id", None, "provider.job"),
            ("run", "run_attempt", False, "provider.workflow"),
            ("artifact", "expired", True, "artifact.metadata"),
            ("body", "hosted_attempt", True, "observer.identity"),
            ("body", "at", NOW - 500, "observer.result"),
        ]:
            with self.subTest(code=code), tempfile.TemporaryDirectory() as root:
                policy, binding, records, body = fixture()
                target = body if entity == "body" else records[entity]
                target[field] = value
                bundle = Bundle(root, binding, policy)
                with self.assertRaises(HostedEvidenceError) as error:
                    observe_pr_head(bundle, policy, *clients(records), **arguments(body))
                self.assertEqual(error.exception.code, code)
                self.assertEqual(bundle.records, [])

    def test_policy_limits_fail_before_provider_reads(self):
        for key, value in [
            ("observer_repository", "wrong"),
            ("workflow_id", True),
            ("job_name", ""),
            ("runner_labels", ["self-hosted"]),
            ("runner_labels", ["a", "a"]),
            ("max_age_seconds", 3601),
            ("max_artifact_bytes", 0),
        ]:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as root:
                policy, binding, records, body = fixture()
                policy["hosted_verification"][key] = value
                binding["policy_digest"] = digest(policy)
                candidate, observer = clients(records)
                bundle = Bundle(root, binding, policy)
                with self.assertRaises(HostedEvidenceError):
                    observe_pr_head(bundle, policy, candidate, observer, **arguments(body))
                self.assertEqual(candidate.requests + observer.requests, [])

    def test_malformed_provider_data_and_clock_boundaries(self):
        for field, value in [
            ("created_at", None),
            ("created_at", "missing"),
            ("created_at", "2021-11-02T00:00:00"),
            ("created_at", timestamp(999)),
            ("updated_at", timestamp(NOW + 1)),
        ]:
            with self.subTest(value=value), tempfile.TemporaryDirectory() as root:
                policy, binding, records, body = fixture()
                records["run"][field] = value
                with self.assertRaises(HostedEvidenceError):
                    observe_pr_head(
                        Bundle(root, binding, policy), policy, *clients(records), **arguments(body)
                    )
        for override in [{"now": 0}, {"observer_packet": {}}, {"observer_packet": {"body": [], "mac": ""}}]:
            with self.subTest(override=override), tempfile.TemporaryDirectory() as root:
                policy, binding, records, body = fixture()
                with self.assertRaises(HostedEvidenceError):
                    observe_pr_head(
                        Bundle(root, binding, policy),
                        policy,
                        *clients(records),
                        **(arguments(body) | override),
                    )

    def test_exact_protected_pr_head_proof_accepts_and_is_retrievable(self):
        policy, binding, records, body = fixture()
        with tempfile.TemporaryDirectory() as root:
            bundle = Bundle(root, binding, policy)
            bundle.observe(
                "offline",
                runner="independent",
                exit_code=0,
                assertions={"done": True},
                log=b"offline proof",
                at=1005,
            )
            summary = observe_pr_head(bundle, policy, *clients(records), **arguments(body))
            verdict, _ = bundle.seal("confirmed", now=NOW)
            self.assertEqual(summary["decision"], "accept")
            self.assertEqual(verdict["decision"], "accept")
            self.assertEqual((bundle.path / "pr-head.artifact-20.bin").read_bytes(), RAW)

    def test_real_failure_records_rejection(self):
        policy, binding, records, body = fixture()
        records["job"]["conclusion"] = "failure"
        body["exit"] = 1
        body["assertions"]["stale-write"] = False
        with tempfile.TemporaryDirectory() as root:
            bundle = Bundle(root, binding, policy)
            result = observe_pr_head(bundle, policy, *clients(records), **arguments(body))
            self.assertEqual(result["decision"], "reject")
            verdict, _ = bundle.seal("confirmed", now=NOW)
            self.assertEqual(verdict["decision"], "reject")

    def test_missing_policy_is_blocked_before_provider_requests(self):
        policy, binding, records, body = fixture()
        del policy["hosted_verification"]
        binding["policy_digest"] = digest(policy)
        body["binding"] = binding
        candidate, observer = clients(records)
        with tempfile.TemporaryDirectory() as root:
            bundle = Bundle(root, binding, policy)
            with self.assertRaises(HostedEvidenceError):
                observe_pr_head(bundle, policy, candidate, observer, **arguments(body))
            self.assertEqual(candidate.requests + observer.requests, [])
            self.assertEqual(bundle.records, [])

    def test_metadata_mismatch_cannot_create_a_receipt(self):
        variants = [
            ("pr", "number", 6),
            ("pr", "draft", False),
            ("pr", "state", "closed"),
            ("check", "head_sha", BASE),
            ("check", "name", "candidate-controlled"),
            ("check", "app", {"id": 9}),
            ("check", "external_id", "wrong-run"),
            ("check", "conclusion", "skipped"),
            ("run", "head_sha", HEAD),
            ("run", "workflow_id", 6),
            ("run", "event", "pull_request_target"),
            ("run", "path", ".github/workflows/candidate.yml"),
            ("run", "run_attempt", 2),
            ("job", "run_id", 9),
            ("job", "run_attempt", 2),
            ("job", "labels", ["self-hosted"]),
            ("job", "runner_group_id", 99),
            ("artifact", "expired", True),
            ("artifact", "digest", "sha256:" + "a" * 64),
            ("artifact", "workflow_run", {"id": 9, "head_sha": WORKFLOW}),
            ("artifact", "created_at", timestamp(1001)),
            ("artifact", "expires_at", timestamp(1099)),
        ]
        for entity, field, value in variants:
            with self.subTest(entity=entity, field=field):
                policy, binding, records, body = fixture()
                records[entity][field] = value
                with tempfile.TemporaryDirectory() as root:
                    bundle = Bundle(root, binding, policy)
                    with self.assertRaises(HostedEvidenceError):
                        observe_pr_head(bundle, policy, *clients(records), **arguments(body))
                    self.assertEqual(bundle.records, [])

    def test_receipt_must_be_authenticated_fresh_complete_and_clean(self):
        variants = [
            ("at", 999),
            ("at", 1101),
            ("cleanup", "pending"),
            ("redacted", False),
            ("assertions", {"stale-write": True}),
            ("hosted_attempt", 2),
            ("workflow_sha", HEAD),
            ("kind", "merge-result"),
            ("artifacts", []),
        ]
        for field, value in variants:
            with self.subTest(field=field):
                policy, binding, records, body = fixture()
                body[field] = value
                with tempfile.TemporaryDirectory() as root:
                    bundle = Bundle(root, binding, policy)
                    with self.assertRaises(HostedEvidenceError):
                        observe_pr_head(bundle, policy, *clients(records), **arguments(body))
                    self.assertEqual(bundle.records, [])
        policy, binding, records, body = fixture()
        args = arguments(body)
        args["observer_packet"]["mac"] = "a" * 64
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(HostedEvidenceError):
                observe_pr_head(Bundle(root, binding, policy), policy, *clients(records), **args)

    def test_unavailable_changed_and_duplicate_artifacts_block_acceptance(self):
        for raw in (None, b"changed"):
            with self.subTest(raw=raw):
                policy, binding, records, body = fixture()
                with tempfile.TemporaryDirectory() as root:
                    bundle = Bundle(root, binding, policy)
                    with self.assertRaises(HostedEvidenceError):
                        observe_pr_head(
                            bundle, policy, *clients(records), **arguments(body, reader=lambda *args: raw)
                        )
                    self.assertEqual(bundle.records, [])
        policy, binding, records, body = fixture()
        body["artifacts"].append(copy.deepcopy(body["artifacts"][0]))
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(HostedEvidenceError):
                observe_pr_head(Bundle(root, binding, policy), policy, *clients(records), **arguments(body))

    def test_merge_result_is_bound_to_actual_revision_and_separate_kind(self):
        policy, binding, records, body = fixture("merge-result")
        result = verify_merge_result(
            policy, binding, *clients(records), reviewed_candidate=HEAD, **arguments(body)
        )
        self.assertEqual(result["kind"], "merge-result")
        self.assertEqual(result["binding"]["candidate"], MERGE)
        receipt = merge_receipt(
            policy,
            binding,
            *clients(records),
            reviewed_candidate=HEAD,
            verifier_key=b"v" * 32,
            **arguments(body),
        )
        self.assertEqual(
            validate_merge_receipt(receipt, binding, HEAD, result["pr"], b"v" * 32, NOW, NOW)[
                "summary_digest"
            ],
            digest(result),
        )
        records["pr"]["merge_commit_sha"] = HEAD
        with self.assertRaises(HostedEvidenceError):
            verify_merge_result(
                policy, binding, *clients(records), reviewed_candidate=HEAD, **arguments(body)
            )

    def test_pr_head_receipt_cannot_verify_a_merge_result(self):
        policy, binding, records, body = fixture()
        with self.assertRaises(HostedEvidenceError):
            verify_merge_result(
                policy, binding, *clients(records), reviewed_candidate=HEAD, **arguments(body)
            )

    def test_base_change_invalidates_head_verification(self):
        policy, binding, records, body = fixture()
        candidate, observer = clients(records)
        candidate.responses["/branches/main"] = {"commit": {"sha": MERGE}}
        with tempfile.TemporaryDirectory() as root:
            bundle = Bundle(root, binding, policy)
            with self.assertRaises(HostedEvidenceError):
                observe_pr_head(bundle, policy, candidate, observer, **arguments(body))
            self.assertEqual(bundle.records, [])


if __name__ == "__main__":
    unittest.main()
