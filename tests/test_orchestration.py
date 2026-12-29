from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from orchestration import BUDGET, ROLES, act, snapshot


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        from tests.connections import install

        install(self)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.now = 1000
        self.clock = patch("orchestration.time.time", side_effect=lambda: self.now)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def action(self, action, **payload):
        return act(self.root, {"action": action, "actor": "operator", **payload})

    def create(self, repository="example/sample-web", **kwargs):
        result = self.action(
            "create-mission",
            repository=repository,
            objective="Prove a sample message matches",
            **kwargs,
        )
        self.assertTrue(result["ok"], result)
        return result["result"]["mission_id"]

    def mission(self, mission_id):
        return next(item for item in snapshot(self.root)["missions"] if item["id"] == mission_id)

    def stage(self, mission_id, role):
        return next(item for item in self.mission(mission_id)["stages"] if item["role"] == role)

    def stage_action(self, action, mission_id, role, **kwargs):
        return self.action(
            action,
            mission_id=mission_id,
            role=role,
            expected_version=self.mission(mission_id)["version"],
            **kwargs,
        )

    def approve(self, mission_id, role):
        return self.stage_action(
            "approve-stage",
            mission_id,
            role,
            approval_digest=self.stage(mission_id, role)["approval_digest"],
        )

    def complete(self, mission_id, role):
        self.assertTrue(self.approve(mission_id, role)["ok"])
        self.assertTrue(self.stage_action("start-stage", mission_id, role)["ok"])
        result = self.stage_action(
            "record-stage",
            mission_id,
            role,
            outcome="completed",
            summary="Operator reviewed synthetic work",
            evidence=["a" * 64],
            usage={"cost_cents": 0, "seconds": 0, "actions": 1, "tokens": 0},
        )
        self.assertTrue(result["ok"], result)

    def test_storage_roundtrip_preserves_history_approvals_and_exact_digests(self):
        import orchestration as control

        mission = self.create()
        self.approve(mission, "architect")
        self.action("propose-lesson", kind="memory", repository="example/sample-web", text="Café")
        before = snapshot(self.root)
        db = control._connection(self.root, True)
        self.addCleanup(db.close)
        for legacy in (True, False):
            db.execute("BEGIN IMMEDIATE")
            control.storage.migrate(db, legacy=legacy)
            db.commit()
            self.assertEqual(snapshot(self.root), before)
            self.assertEqual(control.control_summary(self.root)["mission_count"], 1)
        old = control._digest(control.storage.read(db))
        out = self.action("pause", role="*", repository="*")
        event = out["snapshot"]["events"][0]
        self.assertEqual(event["before"], old)
        self.assertEqual(event["after"], control._digest(control.storage.read(db)))
        db.execute("BEGIN IMMEDIATE")
        control.storage.migrate(db, legacy=True)
        db.rollback()
        self.assertEqual(snapshot(self.root), out["snapshot"])

    def test_generated_transitions_match_independent_model_and_exact_event_chain(self):
        import random
        import orchestration as control

        generator = random.Random(39112)
        expected = control._empty()
        ids = iter(f"{i:032x}" for i in range(500))
        for step in range(160):
            name = generator.choice(("pause", "resume", "emergency-stop", "reset-emergency-stop", "other"))
            version = expected["version"] - generator.randrange(2)
            role = generator.choice(("*", *ROLES, "invalid"))
            repo = generator.choice(("*", "a/b"))
            cmd = dict(
                action=name,
                actor="fixture",
                reason="test",
                repository=repo,
                role=role,
                controls_version=version,
            )
            before = control._digest(expected)
            current = expected["controls"]
            valid = name != "other"
            if name in ("resume", "reset-emergency-stop"):
                valid &= version == current["version"]
            if name in ("pause", "resume"):
                valid &= role != "invalid"
            if valid:
                expected["version"] += 1
                current["version"] += 1
                if name in ("pause", "resume"):
                    current["pauses"] = [
                        p for p in current["pauses"] if (p["role"], p["repository"]) != (role, repo)
                    ]
                    if name == "pause":
                        current["pauses"].append(dict(role=role, repository=repo, actor="fixture", at=step))
                else:
                    current.update(
                        emergency_stop=name == "emergency-stop", reason="test", actor="fixture", at=step
                    )
            result = act(self.root, cmd, clock=lambda: step, identifier=ids.__next__)
            self.assertEqual(result["ok"], valid, cmd)
            if valid:
                event = result["snapshot"]["events"][0]
                self.assertEqual((event["before"], event["after"]), (before, control._digest(expected)))
                self.assertEqual(event["id"], f"{expected['version'] - 1:032x}")
            view = snapshot(self.root)
            self.assertEqual(view["controls"], current)
            self.assertEqual(view["version"], expected["version"])
            self.assertEqual(len(view["events"]), min(100, expected["version"]))

    def test_control_history_reuse_invalidation_and_rollback(self):
        import orchestration as control

        self.create()
        db = control._connection(self.root, True)
        self.addCleanup(db.close)

        def pause():
            before = control._digest(control.storage.read(db))
            response = self.action("pause", role="*", repository="*")
            event = response["snapshot"]["events"][0]
            self.assertEqual(event["before"], before)
            self.assertEqual(event["after"], control._digest(control.storage.read(db)))

        pause()
        queries = []
        db.set_trace_callback(queries.append)
        db.execute("BEGIN IMMEDIATE")
        control.storage.control_change(db, lambda state: {})
        db.rollback()
        self.assertFalse(any("group_concat" in sql for sql in queries))
        pause()
        self.action("propose-lesson", kind="memory", repository="a/b", text="Café")
        pause()
        db.execute("UPDATE records SET body=replace(body,'Caf','Decaf') WHERE section='lessons'")
        pause()
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM records")
        control.storage.control_change(db, lambda state: {})
        db.rollback()
        pause()
        db.execute("DELETE FROM records WHERE section='missions'")
        pause()
        db.execute("DROP TRIGGER history_delete")
        db.execute("DELETE FROM records")
        pause()
        with (
            patch.object(control.storage, "_CACHE_BYTES", 0),
            patch.object(control.storage, "_cache", None),
        ):
            pause()
            self.assertIsNone(control.storage._cache)
        with self.assertRaises(ValueError):
            control.storage.control_change(db, lambda state: {})

    def test_first_writers_share_one_atomic_initialization(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        import orchestration as control

        def access(index):
            start.wait()
            if index < 2:
                return control.control_summary(root)["controls"]["version"]
            return act(
                root,
                dict(action="pause", actor="operator", repository="*", role="*"),
                include_snapshot=False,
            )

        with ThreadPoolExecutor(max_workers=10) as pool:
            for index in range(4):
                root = self.root / str(index)
                root.mkdir()
                start = Barrier(10, timeout=10)
                results = list(pool.map(access, range(10)))
                for version in results[:2]:
                    self.assertIn(version, range(9))
                for result in results[2:]:
                    self.assertTrue(result["ok"], result)
                view = snapshot(root)
                self.assertEqual(len(view["events"]), 8)
                self.assertEqual(view["controls"]["version"], 8)

    def test_multiple_writers_commit_one_continuous_history(self):
        import orchestration as control
        from concurrent.futures import ThreadPoolExecutor

        self.create()

        def issue(i):
            payload = dict(actor="operator", repository="a/b", role="*", action="pause")
            if i % 4 == 0:
                payload.update(action="propose-lesson", kind="memory", text=f"note {i}")
            return act(self.root, payload, include_snapshot=False)

        with ThreadPoolExecutor(max_workers=5) as pool:
            for result in pool.map(issue, range(32)):
                self.assertTrue(result["ok"], result)
        events = snapshot(self.root)["events"]
        self.assertEqual(len(events), 33)
        for last, prior in zip(events, events[1:]):
            self.assertEqual(last["before"], prior["after"])
        with closing(control._connection(self.root, False)) as db:
            self.assertEqual(events[0]["after"], control._digest(control.storage.read(db)))

    def test_rejected_commands_preserve_versions_and_history(self):
        repository = "example/sample-web"
        create = dict(repository=repository, objective="Review")
        for invalid in [dict(expires_at=self.now), dict(budgets={"unknown": BUDGET})]:
            self.assertFalse(self.action("create-mission", **create, **invalid)["ok"])
        self.assertEqual(snapshot(self.root)["version"], 0)

        link = dict(source="shop", target="sample")
        self.assertFalse(self.action("remove-dependency", version=0, **link)["ok"])
        self.assertTrue(self.action("add-dependency", version=0, **link)["ok"])
        self.assertFalse(self.action("add-dependency", version=1, **link)["ok"])

        proposal = dict(repository=repository, text="Check dependencies")
        self.assertFalse(self.action("propose-lesson", kind="other", **proposal)["ok"])
        result = self.action("propose-lesson", kind="memory", **proposal)
        lesson = result["result"]["lesson_id"]
        self.assertFalse(self.action("review-lesson", lesson_id=lesson, decision="defer")["ok"])
        self.assertTrue(self.action("review-lesson", lesson_id=lesson, decision="reject")["ok"])
        self.assertEqual(snapshot(self.root)["version"], 3)
        mission = self.create()
        self.assertTrue(self.approve(mission, "architect")["ok"])
        self.assertTrue(self.stage_action("start-stage", mission, "architect")["ok"])
        report = dict(
            outcome="completed",
            summary="reviewed",
            usage=dict(actions=1, cost_cents=0, tokens=0, seconds=1),
        )
        before = snapshot(self.root)
        for change in (dict(outcome="other"), dict(evidence=["invalid"])):
            self.assertFalse(
                self.stage_action("record-stage", mission, "architect", **(report | change))["ok"]
            )
        self.assertFalse(self.approve(mission, "architect")["ok"])
        self.assertEqual(snapshot(self.root), before)
        self.assertTrue(self.stage_action("record-stage", mission, "architect", **report)["ok"])
        self.assertFalse(self.stage_action("set-scope", mission, "architect", scope="changed")["ok"])
        self.assertEqual(snapshot(self.root)["version"], 7)

    def test_invalid_storage_never_advances_controls(self):
        import orchestration as control

        self.create()
        with closing(control._connection(self.root, True)) as db:
            with self.assertRaises(ValueError):
                control.storage.migrate(db)
            db.execute("PRAGMA user_version=9")
            self.assertFalse(self.action("pause", role="*", repository="*")["ok"])
            db.execute("PRAGMA user_version=2")
            db.execute("UPDATE state SET body='[]'")
            self.assertFalse(self.action("pause", role="*", repository="*")["ok"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)

    def test_empty_snapshot_is_read_only_and_capabilities_are_candid(self):
        view = snapshot(self.root)
        self.assertEqual(view["missions"], [])
        self.assertFalse((self.root / ".local").exists())
        self.assertFalse(view["capabilities"]["automatic_execution"])
        self.assertFalse(view["capabilities"]["production_actions"])
        self.assertEqual(view["capabilities"]["worker"]["qualification"], "unqualified")

    def test_objective_proposes_four_roles_with_explicit_budgets(self):
        mission_id = self.create()
        mission = self.mission(mission_id)
        self.assertEqual([stage["role"] for stage in mission["stages"]], list(ROLES))
        for stage in mission["stages"]:
            self.assertEqual(stage["status"], "proposed")
            self.assertEqual(stage["budget"], BUDGET)
            self.assertIsNone(stage["approval"])
        database = self.root / ".local/orchestration.sqlite3"
        self.assertEqual(database.stat().st_mode & 0o777, 0o600)

    def test_each_stage_requires_its_own_current_operator_approval(self):
        mission_id = self.create()
        self.assertFalse(self.stage_action("start-stage", mission_id, "architect")["ok"])
        self.assertTrue(self.approve(mission_id, "architect")["ok"])
        self.assertFalse(self.stage_action("start-stage", mission_id, "implementer")["ok"])
        self.assertTrue(self.stage_action("start-stage", mission_id, "architect")["ok"])
        self.assertEqual(self.stage(mission_id, "architect")["effective_status"], "in-progress")

    def test_future_role_waits_for_completed_prerequisites(self):
        mission_id = self.create()
        self.assertTrue(self.approve(mission_id, "reviewer")["ok"])
        self.assertEqual(self.stage(mission_id, "reviewer")["effective_status"], "waiting")
        self.assertFalse(self.stage_action("start-stage", mission_id, "reviewer")["ok"])
        self.complete(mission_id, "architect")
        self.complete(mission_id, "implementer")
        self.assertEqual(self.stage(mission_id, "reviewer")["effective_status"], "approved")

    def test_scope_and_budget_changes_revoke_outstanding_approvals(self):
        mission_id = self.create()
        self.assertTrue(self.approve(mission_id, "architect")["ok"])
        previous = self.stage(mission_id, "architect")["approval_digest"]
        changed = self.stage_action(
            "set-budget", mission_id, "architect", budget={**BUDGET, "max_seconds": 1800}
        )
        self.assertTrue(changed["ok"])
        self.assertEqual(self.stage(mission_id, "architect")["status"], "proposed")
        self.assertNotEqual(self.stage(mission_id, "architect")["approval_digest"], previous)
        self.assertFalse(
            self.stage_action("approve-stage", mission_id, "architect", approval_digest=previous)["ok"]
        )
        self.assertTrue(self.approve(mission_id, "architect")["ok"])
        changed = self.stage_action(
            "set-scope", mission_id, "architect", scope="Inspect only synthetic fixtures"
        )
        self.assertTrue(changed["ok"])
        self.assertEqual(self.stage(mission_id, "architect")["status"], "proposed")

    def test_stale_mission_versions_are_rejected_without_state_change(self):
        mission_id = self.create()
        version = self.mission(mission_id)["version"]
        self.approve(mission_id, "architect")
        before = snapshot(self.root)
        result = self.action(
            "set-budget", mission_id=mission_id, role="architect", expected_version=version, budget=BUDGET
        )
        self.assertFalse(result["ok"])
        self.assertEqual(snapshot(self.root), before)

    def test_role_expiry_and_mission_expiry_prevent_start_or_completion(self):
        mission_id = self.create(expires_at=1100)
        self.approve(mission_id, "architect")
        self.now = 1100
        self.assertEqual(self.stage(mission_id, "architect")["effective_status"], "expired")
        self.assertFalse(self.stage_action("start-stage", mission_id, "architect")["ok"])
        other = self.create(expires_at=5000)
        self.approve(other, "architect")
        self.stage_action("start-stage", other, "architect")
        self.now += BUDGET["max_seconds"]
        self.assertFalse(
            self.stage_action(
                "record-stage",
                other,
                "architect",
                outcome="completed",
                summary="late",
                usage={"cost_cents": 0, "seconds": 900, "actions": 1, "tokens": 0},
            )["ok"]
        )

    def test_repository_role_pause_is_scoped_and_resume_is_versioned(self):
        first = self.create()
        second = self.create(repository="example/portal")
        self.approve(first, "architect")
        self.approve(second, "architect")
        paused = self.action("pause", repository="example/sample-web", role="architect")
        self.assertTrue(paused["ok"])
        self.assertEqual(self.stage(first, "architect")["effective_status"], "paused")
        self.assertEqual(self.stage(second, "architect")["effective_status"], "approved")
        self.assertFalse(
            self.action("resume", repository="example/sample-web", role="architect", controls_version=-1)[
                "ok"
            ]
        )
        version = snapshot(self.root)["controls"]["version"]
        self.assertTrue(
            self.action(
                "resume", repository="example/sample-web", role="architect", controls_version=version
            )["ok"]
        )
        self.assertEqual(self.stage(first, "architect")["effective_status"], "approved")

    def test_emergency_stop_revokes_and_reset_does_not_restore_approval(self):
        mission_id = self.create()
        self.approve(mission_id, "architect")
        self.assertTrue(self.action("emergency-stop", reason="Operator rehearsal")["ok"])
        self.assertEqual(self.stage(mission_id, "architect")["effective_status"], "emergency-stopped")
        self.assertFalse(self.approve(mission_id, "architect")["ok"])
        version = snapshot(self.root)["controls"]["version"]
        self.assertTrue(
            self.action("reset-emergency-stop", reason="Rehearsal complete", controls_version=version)["ok"]
        )
        self.assertEqual(self.stage(mission_id, "architect")["effective_status"], "proposed")
        self.assertFalse(self.stage_action("start-stage", mission_id, "architect")["ok"])

    def test_dry_run_has_impact_permission_cost_recovery_and_does_not_write(self):
        mission_id = self.create()
        before = snapshot(self.root)
        database = self.root / ".local/orchestration.sqlite3"
        raw = database.read_bytes()
        result = act(self.root, {"action": "dry-run", "mission_id": mission_id, "role": "implementer"})
        self.assertTrue(result["ok"])
        for key in ("impact", "permissions", "estimated_cost_cents", "recovery", "worker"):
            self.assertIn(key, result["result"])
        self.assertEqual(result["result"]["external_permissions"], [])
        self.assertEqual(database.read_bytes(), raw)
        self.assertEqual(snapshot(self.root), before)

    def test_reviewed_lessons_are_per_repository_and_revoke_affected_approvals(self):
        first = self.create()
        second = self.create(repository="example/portal")
        self.approve(first, "architect")
        self.approve(second, "architect")
        lesson = self.action(
            "propose-lesson",
            repository="example/sample-web",
            kind="policy",
            text="Require a persistence check after synthetic writes",
        )
        self.assertTrue(lesson["ok"])
        self.assertEqual(self.mission(first)["reviewed_lessons"], [])
        self.assertEqual(self.stage(first, "architect")["status"], "approved")
        reviewed = self.action("review-lesson", lesson_id=lesson["result"]["lesson_id"], decision="accept")
        self.assertTrue(reviewed["ok"])
        self.assertEqual(self.stage(first, "architect")["status"], "proposed")
        self.assertEqual(self.stage(second, "architect")["status"], "approved")
        self.assertEqual(len(self.mission(first)["reviewed_lessons"]), 1)
        self.assertFalse(
            self.action("review-lesson", lesson_id=lesson["result"]["lesson_id"], decision="accept")["ok"]
        )

    def test_completed_mission_proposes_exactly_one_reviewable_lesson(self):
        mission_id = self.create()
        for role in ROLES:
            self.assertEqual(snapshot(self.root)["lessons"], [])
            self.complete(mission_id, role)
        view = snapshot(self.root)
        (lesson,) = view["lessons"]
        self.assertEqual(lesson["status"], "pending")
        self.assertEqual(lesson["mission_id"], mission_id)
        self.assertEqual(lesson["evidence"], ["a" * 64])
        self.assertIn("Operator reviewed synthetic work", lesson["text"])
        self.assertEqual(self.mission(mission_id)["reviewed_lessons"], [])
        self.assertFalse(self.stage_action("record-stage", mission_id, "verifier")["ok"])
        self.assertEqual(len(snapshot(self.root)["lessons"]), 1)
        self.assertTrue(self.action("review-lesson", lesson_id=lesson["id"], decision="accept")["ok"])
        self.assertEqual(len(self.mission(mission_id)["reviewed_lessons"]), 1)

    def test_usage_must_be_explicit_and_within_each_approved_role_budget(self):
        mission_id = self.create()
        self.approve(mission_id, "architect")
        self.stage_action("start-stage", mission_id, "architect")
        for usage in (
            {},
            {"cost_cents": 1, "seconds": 0, "actions": 1, "tokens": 0},
            {"cost_cents": 0, "seconds": 0, "actions": 1, "tokens": 1},
            {"cost_cents": 0, "seconds": 0, "actions": 2, "tokens": 0},
        ):
            with self.subTest(usage=usage):
                result = self.stage_action(
                    "record-stage",
                    mission_id,
                    "architect",
                    outcome="completed",
                    summary="claimed complete",
                    usage=usage,
                )
                self.assertFalse(result["ok"])
        self.assertTrue(
            self.stage_action(
                "record-stage",
                mission_id,
                "architect",
                outcome="failed",
                summary="Budget failure recorded",
                usage={"cost_cents": 1, "seconds": 0, "actions": 1, "tokens": 0},
            )["ok"]
        )

    def test_all_four_completed_stages_remain_operator_reported(self):
        mission_id = self.create()
        for role in ROLES:
            self.complete(mission_id, role)
        for stage in self.mission(mission_id)["stages"]:
            self.assertEqual(stage["status"], "completed")
            self.assertEqual(stage["report"]["verification"], "operator-reported")
        self.assertFalse(snapshot(self.root)["capabilities"]["production_actions"])

    def test_events_are_append_only_and_contain_approved_scope_and_budget(self):
        mission_id = self.create()
        self.approve(mission_id, "architect")
        event = snapshot(self.root)["events"][0]
        self.assertEqual(event["action"], "approve-stage")
        self.assertIn("scope", event["result"])
        self.assertIn("budget", event["result"])
        with closing(sqlite3.connect(self.root / ".local/orchestration.sqlite3")) as connection, connection:
            for statement in ("UPDATE events SET body='{}'", "DELETE FROM events"):
                with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(statement)

    def test_untrusted_text_never_becomes_a_command(self):
        target = self.root / "should-not-exist"
        mission_id = self.create(scope=f"$(touch {target}) ; echo secrets")
        result = act(self.root, {"action": "dry-run", "mission_id": mission_id, "role": "architect"})
        self.assertIn("$(touch", result["result"]["scope"])
        self.assertFalse(target.exists())

    def test_invalid_shapes_actor_budget_and_unsafe_local_state_are_blocked(self):
        for payload in (
            None,
            {},
            {"action": "create-mission", "actor": ""},
            {"action": "shell", "actor": "operator"},
        ):
            self.assertFalse(act(self.root, payload)["ok"])
        result = self.action(
            "create-mission", repository="example/portal", objective="test", budgets={"architect": {}}
        )
        self.assertFalse(result["ok"])
        self.assertEqual(snapshot(self.root)["missions"], [])
        database = self.root / ".local/orchestration.sqlite3"
        database.chmod(0o644)
        self.assertFalse(self.action("emergency-stop", reason="test")["ok"])


if __name__ == "__main__":
    unittest.main()
