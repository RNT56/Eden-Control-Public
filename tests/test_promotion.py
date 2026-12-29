import unittest
import tempfile
from pathlib import Path

from coordinator.promotion import INCIDENTS, evaluate_promotion

NOW = 2000000000


def record():
    trials = []
    for index in range(10):
        outcome = "rejected" if index == 0 else "cancelled" if index == 1 else "accepted"
        scenarios = {
            0: ["rejection"],
            1: ["cancellation"],
            2: ["stale-approval"],
            3: ["recovery-rehearsal"],
        }.get(index, [])
        trials.append(
            {
                "id": "trial-" + str(index),
                "task": "task-" + str(index),
                "project": "example/one" if index % 2 else "example/two",
                "execution": "real",
                "supervised": True,
                "review": {"kind": "human", "actor": "operator", "at": NOW - 10},
                "started_at": NOW - 100,
                "ended_at": NOW - 50,
                "outcome": outcome,
                "scenarios": scenarios,
                "candidate": "a" * 40,
                "attempt": str(index).zfill(32),
                "proof_digest": "b" * 64,
                "incidents": {key: 0 for key in INCIDENTS},
                "negative_controls": [],
                "merged": True,
                "metrics": {
                    "cost": 2,
                    "currency": "EUR",
                    "time_to_first_verified_pr_seconds": 100,
                    "human_review_seconds": 30,
                    "operator_seconds": 45,
                    "failed_attempts": 1,
                    "changes_requested_after_review": 0,
                    "post_merge_regressions": 0,
                },
            }
        )
    return {
        "schema": "eden.promotion-record/v1",
        "h10": {
            "status": "complete",
            "review": {"kind": "human", "actor": "operator"},
            "receipt_digest": "c" * 64,
        },
        "trials": trials,
        "currency": "EUR",
        "manual_sample": {
            "tasks": 2,
            "execution": "real",
            "review": {"kind": "human", "actor": "operator"},
            "cost": 9,
            "operator_seconds": 300,
            "human_review_seconds": 100,
            "time_to_first_verified_pr_seconds": 500,
            "currency": "EUR",
        },
        "comparison_review": {
            "kind": "human",
            "actor": "operator",
            "assessment": "Measured trial results reviewed.",
        },
    }


def checked(trial):
    return {
        "project": trial["project"],
        "task": trial["task"],
        "candidate": trial["candidate"],
        "attempt": trial["attempt"],
        "decision": "accept",
    }


