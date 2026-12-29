import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from orchestration import ROLES, act, snapshot
from orchestration import rehearsal
from verifier.evidence import digest, encoded, private_write


class SupervisedFixtureTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.package = self.root / "package"
        self.package.mkdir()
        (self.package / "pilot").mkdir()
        (self.package / "policies").mkdir()
        real_root = Path(__file__).resolve().parents[1]
        for relative in ("pilot/example.patch", "policies/example.json"):
            (self.package / relative).write_bytes((real_root / relative).read_bytes())
        self.trial = self.package / ".local/trials" / ("a" * 32)
        self.trial.mkdir(parents=True, mode=0o700)
        self.now = 1000000
        self.summary = {
            "schema": "eden.pilot-summary/v1",
            "mode": "fixture-only",
            "supervised_promotion_credit": False,
            "base": rehearsal.BASE,
            "candidate": rehearsal.HEAD,
            "patch": {"digest": rehearsal.PATCH},
            "positive": {"decision": "accept", "proof": "1" * 64, "expiry": self.now + 10000},
            "negative": {"decision": "reject", "proof": "2" * 64, "expiry": self.now + 10000},
        }
        private_write(self.trial / "summary.json", encoded(self.summary))
        for name, value in (
            ("orchestration.rehearsal.PACKAGE_ROOT", self.package),
            ("orchestration.rehearsal.time.time", lambda: self.now),
        ):
            mocked = patch(name, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.operator = self.root / "operator"
        self.operator.mkdir()
        self.actor = "authenticated-operator"
        self.preset = rehearsal.proposal()
        self.assertTrue(self.preset["available"])

    def test_trial_provider_only_selects_a_valid_unexpired_binding(self):
        def choose(directory):
            self.assertEqual(directory, self.trial.parent)
            return [self.trial]

        self.assertEqual(rehearsal.proposal(trial_provider=choose, clock=lambda: self.now), self.preset)
        self.assertFalse(
            rehearsal.proposal(trial_provider=choose, clock=lambda: self.now + 10000)["available"]
        )
        self.assertFalse(rehearsal.proposal(trial_provider=lambda _: [self.operator])["available"])

    def create(self, **overrides):
        payload = {**copy.deepcopy(self.preset["create_payload"]), "actor": self.actor, **overrides}
        result = act(self.operator, payload)
        self.assertTrue(result["ok"], result)
        return result["result"]["mission_id"]

    def mission(self, mission_id):
        return next(item for item in snapshot(self.operator)["missions"] if item["id"] == mission_id)

    def approve(self, mission_id, role):
        mission = self.mission(mission_id)
        stage = next(item for item in mission["stages"] if item["role"] == role)
        result = act(
            self.operator,
            {
                "action": "approve-stage",
                "actor": self.actor,
                "mission_id": mission_id,
                "role": role,
                "expected_version": mission["version"],
                "approval_digest": stage["approval_digest"],
            },
        )
        self.assertTrue(result["ok"], result)

    def execute(self, mission_id, stage_role, **overrides):
        return rehearsal.execute(
            self.operator,
            {
                "actor": self.actor,
                "mission_id": mission_id,
                "role": stage_role,
                "expected_version": self.mission(mission_id)["version"],
                **overrides,
            },
        )

    def fake_job(self, binding, scratch, logs, previous):
        self.assertEqual(binding, self.preset["trial_binding"])
        self.assertTrue(scratch.is_dir())
        logs.append({"operation": "trusted-unit-fixture", "exit": 0})
        return {"candidate": rehearsal.HEAD, "unit_fixture": True}, {"fixture.bin": b"measured fixture"}

    def run_until(self, mission_id, target):
        for role in ROLES:
            self.approve(mission_id, role)
            with patch.dict(rehearsal.JOBS, {role: self.fake_job}):
                result = self.execute(mission_id, role)
            self.assertTrue(result["ok"], result)
            if role == target:
                return result

    def test_exact_preset_contains_reviewed_revision_and_trial_digest(self):
        template = self.preset["create_payload"]
        self.assertEqual(template["repository"], "example/sample-web")
        self.assertIn(rehearsal.HEAD, template["scope"])
        self.assertIn(rehearsal.PATCH, template["scope"])
        self.assertIn(digest((self.trial / "summary.json").read_bytes()), template["scope"])
        self.assertFalse(self.preset["automatic_approval"])
        self.assertFalse(self.preset["external_actions"])

    def test_arbitrary_missions_objectives_scopes_budgets_and_repositories_are_ineligible(self):
        for overrides in (
            {"repository": "example/portal"},
            {"objective": "Execute shell commands"},
            {"scope": "Expanded scope"},
            {"budgets": {role: {**rehearsal.BUDGET, "max_seconds": 901} for role in ROLES}},
        ):
            mission_id = self.create(**overrides)
            mission = self.mission(mission_id)
            self.assertFalse(rehearsal.eligibility(mission, self.preset))
            self.approve(mission_id, "architect")
            with patch.dict(rehearsal.JOBS, {"architect": self.fake_job}):
                self.assertFalse(self.execute(mission_id, "architect")["ok"])

    def test_execution_never_approves_a_user_stage(self):
        mission_id = self.create()
        before = snapshot(self.operator)
        with patch.dict(rehearsal.JOBS, {"architect": self.fake_job}):
            result = self.execute(mission_id, "architect")
        self.assertFalse(result["ok"])
        self.assertEqual(snapshot(self.operator), before)
        self.assertIsNone(self.mission(mission_id)["stages"][0]["approval"])

    def test_actor_version_and_extra_path_or_command_fields_fail_closed(self):
        mission_id = self.create()
        self.approve(mission_id, "architect")
        for overrides in (
            {"actor": "other-actor"},
            {"expected_version": -1},
            {"command": "touch /tmp/unsafe"},
            {"trial": "/tmp/untrusted"},
            {"role": "shell"},
        ):
            with self.subTest(overrides=overrides):
                self.assertFalse(self.execute(mission_id, "architect", **overrides)["ok"])
        self.assertEqual(self.mission(mission_id)["stages"][0]["status"], "approved")

    def test_real_architect_job_derives_policy_criteria_and_creates_hashed_artifacts(self):
        mission_id = self.create()
        self.approve(mission_id, "architect")
        result = self.execute(mission_id, "architect")
        self.assertTrue(result["ok"], result)
        job = result["result"]["result"]
        self.assertIn("message-matches", job["acceptance_criteria"])
        self.assertEqual(job["candidate"], rehearsal.HEAD)
        path = Path(result["result"]["artifact_directory"])
        index_raw = (path / "index.json").read_bytes()
        self.assertEqual(digest(index_raw), result["result"]["proof"])
        index = json.loads(index_raw)
        self.assertFalse(index["promotion_credit"])
        self.assertEqual(index["temporary_cleanup"], "confirmed")
        for name, sha in index["files"].items():
            self.assertEqual(digest((path / name).read_bytes()), sha)

    def test_four_jobs_have_separate_artifacts_and_current_approvals(self):
        mission_id = self.create()
        result = self.run_until(mission_id, "verifier")
        self.assertTrue(result["ok"])
        proofs = []
        for stage in self.mission(mission_id)["stages"]:
            self.assertEqual(stage["status"], "completed")
            self.assertEqual(stage["approval"]["actor"], self.actor)
            proofs.extend(stage["report"]["evidence"])
        self.assertEqual(len(set(proofs)), 4)

    def test_manual_prior_stage_report_cannot_replace_execution_receipt(self):
        mission_id = self.create()
        self.approve(mission_id, "architect")
        mission = self.mission(mission_id)
        started = act(
            self.operator,
            {
                "action": "start-stage",
                "actor": self.actor,
                "mission_id": mission_id,
                "role": "architect",
                "expected_version": mission["version"],
            },
        )
        self.assertTrue(started["ok"])
        mission = self.mission(mission_id)
        reported = act(
            self.operator,
            {
                "action": "record-stage",
                "actor": self.actor,
                "mission_id": mission_id,
                "role": "architect",
                "expected_version": mission["version"],
                "outcome": "completed",
                "summary": "claim",
                "evidence": ["0" * 64],
                "usage": {"cost_cents": 0, "seconds": 0, "actions": 1, "tokens": 0},
            },
        )
        self.assertTrue(reported["ok"])
        self.approve(mission_id, "implementer")
        self.assertFalse(self.execute(mission_id, "implementer")["ok"])

    def test_tampered_prior_artifact_or_unexpected_file_prevents_next_job(self):
        for case in ("changed", "extra"):
            mission_id = self.create()
            result = self.run_until(mission_id, "architect")
            path = Path(result["result"]["artifact_directory"])
            if case == "changed":
                file = path / "result.json"
                file.chmod(0o600)
                file.write_bytes(b"changed")
            else:
                private_write(path / "extra.json", b"unexpected")
            self.approve(mission_id, "implementer")
            with self.subTest(case=case):
                self.assertFalse(self.execute(mission_id, "implementer")["ok"])

    def test_changed_summary_or_expired_trial_prevents_execution(self):
        mission_id = self.create()
        self.approve(mission_id, "architect")
        summary = self.trial / "summary.json"
        summary.chmod(0o600)
        summary.write_bytes(encoded({**self.summary, "modified": True}))
        self.assertFalse(self.execute(mission_id, "architect")["ok"])
        summary.write_bytes(encoded(self.summary))
        self.now += 10000
        self.assertFalse(rehearsal.proposal()["available"])
        self.assertFalse(self.execute(mission_id, "architect")["ok"])

    def test_pause_expiry_or_emergency_stop_blocks_execution(self):
        for action in ("pause", "emergency-stop", "expire"):
            mission_id = self.create()
            self.approve(mission_id, "architect")
            if action == "pause":
                act(
                    self.operator,
                    {
                        "action": "pause",
                        "actor": self.actor,
                        "repository": "example/sample-web",
                        "role": "architect",
                    },
                )
            elif action == "emergency-stop":
                act(self.operator, {"action": action, "actor": self.actor, "reason": "test"})
            else:
                self.now += 900
            with self.subTest(action=action):
                self.assertFalse(self.execute(mission_id, "architect")["ok"])
            # Isolate the next control case without modifying prior task records.
            self.operator = self.root / ("operator-" + action)
            self.operator.mkdir()

    def test_job_failure_preserves_failure_artifact_and_failed_stage(self):
        mission_id = self.create()
        self.approve(mission_id, "architect")
        with patch.dict(
            rehearsal.JOBS, {"architect": lambda *args: (_ for _ in ()).throw(ValueError("fixed failure"))}
        ):
            result = self.execute(mission_id, "architect")
        self.assertFalse(result["ok"])
        self.assertTrue(result["failure_recorded"])
        self.assertEqual(self.mission(mission_id)["stages"][0]["status"], "failed")
        self.assertTrue((Path(result["artifact_directory"]) / "failure.json").is_file())

    def test_mid_job_stop_cannot_record_a_success(self):
        mission_id = self.create()
        self.approve(mission_id, "architect")

        def stopped(*args):
            act(self.operator, {"action": "emergency-stop", "actor": self.actor, "reason": "mid-job test"})
            return {"status": "claimed success"}, {}

        with patch.dict(rehearsal.JOBS, {"architect": stopped}):
            result = self.execute(mission_id, "architect")
        self.assertFalse(result["ok"])
        self.assertNotEqual(self.mission(mission_id)["stages"][0]["status"], "completed")

    def test_git_uses_fixed_argv_scrubbed_environment_no_shell_or_hooks(self):
        logs = []
        process = subprocess.CompletedProcess([], 0, stdout=b"fixture", stderr=b"")
        with patch("orchestration.rehearsal.subprocess.run", return_value=process) as run:
            with patch.dict("os.environ", {"GITHUB_TOKEN": "secret", "SSH_AUTH_SOCK": "/agent"}):
                output = rehearsal._git(["write-tree"], self.root, logs)
        self.assertEqual(output, b"fixture")
        argv = run.call_args.args[0]
        options = run.call_args.kwargs
        self.assertIn("core.hooksPath=" + __import__("os").devnull, argv)
        self.assertIn("protocol.allow=never", argv)
        self.assertIs(options["shell"], False)
        self.assertNotIn("GITHUB_TOKEN", options["env"])
        self.assertNotIn("SSH_AUTH_SOCK", options["env"])

    def test_unavailable_changed_policy_or_patch_makes_proposal_unavailable(self):
        patch_path = self.package / "pilot/example.patch"
        patch_path.write_bytes(b"unreviewed")
        self.assertFalse(rehearsal.proposal()["available"])

    def test_demo_requires_new_root_and_never_uses_user_database(self):
        destination = self.root / "isolated-demo"
        with patch.dict(rehearsal.JOBS, {role: self.fake_job for role in ROLES}):
            summary = rehearsal.demo(destination)
        self.assertFalse(summary["promotion_credit"])
        self.assertFalse(summary["user_database_modified"])
        self.assertFalse((self.operator / ".local").exists())
        self.assertEqual(len(summary["stages"]), 4)
        with self.assertRaises(ValueError):
            rehearsal.demo(destination)


if __name__ == "__main__":
    unittest.main()
