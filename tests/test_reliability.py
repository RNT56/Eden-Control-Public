import json
from pathlib import Path
import tempfile
import unittest

from coordinator.reliability import EVIDENCE, REGISTER, summary
from tests.test_promotion import NOW, record
from verifier.evidence import Bundle, context


def proof(root, trial, *, accepted=True):
    policy = {
        "repository": trial["project"],
        "version": "policy-v1",
        "base_sha": "d" * 40,
        "required_checks": {"browser": ["expected-state"]},
        "release_checks": {},
    }
    binding = context(
        policy,
        trial["task"],
        trial["candidate"],
        "e" * 64,
        attempt=trial["attempt"],
        started=NOW - 90,
    )
    bundle = Bundle(root, binding, policy)
    bundle.observe(
        "browser",
        runner="trusted-test",
        exit_code=0 if accepted else 1,
        assertions={"expected-state": accepted},
        log=b"observed synthetic fixture",
        at=NOW - 80,
    )
    verdict, digest = bundle.seal("confirmed", now=NOW - 70)
    return verdict, digest


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def register(self, value=None):
        value = record() if value is None else value
        path = self.root / REGISTER
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        path.write_text(json.dumps(value))
        path.chmod(0o600)
        return value

    def complete(self):
        value = record()
        for trial in value["trials"]:
            if trial["outcome"] == "accepted":
                _, trial["proof_digest"] = proof(self.root / EVIDENCE, trial)
        self.register(value)
        return value

    def pilot(self):
        directory = self.root / ".local/trials" / ("f" * 32)
        directory.mkdir(parents=True)
        trial = record()["trials"][2]
        trial["attempt"] = "1" * 32
        good, good_digest = proof(directory, trial)
        trial["attempt"] = "2" * 32
        bad, bad_digest = proof(directory, trial, accepted=False)
        data = {
            "schema": "eden.pilot-summary/v1",
            "mode": "fixture-only",
            "supervised_promotion_credit": False,
            "candidate": trial["candidate"],
        }
        for label, verdict, digest in (("positive", good, good_digest), ("negative", bad, bad_digest)):
            data[label] = {key: verdict[key] for key in ("task", "attempt", "decision", "cleanup")}
            data[label]["proof"] = digest
        (directory / "summary.json").write_text(json.dumps(data))
        return directory

    def test_missing_register_is_blocked_without_creating_files(self):
        report = summary(self.root, now=NOW)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(report["register"]["status"], "missing")
        self.assertEqual(report["qualification"]["eligible_tasks"], 0)
        self.assertEqual(report["qualification"]["decision"], "blocked")
        self.assertEqual(report["pilot"]["recorded_trials"], 0)
        self.assertFalse(report["automatic_promotion"])
        self.assertEqual(report["authority_changes"], [])

    def test_complete_real_register_rechecks_proofs_and_redacts_human_identity(self):
        self.complete()
        report = summary(self.root, now=NOW)
        self.assertEqual(report["register"]["status"], "loaded")
        self.assertEqual(report["qualification"]["registered_trials"], 10)
        self.assertEqual(report["qualification"]["eligible_tasks"], 10)
        self.assertEqual(len(report["qualification"]["repositories"]), 2)
        self.assertEqual(report["qualification"]["missing_scenarios"], [])
        self.assertEqual(report["qualification"]["decision"], "human-decision-required")
        self.assertNotIn('"actor"', json.dumps(report))
        self.assertNotIn('"assessment"', json.dumps(report))

    def test_expired_or_changed_evidence_reduces_live_progress(self):
        value = self.complete()
        expired = summary(self.root, now=NOW + 8 * 86400)
        self.assertEqual(expired["qualification"]["eligible_tasks"], 2)
        trial = value["trials"][2]
        log = self.root / EVIDENCE / trial["attempt"] / "browser.log"
        log.chmod(0o600)
        log.write_bytes(b"changed")
        report = summary(self.root, now=NOW)
        self.assertEqual(report["qualification"]["registered_trials"], 10)
        self.assertEqual(report["qualification"]["eligible_tasks"], 9)
        self.assertEqual(report["qualification"]["decision"], "blocked")

    def test_fixture_pilot_is_counted_separately_and_never_qualified(self):
        directory = self.pilot()
        report = summary(self.root, now=NOW)
        self.assertEqual(
            report["pilot"],
            {
                "recorded_trials": 1,
                "valid_proof_trials": 1,
                "invalid_trials": 0,
                "qualification_credit": 0,
            },
        )
        self.assertEqual(report["qualification"]["eligible_tasks"], 0)
        self.assertEqual(summary(self.root, now=NOW + 8 * 86400)["pilot"]["valid_proof_trials"], 0)
        (directory / "summary.json").write_text("{}")
        self.assertEqual(summary(self.root, now=NOW)["pilot"]["invalid_trials"], 1)

    def test_duplicate_task_or_fixture_entry_does_not_inflate_progress(self):
        value = self.complete()
        value["trials"].append(dict(value["trials"][2], id="additional-attempt"))
        self.register(value)
        self.assertEqual(summary(self.root, now=NOW)["qualification"]["eligible_tasks"], 10)
        self.assertEqual(summary(self.root, now=NOW)["qualification"]["decision"], "blocked")
        self.pilot()
        import shutil

        shutil.copytree(
            self.root / ".local/trials" / ("f" * 32),
            self.root / ".local/trials" / ("e" * 32),
        )
        pilots = summary(self.root, now=NOW)["pilot"]
        self.assertEqual(pilots["recorded_trials"], 2)
        self.assertEqual(pilots["valid_proof_trials"], 1)
        self.assertEqual(pilots["invalid_trials"], 1)

    def test_private_permissions_and_malformed_inputs_fail_closed(self):
        self.register()
        path = self.root / REGISTER
        path.chmod(0o644)
        self.assertEqual(summary(self.root, now=NOW)["register"]["status"], "invalid")
        path.chmod(0o600)
        for raw in ("[]", '{"trials": NaN}', '{"trials": [], "trials": []}', "{"):
            path.write_text(raw)
            with self.subTest(raw=raw):
                report = summary(self.root, now=NOW)
                self.assertEqual(report["register"]["status"], "invalid")
                self.assertEqual(report["qualification"]["decision"], "blocked")

    def test_register_and_evidence_symlinks_are_rejected(self):
        value = self.complete()
        path = self.root / REGISTER
        actual = self.root / "operator.json"
        path.rename(actual)
        path.symlink_to(actual)
        self.assertEqual(summary(self.root, now=NOW)["register"]["status"], "invalid")
        path.unlink()
        actual.rename(path)
        evidence = self.root / EVIDENCE
        moved = self.root / "outside-evidence"
        evidence.rename(moved)
        evidence.symlink_to(moved, target_is_directory=True)
        report = summary(self.root, now=NOW)
        self.assertEqual(report["qualification"]["eligible_tasks"], 2)
        self.assertEqual(report["qualification"]["decision"], "blocked")
        self.assertEqual(value["trials"][2]["outcome"], "accepted")

    def test_worker_selected_evidence_paths_are_ignored(self):
        value = self.complete()
        value["evidence_root"] = "/untrusted/path"
        for trial in value["trials"]:
            trial["evidence_root"] = "/untrusted/path"
        self.register(value)
        before = {str(path): path.stat().st_mtime_ns for path in self.root.rglob("*") if path.is_file()}
        self.assertEqual(summary(self.root, now=NOW)["qualification"]["eligible_tasks"], 10)
        after = {str(path): path.stat().st_mtime_ns for path in self.root.rglob("*") if path.is_file()}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
