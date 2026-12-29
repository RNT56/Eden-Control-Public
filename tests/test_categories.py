"""Seven synthetic signals and the real approval, protocol, timer and readback logic."""

from contextlib import nullcontext
from datetime import datetime
import io
import json
import os
from types import SimpleNamespace
from unittest.mock import patch

from console import mitigation as control
from deploy import ssh_cooldown as agent
from tests.test_mitigation import IslandCase


class CategoryTests(IslandCase):
    def setUp(self):
        super().setUp()
        self.routes = dict(
            ssh="sshd",
            firewall="edge-drop",
            bans="repeat",
            sudo="privileged-build.service",
            web="nginx-http-auth",
            rate="nginx-limit-req",
            login="release.service",
        )
        self.jails = {
            target: 240 + i * 60
            for i, (k, target) in enumerate(self.routes.items())
            if k not in agent.HOLDS
        }
        self.start = self.jails.copy()
        self.unprotected = set()
        self.empty = set()
        self.ban_age = {}
        self.writes = []
        self.status = {}
        self.commands = []
        self.policy.update(routes=self.routes.copy(), jobs={}, automatic=list(self.routes))
        for mock in (
            patch.object(agent, "UNITS", self.root),
            patch.object(agent, "RUNTIME", self.root),
            patch.object(agent, "owned", side_effect=self.temporary_only),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        for k in agent.HOLDS:
            name = self.routes[k]
            (self.root / name).write_text("[Service]\nType=oneshot\n")
            override, text = agent.condition(k, name)
            override.parent.mkdir()
            override.write_text(text)
            self.policy["jobs"][k] = agent.job_identity(k, name)
        self.advance(65)
        self.sample(failures=0, bans=0)

    def temporary_only(self, path, *, directory=False):
        self.assertTrue(path == self.root or self.root in path.parents)
        if path.is_symlink() or not (path.is_dir() if directory else path.is_file()):
            raise ValueError()

    def invoke(self, *args):
        self.commands.append(args)
        if args[:2] == (agent.CTL, "show"):
            name = args[-1]
            self.assertIn(name, [self.routes[k] for k in agent.HOLDS])
            directory = self.root / (name + ".d")
            values = dict(
                Id=name,
                Type="oneshot",
                LoadState="loaded",
                RemainAfterExit="no",
                NeedDaemonReload="no",
                FragmentPath=str(self.root / name),
                DropInPaths=" ".join(map(str, directory.glob("*.conf"))),
                ActiveState="inactive",
            )
            values.update(self.status)
            return "\n".join(f"{k}={v}" for k, v in values.items()).encode()
        if args[0] == agent.CLIENT:
            _, op, jail, field, *argv = args
            self.assertIn(jail, self.jails)
            if op == "set":
                self.assertEqual(field, "bantime")
                self.assertEqual(len(argv), 1)
                self.jails[jail] = int(argv[0])
                self.writes.append((jail, int(argv[0])))
            else:
                self.assertEqual(op, "get")
            if field == "banip":
                self.assertEqual(argv, ["--with-time"])
                if jail in self.empty:
                    return b""
                at = self.now - self.ban_age.get(jail, 10)
                start = datetime.fromtimestamp(at)
                end = datetime.fromtimestamp(at + 240)
                return self.bans + f" \t{start} + 240 = {end}".encode()
            return dict(
                bantime=str(self.jails[jail]).encode(),
                banned=b"0",
                ignoreip=b"" if jail in self.unprotected else self.ignored,
            )[field]
        if (
            args[0].endswith("systemd-analyze")
            or args[0] == agent.CTL
            and args[1] in ("daemon-reload", "enable", "disable")
        ):
            return b""
        return super().invoke(*args)

    def signal(self, kind, **extra):
        self.advance(5)
        values = dict(failures=0, bans=0 if kind in agent.HOLDS else 1)
        values["failures" if kind == "ssh" else kind] = control.threats.HIGH[agent.KINDS.index(kind)]
        self.sample(**{**values, **extra})

    def review_kind(self, kind, change="apply"):
        return self.request(
            "review", host=self.a, revision=self.view()["revision"], change=change, kind=kind
        )

    def assert_effect(self, kind):
        self.assertEqual(self.view()["state"], "active")
        self.assertEqual(self.view()["kind"], kind)
        for job in agent.HOLDS:
            self.assertEqual(agent.marker(job).exists(), job == kind)
        for name, value in self.jails.items():
            self.assertEqual(
                value,
                agent.proposed(self.start[name], kind) if name == self.routes[kind] else self.start[name],
            )
        self.assertEqual(self.ops[-1], "verify")
        self.assertFalse(
            any(
                c[0] == agent.CTL and c[1] in ("start", "stop", "restart", "kill", "mask")
                for c in self.commands
            )
        )

    def test_manual_approval_verification_and_rollback_for_every_category(self):
        for kind, name in self.routes.items():
            with self.subTest(kind=kind):
                self.advance(65)
                self.signal(kind)
                state = self.check()
                self.assertLess(len(json.dumps(agent.survey(self.policy))), 1024)
                self.assertEqual(state["kind"], kind)
                self.assertTrue(state["plans"][kind]["can_apply"])
                review = self.review_kind(kind)
                self.assertEqual(review["approval"][0]["target"], name)
                self.confirm(review)
                self.tick()
                self.assert_effect(kind)
                self.advance(10)
                self.tick()
                self.assertEqual(self.view()["checked_at"], self.now)
                self.stop()
                self.assertEqual(self.view()["state"], "restored")
                self.assertEqual(self.jails, self.start)
                self.assertFalse(any(agent.marker(k).exists() for k in agent.HOLDS))

    def test_auto_every_category_is_one_shot_with_three_distinct_windows(self):
        for kind in self.routes:
            with self.subTest(kind=kind):
                self.advance(65)
                self.sample(failures=0, bans=0)
                self.check()
                self.confirm(self.review_kind(kind, "arm"))
                self.tick()
                self.signal(kind)
                self.tick()
                self.tick()
                self.assertEqual(self.view()["streak"], 1)
                for _ in range(2):
                    if kind in ("login", "bans", "sudo"):
                        self.advance(5)
                        self.sample(failures=0, bans=0)
                    else:
                        self.signal(kind)
                    self.tick()
                self.assert_effect(kind)
                self.stop()
                self.assertEqual(self.view()["state"], "restored")
                self.assertEqual(self.jails, self.start)
        self.assertEqual(self.ops.count("auto"), 7)

    def test_multi_category_automation_excludes_unavailable_and_respects_priority(self):
        self.policy["automatic"].remove("web")
        self.unprotected.add(self.routes["firewall"])
        state = self.check()
        self.assertEqual(state["unavailable"], ["firewall"])
        self.assertFalse(state["plans"]["web"]["can_arm"])
        for kind in ("web", "firewall", "unsupported"):
            with self.assertRaises(ValueError):
                self.review_kind(kind, "arm")
        review = self.review_kind("any", "arm")
        self.assertEqual([p["kind"] for p in review["approval"]], ["login", "sudo", "ssh", "rate", "bans"])
        self.confirm(review)
        for _ in range(3):
            self.signal("rate", login=1, sudo=10, failures=50)
            self.tick()
        self.assert_effect("login")
        self.assertEqual(self.writes, [])
        self.stop()
        self.assertEqual(self.ops.count("auto"), 1)

    def test_partial_sources_clear_and_unrelated_traffic_do_not_authorize_a_write(self):
        self.signal("web", coverage=(2, 2, 2, 1), web=0)
        state = self.check()
        self.assertFalse(state["plans"]["web"]["coverage"])
        with self.assertRaises(ValueError):
            self.review_kind("web", "arm")
        self.signal("rate")
        with self.assertRaises(ValueError):
            self.review_kind("web")
        self.empty.add(self.routes["rate"])
        self.assertFalse(self.check()["plans"]["rate"]["can_apply"])
        self.empty.clear()
        self.check()
        review = self.review_kind("rate")
        self.series.clear(self.now)
        with self.assertRaises(ValueError):
            self.confirm(review)
        self.assertEqual(self.writes, [])

    def test_server_rejects_cross_category_challenges_and_automation_without_opt_in(self):
        def send(**params):
            return agent.operate(self.policy, self.peer, dict(island=self.a, **params))

        nonce = send(op="prepare", kind="login")["challenge"]
        change = dict(before=0, binding=self.policy["binding"], lease=nonce)
        self.policy["automatic"].remove("login")
        for extra in (
            dict(op="apply", kind="sudo"),
            dict(op="auto", kind="login"),
            dict(op="apply", kind="login", target="something.service"),
        ):
            with self.assertRaises(ValueError):
                send(**change, **extra)
        self.assertFalse(agent.LEASE.exists())
        send(**change, op="apply", kind="login")
        with self.assertRaises(ValueError):
            send(**change, op="restore", kind="sudo")
        self.assertTrue(agent.marker("login").exists())
        agent.restore(nonce)
        self.assertFalse(agent.marker("login").exists())

    def test_disabled_or_changed_job_fails_closed_and_recovers_only_our_marker(self):
        self.signal("sudo")
        for field in [
            dict(Type="simple"),
            dict(ActiveState="active"),
            dict(NeedDaemonReload="yes"),
            dict(DropInPaths=""),
        ]:
            self.status = field
            self.assertNotIn("sudo", self.check()["plans"])
        self.status = {}
        self.check()
        self.confirm(self.review_kind("sudo"))
        self.tick()
        self.assert_effect("sudo")
        (self.root / self.routes["sudo"]).write_text("different config")
        self.advance(10)
        self.tick()
        self.assertFalse(agent.marker("sudo").exists())
        self.assertEqual(self.view()["state"], "restored")
        self.signal("login")
        self.check()
        self.confirm(self.review_kind("login"))
        self.tick()
        agent.marker("login").write_text("preserve administrator hold")
        self.stop()
        self.assertEqual(self.view()["state"], "drift")
        self.assertEqual(agent.marker("login").read_text(), "preserve administrator hold")

    def test_recovery_after_disconnect_watchdog_for_one_shot_hold(self):
        self.signal("login")
        self.check()
        self.failure.update(("verify", "restore"))
        self.confirm(self.review_kind("login"))
        self.tick()
        self.assertEqual(self.view()["state"], "unknown")
        self.assertTrue(agent.marker("login").exists())
        nonce, started, _ = json.loads(agent.BEAT.read_text())
        self.advance(45)
        with patch.object(agent, "locked", nullcontext), patch("time.sleep"):
            agent.watchdog(nonce, started)
        self.assertFalse(agent.marker("login").exists())
        self.advance(10)
        self.tick()
        self.assertEqual(self.view()["state"], "restored")

    def test_drift_retarget_and_weakening_preserve_policies(self):
        self.signal("firewall")
        self.check()
        self.confirm(self.review_kind("firewall"))
        self.policy["routes"]["firewall"] = self.routes["rate"]
        self.tick()
        self.assertEqual(self.view()["state"], "blocked")
        self.assertEqual(self.writes, [])
        self.jails[self.routes["web"]] = 7200
        self.assertIn("web", self.check()["unavailable"])
        for kind, name in [
            ("web", "sshd"),
            ("sudo", "sshd.service"),
            ("login", "../other.service"),
            ("firewall", "--set"),
            ("web", "nginx;evil"),
            ("sudo", "arbitrary.timer"),
        ]:
            self.assertFalse(agent.valid_target(kind, name))

    def test_interactive_enrollment_enables_only_requested_guards_and_revoke_removes_them(self):
        for kind in agent.HOLDS:
            override, _ = agent.condition(kind, self.routes[kind])
            override.unlink()
            override.parent.rmdir()
        path = self.root / "policy.json"
        answers = [
            self.peer,
            "ssh sudo rate login",
            self.routes["sudo"],
            self.routes["rate"],
            self.routes["login"],
            "login rate",
            "RECOVERY TESTED server-a",
        ]
        with (
            patch.object(agent, "CONFIG", path),
            patch.object(agent, "ENDPOINT", str(self.root / "endpoint")),
            patch.object(agent, "locked", nullcontext),
            patch.object(agent, "owned"),
            patch.object(agent.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=802)),
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", side_effect=answers),
            patch("sys.stdout", io.StringIO()),
            patch.object(agent, "policy_file", side_effect=lambda: json.loads(path.read_text())),
        ):
            agent.enroll(self.a, "operator")
            policy = json.loads(path.read_text())
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(set(policy["routes"]), {"ssh", "sudo", "rate", "login"})
            self.assertEqual(set(policy["automatic"]), {"login", "rate"})
            self.assertEqual(set(agent.survey(policy)["plans"]), set(policy["routes"]))
            for category in agent.HOLDS:
                file, content = agent.condition(category, self.routes[category])
                self.assertEqual(file.read_text(), content)
                self.assertIn("ConditionPathExists=!", content)
            with self.assertRaises(ValueError):
                agent.disable("server-c")
            agent.disable(self.a)
            self.assertFalse(path.exists())
            self.assertEqual(
                sorted(p.name for p in self.root.iterdir()), sorted(self.routes[k] for k in agent.HOLDS)
            )
            self.assertFalse(self.writes)

    def test_approval_scope_and_identity_cannot_silently_change(self):
        self.check()
        for value in (True, ["web"], "unknown", "any", "../bad"):
            with self.assertRaises((ValueError, TypeError)):
                self.review_kind(value)
        review = self.review_kind("any", "arm")
        self.signal("login")
        with self.assertRaises(ValueError):
            self.confirm(review)
        self.assertNotIn("prepare", self.ops)
        for override in [
            dict(selected="login"),
            dict(lease="a" * 24),
            dict(address=self.peer),
            dict(remaining=10),
            dict(plans={"web": ["sshd", 600, True, True]}),
            dict(plans={"login": ["app.service", 5, False, True]}),
        ]:
            with self.assertRaises(ValueError):
                control.read_survey({**agent.survey(self.policy), **override})

    def test_unrelated_or_pre_arm_login_cannot_trigger_automation(self):
        self.signal("login")
        self.check()
        self.confirm(self.review_kind("login", "arm"))
        for _ in range(4):
            self.advance(5)
            self.sample(bans=0, failures=0)
            self.tick()
        self.assertEqual(self.view()["state"], "armed")
        self.assertEqual(self.view()["streak"], 0)
        self.stop()
        self.assertFalse(agent.LEASE.exists())

    def test_independent_web_routes_disarm_on_coverage_loss(self):
        self.check()
        self.confirm(self.review_kind("web", "arm"))
        self.advance(5)
        self.sample(failures=0, bans=0, coverage=(2, 2, 2, 0))
        self.tick()
        self.assertEqual(self.view()["state"], "stopped")
        self.assertEqual(self.ops, ["check"])

    def test_per_category_steps_and_cap_are_deterministic(self):
        for kind, after in dict(ssh=800, bans=800, web=600, firewall=500, rate=500).items():
            self.assertEqual(agent.proposed(400, kind), after)
            self.assertEqual(agent.proposed(899, kind), 900)
            with self.assertRaises(ValueError):
                agent.proposed(900, kind)

    def test_stale_bans_wrong_jail_and_reordered_decisions_stay_inert(self):
        self.signal("rate")
        for age in (61, 180, -5):
            self.ban_age[self.routes["rate"]] = age
            checked = self.check()["plans"]
            self.assertTrue(checked["ssh"]["bans"])
            self.assertFalse(checked["rate"]["can_apply"])
            with self.assertRaises(ValueError):
                self.review_kind("rate")
        self.ban_age.clear()
        self.check()
        self.confirm(self.review_kind("rate"))
        self.ban_age[self.routes["rate"]] = 65
        self.tick()
        self.assertEqual(self.view()["state"], "blocked")
        self.assertFalse(self.writes)
        for record in (b"192.0.2.1", b"unknown", b"192.0.2.1 2027-01-01 + 300 = tomorrow"):
            with patch.object(agent, "run", return_value=record):
                with self.assertRaises(ValueError):
                    agent.has_bans("edge-drop", True)

    def test_job_hold_independent_of_fail2ban_installation(self):
        self.policy["routes"] = {k: self.routes[k] for k in agent.HOLDS}
        self.signal("sudo", coverage=(3, 0, 0, 0))
        self.check()
        self.confirm(self.review_kind("sudo"))
        self.tick()
        self.assert_effect("sudo")
        self.stop()
        self.assertFalse(any(c[0] == agent.CLIENT for c in self.commands))

    def test_islands_can_arm_different_categories_and_undo_independently(self):
        second = "server-b"
        directory = self.root / "other"
        directory.mkdir()
        alternate = dict(self.policy, island=second, binding="c" * 24, routes={"web": self.routes["web"]})
        self.manager.inventory = lambda: ([self.host, dict(self.host, id=second)], True)
        history = self.monitor.histories[second, self.reg[second]]

        def route(target, payload):
            if target == self.reg[self.a][1]:
                return self.exchange(target, payload)
            self.assertEqual((target, payload["island"]), (self.reg[second][1], second))
            with (
                patch.object(agent, "LEASE", directory / "active.json"),
                patch.object(agent, "PENDING", directory / "pending"),
                patch.object(agent, "BEAT", directory / "verified"),
            ):
                return agent.operate(alternate, self.peer, payload)

        def second_view():
            data = self.monitor.view()
            self.manager.decorate(data)
            return data["hosts"][second]["defense"]

        def feed_second():
            history.accept(
                dict(
                    at=self.now,
                    coverage=[2] * 4,
                    limited=False,
                    buckets=[[self.now - 5, 0, 0, 1, 0, 75, 0, 0]],
                ),
                self.now,
            )

        self.transport = route
        feed_second()
        self.check()
        self.confirm(self.review_kind("sudo", "arm"))
        self.request("check", host=second)
        self.tick()
        review = self.request(
            "review", host=second, revision=second_view()["revision"], change="arm", kind="web"
        )
        self.confirm(review)
        for _ in range(3):
            self.signal("sudo")
            feed_second()
            self.tick()
        self.assertEqual(self.manager.slots[self.a].state, "active")
        self.assertEqual(second_view()["state"], "active")
        self.assertTrue(agent.marker("sudo").exists())
        self.assertNotEqual(self.jails, self.start)
        with self.assertRaises(ValueError):
            self.request("stop", host=second, revision=self.manager.slots[self.a].revision)
        self.request("stop", host=second, revision=second_view()["revision"])
        self.tick()
        self.assertEqual(self.jails, self.start)
        self.assertTrue(agent.marker("sudo").exists())
        self.request("stop", host=self.a, revision=self.manager.slots[self.a].revision)
        self.tick()
        self.assertFalse(agent.marker("sudo").exists())

    def test_incomplete_markers_never_block_jobs_and_foreign_markers_are_preserved(self):
        nonce = "e" * 24
        with patch("os.fsync", side_effect=OSError("no space")):
            with self.assertRaises(OSError):
                agent.place_hold("login", nonce)
        flag = agent.marker("login")
        self.assertFalse(flag.exists())
        flag.write_text("external")
        with self.assertRaises(FileExistsError):
            agent.place_hold("login", nonce)
        self.assertEqual(flag.read_text(), "external")
        flag.write_text(nonce)
        agent.LEASE.write_text(json.dumps([0, nonce, "login", self.routes["login"]]))
        staged = self.root / (nonce + ".new")
        os.link(flag, staged)
        agent.restore(nonce)
        self.assertFalse(flag.exists() or staged.exists())
