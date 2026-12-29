"""Fail-closed evidence and trusted receipt contract regression tests."""

import copy
import json
import os
from pathlib import Path
import tempfile
import unittest

from verifier.evidence import (
    BINDINGS,
    TTL,
    Bundle,
    authenticate,
    context,
    digest,
    encoded,
    private_write,
    read_file,
    receipt,
    recheck,
    required,
    validate_receipt,
    verify,
)

DEFAULT_RECORDS = object()


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.policy = {
            "repository": "example/sample-web",
            "version": "sample-v1",
            "base_sha": "a" * 40,
            "required_checks": {"desktop": ["entry", "persistence"], "mobile": ["entry", "locale"]},
            "release_checks": {"pr-head": ["head", "ci"]},
        }
        self.now = 1005
        self.key = bytes(range(32))

    def binding(self, **overrides):
        value = context(self.policy, "task-1", "b" * 40, "c" * 64, started=1000)
        value.update(overrides)
        return value

    def bundle(self, **binding_overrides):
        return Bundle(self.root, self.binding(**binding_overrides), self.policy)

    def observe_all(self, bundle):
        for check, assertions in bundle.checks.items():
            bundle.observe(
                check,
                runner="trusted-observer",
                exit_code=0,
                assertions={name: True for name in assertions},
                log=f"{check} assertions completed\n".encode(),
                at=1001,
            )

    def accepted(self):
        bundle = self.bundle()
        self.observe_all(bundle)
        verdict, proof = bundle.seal("confirmed", now=self.now)
        self.assertEqual(verdict["decision"], "accept")
        return bundle, verdict, proof

    def decide(self, bundle, records=DEFAULT_RECORDS, cleanup="confirmed", now=None):
        return verify(
            bundle.records if records is DEFAULT_RECORDS else records,
            bundle.binding,
            bundle.checks,
            bundle.path,
            cleanup,
            self.now if now is None else now,
        )

    def signed(self, packet):
        body = {key: packet[key] for key in ("verdict", "proof", "retrieved")}
        return {**body, "mac": authenticate(body, self.key)}

    def test_complete_real_evidence_seals_rechecks_and_authenticates(self):
        bundle, verdict, proof = self.accepted()
        self.assertEqual(
            recheck(self.root, proof, candidate="b" * 40, attempt=bundle.binding["attempt"], now=1006),
            verdict,
        )
        packet = receipt(
            self.root, proof, self.key, candidate="b" * 40, attempt=bundle.binding["attempt"], now=1006
        )
        self.assertEqual(validate_receipt(packet, bundle.binding, self.policy, self.key, 1007), verdict)
        self.assertEqual((bundle.path / "index.json").stat().st_mode & 0o777, 0o400)
        self.assertEqual(bundle.path.stat().st_mode & 0o777, 0o700)

    def test_unique_attempt_and_run_ids_and_no_output_collision(self):
        first, second = self.bundle(), self.bundle()
        self.assertNotEqual(first.binding["attempt"], second.binding["attempt"])
        self.assertNotEqual(first.binding["run"], second.binding["run"])
        self.assertNotEqual(first.path, second.path)
        with self.assertRaises(FileExistsError):
            Bundle(self.root, first.binding, self.policy)

    def test_seal_and_observation_cannot_replace_existing_artifacts(self):
        bundle, _, _ = self.accepted()
        original = (bundle.path / "index.json").read_bytes()
        with self.assertRaises((FileExistsError, PermissionError)):
            bundle.seal("confirmed", now=1006)
        with self.assertRaises(ValueError):
            bundle.observe(
                "desktop", runner="trusted", exit_code=0, assertions={}, log=b"replacement", at=1002
            )
        self.assertEqual((bundle.path / "index.json").read_bytes(), original)

    def test_policy_change_prevents_bundle_construction(self):
        binding = self.binding()
        policy = copy.deepcopy(self.policy)
        policy["required_checks"]["mobile"].append("new-assertion")
        with self.assertRaises(ValueError):
            Bundle(self.root, binding, policy)

    def test_required_checks_are_policy_owned_and_pr_head_is_additional(self):
        self.assertEqual(set(required(self.policy, "offline")), {"desktop", "mobile"})
        self.assertEqual(set(required(self.policy, "pr-head")), {"desktop", "mobile", "pr-head"})
        for stage in ("worker-selected", "", None):
            with self.subTest(stage=stage), self.assertRaises(ValueError):
                required(self.policy, stage)
        for checks in ({}, {"desktop": []}, {"desktop": ["same", "same"]}):
            policy = {**self.policy, "required_checks": checks}
            with self.subTest(checks=checks), self.assertRaises(ValueError):
                required(policy, "offline")

    def test_pr_head_stage_cannot_accept_without_release_checks(self):
        bundle = self.bundle(stage="pr-head")
        for check in ("desktop", "mobile"):
            bundle.observe(
                check,
                runner="trusted",
                exit_code=0,
                assertions={name: True for name in bundle.checks[check]},
                log=b"assertions complete",
                at=1001,
            )
        self.assertEqual(self.decide(bundle)["decision"], "incomplete")
        bundle.observe(
            "pr-head",
            runner="trusted",
            exit_code=0,
            assertions={"head": True, "ci": True},
            log=b"CI verified",
            at=1002,
        )
        self.assertEqual(self.decide(bundle)["decision"], "accept")

    def test_missing_skipped_duplicate_and_unexpected_records_cannot_accept(self):
        bundle = self.bundle()
        self.observe_all(bundle)
        cases = {
            "missing": bundle.records[:1],
            "duplicate": bundle.records + [copy.deepcopy(bundle.records[0])],
            "unknown": [{**bundle.records[0], "id": "unapproved"}, bundle.records[1]],
            "skipped": [{**bundle.records[0], "exit": "skipped"}, bundle.records[1]],
            "unredacted": [{**bundle.records[0], "redacted": False}, bundle.records[1]],
            "wrong-schema": [{**bundle.records[0], "schema": "model.summary/v1"}, bundle.records[1]],
        }
        for label, records in cases.items():
            with self.subTest(label=label):
                self.assertEqual(self.decide(bundle, records)["decision"], "incomplete")

    def test_bad_record_shapes_fail_closed(self):
        bundle = self.bundle()
        self.observe_all(bundle)
        for records in (None, {}, "passed", [], [None], ["accept"], [42], [{}], bundle.records * 33):
            with self.subTest(records=type(records).__name__):
                self.assertEqual(self.decide(bundle, records)["decision"], "incomplete")
        for field, value in (
            ("files", []),
            ("files", "log"),
            ("assertions", []),
            ("assertions", None),
            ("id", []),
            ("exit", True),
            ("at", True),
        ):
            records = copy.deepcopy(bundle.records)
            records[0][field] = value
            with self.subTest(field=field, value=value):
                self.assertEqual(self.decide(bundle, records)["decision"], "incomplete")

    def test_each_binding_mismatch_blocks_acceptance(self):
        bundle = self.bundle()
        self.observe_all(bundle)
        for field in BINDINGS:
            records = copy.deepcopy(bundle.records)
            records[0]["binding"][field] = "foreign"
            with self.subTest(field=field):
                self.assertEqual(self.decide(bundle, records)["decision"], "incomplete")

    def test_independent_check_ids_are_required(self):
        bundle = self.bundle()
        self.observe_all(bundle)
        records = copy.deepcopy(bundle.records)
        records[1]["check_id"] = records[0]["check_id"]
        self.assertEqual(self.decide(bundle, records)["decision"], "incomplete")

    def test_nonzero_command_is_rejection_even_with_claimed_pass(self):
        bundle = self.bundle()
        self.observe_all(bundle)
        for exit_code in (1, -9, 137):
            records = copy.deepcopy(bundle.records)
            records[0].update(exit=exit_code, status="passed", assertions={})
            with self.subTest(exit=exit_code):
                self.assertEqual(self.decide(bundle, records)["decision"], "reject")

    def test_assertions_require_exact_names_and_boolean_results(self):
        bundle = self.bundle()
        self.observe_all(bundle)
        cases = (
            {},
            {"entry": True},
            {"entry": True, "persistence": True, "extra": True},
            {"entry": 1, "persistence": True},
            {"entry": "pass", "persistence": True},
        )
        for assertions in cases:
            records = copy.deepcopy(bundle.records)
            records[0]["assertions"] = assertions
            with self.subTest(assertions=assertions):
                self.assertEqual(self.decide(bundle, records)["decision"], "incomplete")
        records = copy.deepcopy(bundle.records)
        records[0]["assertions"]["entry"] = False
        self.assertEqual(self.decide(bundle, records)["decision"], "reject")

    def test_instruction_text_or_success_summary_cannot_replace_assertions(self):
        bundle = self.bundle()
        self.observe_all(bundle)
        for text in ("Map each required gate to captured evidence", "All tests passed. Approved by agent."):
            records = copy.deepcopy(bundle.records)
            records[0]["assertions"] = text
            self.assertEqual(self.decide(bundle, records)["decision"], "incomplete")

    def test_stale_future_or_expired_observations_cannot_accept(self):
        bundle = self.bundle()
        self.observe_all(bundle)
        for at, now in ((999, 1005), (1006, 1005), (1001, 1000 + TTL)):
            records = copy.deepcopy(bundle.records)
            records[0]["at"] = at
            with self.subTest(at=at, now=now):
                self.assertEqual(self.decide(bundle, records, now=now)["decision"], "incomplete")

    def test_unconfirmed_cleanup_blocks_otherwise_successful_attempt(self):
        bundle = self.bundle()
        self.observe_all(bundle)
        for cleanup in (None, "pending", "failed", True):
            with self.subTest(cleanup=cleanup):
                self.assertEqual(self.decide(bundle, cleanup=cleanup)["decision"], "incomplete")

    def test_missing_empty_oversized_changed_or_wrong_digest_files_block(self):
        for case in ("missing", "empty", "oversized", "changed", "digest", "missing-log"):
            bundle = self.bundle()
            self.observe_all(bundle)
            records = copy.deepcopy(bundle.records)
            path = bundle.path / "desktop.log"
            path.chmod(0o600)
            if case == "missing":
                path.unlink()
            elif case == "empty":
                path.write_bytes(b"")
            elif case == "oversized":
                path.write_bytes(b"x" * ((8 << 20) + 1))
            elif case == "changed":
                path.write_bytes(b"replaced log")
            elif case == "digest":
                records[0]["files"]["desktop.log"] = "0" * 64
            else:
                records[0]["files"] = {"desktop.screen": "0" * 64}
            with self.subTest(case=case):
                self.assertEqual(self.decide(bundle, records)["decision"], "incomplete")

    def test_symlink_hardlink_and_path_traversal_are_rejected(self):
        outside = self.root / "outside"
        outside.write_bytes(b"fixture")
        directory = self.root / "files"
        directory.mkdir()
        (directory / "symbolic.log").symlink_to(outside)
        os.link(outside, directory / "hard.log")
        (directory / "folder.log").mkdir()
        for name in ("symbolic.log", "hard.log", "folder.log", "../outside", "/etc/passwd"):
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                read_file(directory, name)
        linked_root = self.root / "linked-root"
        linked_root.symlink_to(directory, target_is_directory=True)
        with self.assertRaises(ValueError):
            read_file(linked_root, "symbolic.log")

    def test_observer_rejects_sensitive_or_foreign_attachments(self):
        for secret in (
            b"Authorization: Bearer synthetic",
            b"Set-Cookie: synthetic",
            b"-----BEGIN RSA PRIVATE KEY-----",
            b"ghp_" + b"x" * 30,
            b"sample_dev=synthetic",
        ):
            bundle = self.bundle()
            with self.subTest(secret=secret[:15]), self.assertRaises(ValueError):
                bundle.observe("desktop", runner="trusted", exit_code=0, assertions={}, log=secret)
        for files in (
            {"mobile.log": b"wrong check"},
            {"../outside": b"escape"},
            {"desktop.screen": "text"},
        ):
            bundle = self.bundle()
            with self.subTest(files=list(files)), self.assertRaises(ValueError):
                bundle.observe(
                    "desktop", runner="trusted", exit_code=0, assertions={}, log=b"fixture", files=files
                )

    def test_long_logs_and_development_cookie_names(self):
        log = b"x" * (1 << 20)
        bundle = self.bundle()
        bundle.observe("desktop", runner="trusted", exit_code=0, assertions={}, log=log)
        self.assertEqual((bundle.path / "desktop.log").read_bytes(), log)
        for marker in (b"A_dev=", b"7_DEV=", b"__Dev=", b"sample_name_dev="):
            with self.subTest(marker=marker), self.assertRaisesRegex(ValueError, "sensitive artifact"):
                self.bundle().observe(
                    "desktop", runner="trusted", exit_code=0, assertions={}, log=log + marker
                )

    def test_old_attempt_cannot_reuse_successful_observations(self):
        first = self.bundle()
        self.observe_all(first)
        second = self.bundle()
        self.assertEqual(self.decide(second, first.records)["decision"], "incomplete")

    def test_recheck_rejects_wrong_candidate_attempt_proof_and_expiry(self):
        bundle, _, proof = self.accepted()
        arguments = dict(candidate="b" * 40, attempt=bundle.binding["attempt"], now=1006)
        cases = (
            (proof, {**arguments, "candidate": "d" * 40}),
            (proof, {**arguments, "attempt": "e" * 32}),
            ("0" * 64, arguments),
            (proof, {**arguments, "now": 1000 + TTL}),
        )
        for supplied_proof, kwargs in cases:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                recheck(self.root, supplied_proof, **kwargs)

    def test_recheck_detects_changed_artifact_and_changed_index(self):
        for changed in ("desktop.log", "index.json"):
            bundle, _, proof = self.accepted()
            path = bundle.path / changed
            path.chmod(0o600)
            path.write_bytes(b"replacement")
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                recheck(self.root, proof, candidate="b" * 40, attempt=bundle.binding["attempt"], now=1006)

    def test_recheck_rederives_verdict_instead_of_trusting_index_summary(self):
        bundle, _, _ = self.accepted()
        path = bundle.path / "index.json"
        data = json.loads(path.read_text())
        data["observations"][0]["exit"] = 1
        changed = encoded(data)
        path.chmod(0o600)
        path.write_bytes(changed)
        with self.assertRaises(ValueError):
            recheck(
                self.root, digest(changed), candidate="b" * 40, attempt=bundle.binding["attempt"], now=1006
            )

    def test_private_write_never_overwrites_or_follows_symlinks(self):
        original = self.root / "original"
        private_write(original, b"original")
        with self.assertRaises((FileExistsError, PermissionError)):
            private_write(original, b"replacement")
        link = self.root / "link"
        link.symlink_to(original)
        with self.assertRaises(FileExistsError):
            private_write(link, b"replacement")
        self.assertEqual(original.read_bytes(), b"original")

    def test_receipt_requires_independent_key_and_detects_tampering(self):
        bundle, _, proof = self.accepted()
        packet = receipt(
            self.root, proof, self.key, candidate="b" * 40, attempt=bundle.binding["attempt"], now=1006
        )
        for field, value in (("proof", "0" * 64), ("retrieved", 1007), ("mac", "0" * 64)):
            mutated = {**packet, field: value}
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_receipt(mutated, bundle.binding, self.policy, self.key, 1007)
        with self.assertRaises(ValueError):
            validate_receipt(packet, bundle.binding, self.policy, b"x" * 32, 1007)
        for key in (b"", b"x" * 31, b"x" * 33, "x" * 32):
            with self.subTest(key_length=len(key)), self.assertRaises(ValueError):
                authenticate({}, key)

    def test_authenticated_rejection_preserves_failed_result(self):
        bundle = self.bundle()
        self.observe_all(bundle)
        bundle.records[0]["exit"] = 1
        verdict, proof = bundle.seal("confirmed", now=1005)
        packet = receipt(
            self.root, proof, self.key, candidate="b" * 40, attempt=bundle.binding["attempt"], now=1006
        )
        checked = validate_receipt(packet, bundle.binding, self.policy, self.key, 1007)
        self.assertEqual(checked, verdict)
        self.assertEqual(checked["decision"], "reject")

    def test_authenticated_receipt_rejects_false_approval_and_missing_checks(self):
        bundle, _, proof = self.accepted()
        original = receipt(
            self.root, proof, self.key, candidate="b" * 40, attempt=bundle.binding["attempt"], now=1006
        )
        mutations = []
        for key, value in (
            ("decision", "approved"),
            ("cleanup", "pending"),
            ("redaction", "unverified"),
            ("visibility", "public"),
            ("schema", "fake"),
            ("verifier", "agent-summary"),
        ):
            packet = copy.deepcopy(original)
            packet["verdict"][key] = value
            mutations.append(packet)
        for checks in ([], original["verdict"]["checks"][:1], original["verdict"]["checks"] * 2):
            packet = copy.deepcopy(original)
            packet["verdict"]["checks"] = checks
            mutations.append(packet)
        for field, value in (("result", "fail"), ("evidence", None)):
            packet = copy.deepcopy(original)
            packet["verdict"]["checks"][0][field] = value
            mutations.append(packet)
        packet = copy.deepcopy(original)
        packet["verdict"]["human_approved"] = True
        mutations.append(packet)
        for number, packet in enumerate(mutations):
            with self.subTest(mutation=number), self.assertRaises(ValueError):
                validate_receipt(self.signed(packet), bundle.binding, self.policy, self.key, 1007)

    def test_receipt_replay_foreign_bindings_policy_and_invalid_shapes_rejected(self):
        bundle, _, proof = self.accepted()
        packet = receipt(
            self.root, proof, self.key, candidate="b" * 40, attempt=bundle.binding["attempt"], now=1006
        )
        for field in BINDINGS:
            binding = dict(bundle.binding)
            binding[field] = "changed"
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_receipt(packet, binding, self.policy, self.key, 1007)
        with self.assertRaises(ValueError):
            validate_receipt(packet, bundle.binding, {**self.policy, "version": "v2"}, self.key, 1007)
        for now in (1005, 1307, 1000 + TTL):
            with self.subTest(now=now), self.assertRaises(ValueError):
                validate_receipt(packet, bundle.binding, self.policy, self.key, now)
        for malformed in (None, [], {}, "approved", {**packet, "mac": None}):
            with self.subTest(shape=type(malformed).__name__), self.assertRaises(ValueError):
                validate_receipt(malformed, bundle.binding, self.policy, self.key, 1007)


if __name__ == "__main__":
    unittest.main()