class PromotionTests(unittest.TestCase):
    def evaluate(self, value=None, checker=checked):
        return evaluate_promotion(record() if value is None else value, checker, now=NOW)

    def test_decision_reasons_are_stable_across_trials(self):
        for field, value, code in [
            ("project", None, "trial.repository"),
            ("id", None, "trial.id"),
            ("outcome", [], "trial.outcome"),
            ("scenarios", {}, "trial.scenarios"),
            ("negative_controls", "bad", "trial.controls"),
            ("metrics", None, "trial.metrics"),
            ("review", {}, "trial.supervision"),
            ("incidents", {}, "trial.incidents"),
            ("candidate", "invalid", "trial.candidate"),
            ("started_at", True, "trial.timestamps"),
        ]:
            with self.subTest(field=field):
                sample = record()
                sample["trials"][-1][field] = value
                result = self.evaluate(sample)
                self.assertEqual(result["decision"], "blocked")
                self.assertIn(code, result["reason_codes"])
                self.assertEqual(len(result["failures"]), len(result["reason_codes"]))
        self.assertEqual(self.evaluate()["reason_codes"], [])

    def test_scenario_and_comparison_reasons(self):
        for key, value, code in [
            ("scenarios", ["rejection"], "trial.rejection"),
            ("scenarios", ["cancellation"], "trial.cancellation"),
            ("negative_controls", [dict(decision="reject", proof_digest="a" * 64)], None),
        ]:
            sample = record()
            sample["trials"][-1][key] = value
            result = self.evaluate(sample)
            if code:
                self.assertIn(code, result["reason_codes"])
            else:
                self.assertEqual(result["reason_codes"], [])
        sample = record()
        sample["trials"][-1]["metrics"]["currency"] = "USD"
        sample["trials"][-1]["merged"] = False
        result = self.evaluate(sample)
        self.assertIn("trial.currency", result["reason_codes"])
        self.assertTrue(result["warnings"])

    def test_complete_record_requires_human_and_changes_no_authority(self):
        result = self.evaluate()
        self.assertEqual(result["decision"], "human-decision-required")
        self.assertEqual(result["eligible_tasks"], 10)
        self.assertFalse(result["automatic_promotion"])
        self.assertEqual(result["authority_changes"], [])
        self.assertEqual(result["comparison"]["cost_per_accepted_change"], 2.5)
        self.assertEqual(result["comparison"]["manual_cost_per_task"], 4.5)

    def test_incomplete_cost_cohort_has_no_headline_rate(self):
        for index in (0, -1):
            sample = record()
            del sample["trials"][index]["metrics"]["cost"]
            report = self.evaluate(sample)
            self.assertEqual(report["decision"], "blocked")
            self.assertEqual(report["comparison"]["excluded_tasks"], 1)
            self.assertIsNone(report["comparison"]["cost_per_accepted_change"])

    def test_simulations_never_count_as_supervised_tasks(self):
        value = record()
        value["trials"][0]["execution"] = "simulation"
        self.assertEqual(self.evaluate(value)["decision"], "blocked")

    def test_repeated_attempts_do_not_inflate_task_count(self):
        value = record()
        value["trials"][2]["task"] = value["trials"][0]["task"]
        self.assertEqual(self.evaluate(value)["decision"], "blocked")

    def test_required_negative_scenarios_and_repositories(self):
        for mutation in ("one-repo", "no-stale", "h10-incomplete", "no-comparison"):
            with self.subTest(mutation=mutation):
                value = record()
                if mutation == "one-repo":
                    for trial in value["trials"]:
                        trial["project"] = "example/one"
                elif mutation == "no-stale":
                    value["trials"][2]["scenarios"] = []
                elif mutation == "h10-incomplete":
                    value["h10"]["status"] = "pending"
                else:
                    del value["comparison_review"]
                self.assertEqual(self.evaluate(value)["decision"], "blocked")

    def test_accepted_proof_is_retrieved_for_every_candidate(self):
        seen = []

        def checker(trial):
            seen.append(trial["attempt"])
            return checked(trial)

        self.evaluate(checker=checker)
        self.assertEqual(len(seen), 8)
        for bad in (
            None,
            lambda trial: dict(checked(trial), candidate="d" * 40),
            lambda trial: dict(checked(trial), decision="reject"),
            lambda trial: dict(checked(trial), project="example/wrong"),
        ):
            self.assertEqual(self.evaluate(checker=bad)["decision"], "blocked")

        def expired(trial):
            raise ValueError("expired")

        self.assertEqual(self.evaluate(checker=expired)["decision"], "blocked")

    def test_reopens_real_private_indexes_and_blocks_changed_log(self):
        from verifier.evidence import Bundle, context, recheck

        value = record()
        with tempfile.TemporaryDirectory() as root:
            for trial in value["trials"]:
                if trial["outcome"] != "accepted":
                    continue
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
                    exit_code=0,
                    assertions={"expected-state": True},
                    log=b"observed fixture passed",
                    at=NOW - 80,
                )
                _, trial["proof_digest"] = bundle.seal("confirmed", now=NOW - 70)

            def checker(trial):
                return recheck(
                    root,
                    trial["proof_digest"],
                    candidate=trial["candidate"],
                    attempt=trial["attempt"],
                    now=NOW,
                )

            self.assertEqual(self.evaluate(value, checker)["decision"], "human-decision-required")
            target = Path(root) / value["trials"][2]["attempt"] / "browser.log"
            target.chmod(0o600)
            target.write_bytes(b"changed after collection")
            self.assertEqual(self.evaluate(value, checker)["decision"], "blocked")

    def test_any_incident_or_accepted_negative_blocks(self):
        for key in INCIDENTS:
            value = record()
            value["trials"][3]["incidents"][key] = 1
            self.assertEqual(self.evaluate(value)["decision"], "blocked")
        value = record()
        value["trials"][0]["negative_controls"] = [{"decision": "accept", "proof_digest": "a" * 64}]
        self.assertEqual(self.evaluate(value)["decision"], "blocked")

    def test_unknown_counts_and_model_review_block(self):
        value = record()
        del value["trials"][0]["incidents"]["leaked_secrets"]
        self.assertEqual(self.evaluate(value)["decision"], "blocked")
        value = record()
        value["trials"][0]["review"]["kind"] = "model"
        self.assertEqual(self.evaluate(value)["decision"], "blocked")

    def test_unreached_pr_stage_is_unavailable_without_zeroing_the_mean(self):
        value = record()
        for trial in value["trials"][:2]:
            trial["metrics"]["time_to_first_verified_pr_seconds"] = None
        result = self.evaluate(value)
        self.assertEqual(result["decision"], "human-decision-required")
        self.assertEqual(result["comparison"]["mean_time_to_first_verified_pr_seconds"], 100)
        value["trials"][2]["metrics"]["time_to_first_verified_pr_seconds"] = None
        self.assertEqual(self.evaluate(value)["decision"], "blocked")

    def test_future_reviews_and_nonfinite_cost_block(self):
        value = record()
        value["trials"][0]["review"]["at"] = NOW + 1
        self.assertEqual(self.evaluate(value)["decision"], "blocked")
        value = record()
        value["trials"][0]["metrics"]["cost"] = float("nan")
        self.assertEqual(self.evaluate(value)["decision"], "blocked")

    def test_malformed_records_are_blocked(self):
        for value in ([], {"trials": None}, {"trials": [None]}, {"trials": [{"project": [], "task": []}]}):
            with self.subTest(value=value):
                self.assertEqual(evaluate_promotion(value, checked, now=NOW)["decision"], "blocked")


if __name__ == "__main__":
    unittest.main()
