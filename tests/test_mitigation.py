"""Run console approvals through the actual host protocol, with no SSH or privileged commands."""

import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from console import mitigation as control
from deploy import ssh_cooldown as agent, threats


class IslandCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now, self.ticks = 1800000000, 100
        self.peer = "192.0.2.17"
        self.policy = dict(address=self.peer, binding="b" * 24, island="server-a", auto=True)
        self.before = self.value = 600
        self.bans = b"198.51.100.11"
        self.ignored = b"These IP addresses/networks are ignored:\n|- 127.0.0.1/8\n\\`- 192.0.2.17"
        self.banned = b"0"
        self.calls, self.ops = [], []
        self.failure = set()
        self.transport = self.exchange
        for mock in (
            patch.dict(
                os.environ, EDEN_SYNC_ENABLED="1", EDEN_THREATS_ENABLED="1", EDEN_MITIGATIONS_ENABLED="1"
            ),
            patch("time.time", side_effect=lambda: self.now),
            patch("time.monotonic", side_effect=lambda: self.ticks),
            patch.object(agent, "LEASE", self.root / "active.json"),
            patch.object(agent, "BEAT", self.root / "verified"),
            patch.object(agent, "PENDING", self.root / "pending"),
            patch.object(agent, "run", side_effect=self.invoke),
            patch.object(control, "exchange", side_effect=lambda *args: self.transport(*args)),
            patch("subprocess.Popen", side_effect=AssertionError("real command")),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.monitor = threats.Monitor(self.root, None)
        self.a = "server-a"
        self.reg = {
            self.a: ("1", "test.invalid"),
            "server-b": ("2", "another.invalid"),
            "paired": ("3", None),
        }
        self.monitor.candidates = lambda: self.reg.copy()
        self.monitor.choices = {k: v[0] for k, v in self.reg.items()}
        self.host = dict(
            id=self.a,
            system={"family": "Linux"},
            at=self.now,
            health="healthy",
            fleet={"at": self.now, "complete": True},
        )
        self.manager = control.Mitigations(self.monitor, lambda: ([self.host], True))
        self.session = {}
        self.monitor.view()
        self.sample()

    def invoke(self, *args):
        self.calls.append(args)
        if args[0] == agent.CLIENT:
            self.assertEqual(args[2], "sshd")
            if args[1] == "set":
                self.assertEqual(args[3], "bantime")
                self.assertIn(args[4], ("600", "900"))
                self.value = int(args[4])
            else:
                self.assertEqual(args[1], "get")
            return dict(
                bantime=str(self.value).encode(), ignoreip=self.ignored, banip=self.bans, banned=self.banned
            )[args[3]]
        self.assertIn(args[0], (agent.CTL, "/usr/bin/systemd-run"))
        return b""

    def exchange(self, target, request):
        self.assertEqual(target, "test.invalid")
        self.assertEqual(request["island"], self.a)
        self.ops.append(request["op"])
        if request["op"] in self.failure:
            raise OSError()
        return agent.operate(self.policy, self.peer, request)

    def advance(self, seconds):
        self.now += seconds
        self.ticks += seconds

    def sample(
        self,
        failures=20,
        bans=1,
        sudo=0,
        login=0,
        limited=False,
        coverage=(2, 2, 2, 2),
        firewall=0,
        web=0,
        rate=0,
    ):
        self.series = self.monitor.histories[self.a, self.reg[self.a]]
        self.series.accept(
            dict(
                at=self.now,
                coverage=list(coverage),
                limited=limited,
                buckets=[[self.now - 5, failures, firewall, bans, sudo, web, rate, login]],
            ),
            self.now,
        )

    def tick(self):
        self.manager.tick(background=False)

    def view(self):
        data = self.monitor.view()
        self.manager.decorate(data)
        self.assertNotIn("defense", data["hosts"]["paired"])
        self.assertEqual(data["hosts"]["server-b"]["defense"], {"state": "idle"})
        self.assertNotIn(self.peer, json.dumps(data))
        self.assertNotIn(self.policy["binding"], json.dumps(data))
        return data["hosts"][self.a]["defense"]

    def request(self, action, **fields):
        return self.manager.request(self.session, dict(action=action, **fields))

    def check(self):
        self.request("check", host=self.a)
        self.tick()
        return self.view()

    def review(self, change="apply"):
        return self.request("review", host=self.a, revision=self.view()["revision"], change=change)

    def confirm(self, review, recovery=True):
        return self.request("confirm", ticket=review["ticket"], recovery=recovery)

    def stop(self):
        self.request("stop", host=self.a, revision=self.view()["revision"])
        self.tick()

    def apply(self, change="apply"):
        self.check()
        self.confirm(self.review(change))
        self.tick()


class MitigationTests(IslandCase):
    def test_manual_review_armed_before_write_and_independent_readback(self):
        self.tick()
        self.assertEqual(self.ops, [])
        self.assertTrue(self.check()["can_apply"])
        review = self.review()
        self.assertEqual((review["before"], review["after"]), (600, 900))
        self.confirm(review)
        self.assertEqual(self.value, 600)
        self.tick()
        self.assertEqual(self.ops, ["check", "prepare", "apply", "verify"])
        self.assertEqual(self.view()["state"], "active")
        self.assertEqual(self.value, 900)
        write = self.calls.index((agent.CLIENT, "set", "sshd", "bantime", "900"))
        self.assertTrue(any(c[-1].endswith(".timer") for c in self.calls[:write]))
        self.assertTrue(any(c[-1].endswith("-guard.service") for c in self.calls[:write]))
        self.advance(10)
        self.sample()
        self.tick()
        self.assertEqual(self.ops[-1], "verify")
        self.assertEqual(self.view()["checked_at"], self.now)
        self.assertEqual(self.view()["until"], self.now + 890)
        self.stop()
        self.assertEqual(self.value, 600)
        self.assertEqual(self.view()["state"], "restored")
        self.assertFalse(agent.LEASE.exists())

    def test_single_use_expiry_scope_and_recovery(self):
        self.check()
        review = self.review()
        with self.assertRaises((ValueError, KeyError)):
            self.manager.request({}, dict(action="confirm", ticket=review["ticket"], recovery=True))
        with self.assertRaises(ValueError):
            self.confirm(review, False)
        with self.assertRaises((ValueError, KeyError)):
            self.confirm(review)
        review = self.review()
        self.advance(60)
        self.sample()
        with self.assertRaises(ValueError):
            self.confirm(review)
        review = self.review()
        self.check()
        with self.assertRaises(ValueError):
            self.confirm(review)
        review = self.review()
        self.reg[self.a] = ("changed", "different.invalid")
        with self.assertRaises(ValueError):
            self.confirm(review)
        self.tick()
        self.assertEqual(self.ops, ["check", "check"])

    def test_no_browser_supplied_destinations_commands_durations_or_paired_targets(self):
        for request in [
            dict(action="check", host="paired"),
            dict(action="check", host="unregistered"),
            dict(action="check", host=self.a, target="elsewhere.invalid"),
            dict(action="apply", host=self.a),
            dict(action="check", host=self.a, before=1),
        ]:
            with self.assertRaises(ValueError):
                self.manager.request(self.session, request)
        self.assertEqual(self.ops, [])
        self.manager.enabled = False
        with self.assertRaises(ValueError):
            self.request("check", host=self.a)

    def test_block_on_missing_ignore_changed_ip_ban_and_wrong_binding(self):
        for value in (b"", b"192.0.2.0/24", b"192.0.2.170", b"192.0.2.17.invalid"):
            self.ignored = value
            self.assertEqual(self.check()["state"], "blocked")
        self.ignored = b"192.0.2.17/32"
        self.banned = b"1"
        self.assertEqual(self.check()["state"], "blocked")
        self.banned = b"0"
        self.peer = "192.0.2.18"
        self.assertEqual(self.check()["state"], "blocked")
        self.peer = self.policy["address"]
        self.check()
        self.confirm(self.review())
        self.policy["binding"] = "c" * 24
        self.tick()
        self.assertEqual(self.view()["state"], "blocked")
        self.assertEqual(self.value, 600)
        self.assertNotIn("apply", self.ops)

    def test_no_incident_for_generic_bans_unhealthy_partial_or_stale_inventory(self):
        self.bans = b""
        self.assertFalse(self.check()["can_apply"])
        with self.assertRaises(ValueError):
            self.review()
        self.bans = b"198.51.100.1"
        self.check()
        for change in (
            dict(health="partial"),
            dict(at=self.now - 901),
            dict(system={"family": "Windows"}),
            dict(fleet={"complete": False, "at": self.now}),
            dict(fleet={}),
        ):
            with patch.dict(self.host, change):
                with self.assertRaises(ValueError):
                    self.review()
        review = self.review()
        self.advance(5)
        self.sample(limited=True)
        with self.assertRaises(ValueError):
            self.confirm(review)
        self.assertEqual(self.value, 600)

    def test_no_trigger_after_confirmation_on_lost_or_critical_evidence(self):
        for event in (dict(login=1), dict(sudo=8), dict(limited=True), dict(coverage=(2, 2, 1, 2), bans=0)):
            self.advance(65)
            self.sample()
            self.check()
            self.confirm(self.review())
            self.advance(5)
            self.sample(**event)
            self.tick()
            self.assertEqual(self.view()["state"], "blocked")
            self.assertEqual(self.value, 600)
        self.assertNotIn("apply", self.ops)

    def test_second_connection_failure_rolls_back_without_retrying_apply(self):
        self.failure = {"verify"}
        self.apply()
        self.assertEqual(self.value, 600)
        self.assertEqual(self.ops[-3:], ["apply", "verify", "restore"])
        self.assertEqual(self.view()["state"], "restored")
        self.tick()
        self.assertEqual(self.ops.count("apply"), 1)

    def test_lost_apply_reply_and_connection_loss_leave_independent_rollback(self):
        def lost(*args):
            result = self.exchange(*args)
            if args[1]["op"] == "apply":
                raise OSError()
            return result

        self.transport = lost
        self.failure = {"restore"}
        self.apply()
        self.assertEqual(self.view()["state"], "unknown")
        self.assertEqual(self.value, 900)
        nonce = json.loads(agent.LEASE.read_text())[1]
        self.advance(45)
        with patch.object(agent, "locked", contextlib.nullcontext), patch("time.sleep"):
            agent.watchdog(nonce, 100)
        self.assertEqual(self.value, 600)
        self.advance(10)
        self.tick()
        self.assertEqual(self.view()["state"], "restored")
        self.assertEqual(self.ops[-1], "check")
        self.assertEqual(self.ops.count("apply"), 1)

    def test_timer_is_hard_deadline_and_drift_keeps_an_admin_change(self):
        self.apply()
        nonce = json.loads(agent.LEASE.read_text())[1]
        agent.restore(nonce)
        self.advance(10)
        self.tick()
        self.assertEqual(self.view()["state"], "restored")
        self.apply()
        self.value = 3600
        self.stop()
        self.assertEqual(self.view()["state"], "drift")
        self.assertEqual(self.value, 3600)

    def test_auto_requires_server_opt_in_and_new_consecutive_readings(self):
        self.policy["auto"] = False
        self.assertFalse(self.check()["can_arm"])
        with self.assertRaises(ValueError):
            self.review("arm")
        self.policy["auto"] = True
        self.apply("arm")
        self.assertEqual(self.view()["state"], "armed")
        for dt, failures, streak in ((5, 2, 1), (0, 2, 1), (5, 0, 0), (5, 3, 1), (10, 1, 1), (5, 1, 2)):
            self.advance(dt)
            self.sample(failures=failures, bans=0)
            self.tick()
            self.assertEqual(self.value, 600)
            self.assertEqual(self.view()["streak"], streak)
        self.advance(5)
        self.sample()
        self.tick()
        self.assertEqual(self.value, 900)
        self.assertEqual(self.view()["mode"], "auto")
        self.assertEqual(self.view()["state"], "active")
        self.stop()
        for i in range(4):
            self.advance(5)
            self.sample()
            self.tick()
        self.assertEqual(self.ops.count("auto"), 1)
        self.assertEqual(self.value, 600)

    def test_automation_cancels_on_stop_reset_expiry_or_stale(self):
        self.apply("arm")
        self.stop()
        self.assertEqual(self.view()["state"], "stopped")
        self.apply("arm")
        self.series.clear(self.now)
        self.tick()
        self.assertEqual(self.view()["state"], "stopped")
        self.advance(10)
        self.sample()
        self.apply("arm")
        self.advance(30)
        self.tick()
        self.assertEqual(self.view()["state"], "stopped")
        self.sample()
        self.apply("arm")
        self.advance(3600)
        self.tick()
        self.assertEqual(self.view()["state"], "expired")
        self.assertNotIn("auto", self.ops)

    def test_watchdog_loss_and_coverage_loss_trigger_early_recovery(self):
        self.apply()
        self.advance(10)
        with patch.object(agent, "run", side_effect=lambda *a: self.fail_guard(*a)):
            self.tick()
        self.assertEqual(self.view()["state"], "restored")
        self.apply()
        self.monitor.choices.clear()
        self.tick()
        self.assertEqual(self.value, 600)
        self.assertEqual(self.view()["state"], "restored")

    def fail_guard(self, *args):
        if args[0] == agent.CTL and args[-1].endswith("-guard.service"):
            raise subprocess.CalledProcessError(1, "guard")
        return self.invoke(*args)

    def test_registration_replacement_never_receives_old_undo(self):
        self.apply()
        self.reg[self.a] = ("new", "replaced.invalid")
        self.tick()
        self.assertEqual(self.ops[-1], "verify")
        self.assertEqual(self.view(), {"state": "idle"})

    def test_host_protocol_rejects_malformed_and_stale_requests(self):
        valid = dict(island=self.a, op="apply", lease="f" * 24, binding=self.policy["binding"], before=600)
        for extra in (
            dict(command="other"),
            dict(island="elsewhere"),
            dict(lease=".."),
            dict(op="other"),
            dict(binding="g" * 24),
            dict(before=True),
            dict(before=590),
        ):
            with self.assertRaises(ValueError):
                agent.operate(self.policy, self.peer, {**valid, **extra})
        self.assertEqual(self.value, 600)
        valid["lease"] = self.exchange("test.invalid", dict(island=self.a, op="prepare"))["challenge"]
        self.exchange("test.invalid", valid)
        with self.assertRaises(ValueError):
            self.exchange("test.invalid", dict(valid, op="restore", lease="c" * 24))
        self.assertEqual(self.value, 900)
        self.policy["address"] = "192.0.2.18"
        with self.assertRaises(ValueError):
            self.exchange("test.invalid", dict(valid, op="verify"))
        self.assertEqual(self.value, 600)

    def test_delayed_apply_and_undo_before_write_cannot_open_another_window(self):
        for scenario in ("expired", "cancelled", "used"):
            nonce = self.exchange("test.invalid", dict(island=self.a, op="prepare"))["challenge"]
            command = dict(
                island=self.a, op="apply", binding=self.policy["binding"], before=600, lease=nonce
            )
            if scenario == "expired":
                self.advance(25)
            else:
                if scenario == "used":
                    self.exchange("test.invalid", command)
                self.exchange("test.invalid", dict(command, op="restore"))
            with self.assertRaises(ValueError):
                self.exchange("test.invalid", command)
            self.assertEqual(self.value, 600)

    def test_restarting_console_never_adopts_an_active_lease(self):
        self.apply()
        self.manager.slots.clear()
        self.assertEqual(self.check()["state"], "orphan")
        self.stop()
        self.assertEqual(self.value, 600)

    def test_socket_is_private_and_never_opens_tcp(self):
        files = agent.unit_files("operator")
        spec = files[agent.UNITS / agent.SOCKET]
        self.assertIn("SocketMode=0600", spec)
        self.assertIn("SocketUser=operator", spec)
        self.assertIn("ListenStream=/run/", spec)
        self.assertIn("RestrictAddressFamilies=AF_UNIX", files[agent.UNITS / agent.SERVICE])
        self.assertNotIn("sudo", str(files.values()))


class SetupTests(unittest.TestCase):
    def test_fixed_ssh_transport_disables_multiplexing_and_bounds_replies(self):
        message = {"op": "check", "island": "server-a"}
        with patch.object(control.servers, "_exchange", return_value={}) as send:
            control.exchange("test.invalid", message)
            with self.assertRaises(ValueError):
                control.exchange("-wrong", message)
        send.assert_called_once()
        (argv, data, timeout), kw = send.call_args
        self.assertEqual(argv[-3:], ("--", "test.invalid", control.COMMAND))
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertIn("BatchMode=yes", argv)
        self.assertIn("ControlMaster=no", argv)
        self.assertIn("ForwardAgent=no", argv)
        self.assertEqual(argv[argv.index("-S") + 1], "none")
        self.assertEqual(kw["max_output"], 1024)
        self.assertEqual(timeout, 20)
        self.assertEqual(json.loads(data), message)
        self.assertTrue(data.endswith(b"\n"))

    def test_interactive_setup_scoped_to_ssh_target_and_confirmed_program(self):
        from deploy import defense_install as install
        import hashlib
        import shlex
        import io

        spec = ("generation", "test.invalid")
        package = b"# fixture"
        compile(install.STAGE, "stage", "exec")
        compile(install.INSTALL, "install", "exec")
        result = subprocess.CompletedProcess([], 0, b"/tmp/eden-reader-abc12345\noperator\n")
        with (
            patch.object(install, "registered", return_value={"server-lab": spec}),
            patch("subprocess.run", return_value=result) as run,
            patch("sys.stdin.isatty", return_value=False) as interactive,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            with self.assertRaises(ValueError):
                install.launch("server-lab", spec, "enable", package)
            interactive.return_value = True
            for key, operation in [("server-missing", "enable"), ("server-lab", "shell")]:
                with self.assertRaises(ValueError):
                    install.launch(key, spec, operation, package)
            run.assert_not_called()
            install.launch("server-lab", spec, "enable", package)
            self.assertEqual(run.call_count, 3)
            for record in run.call_args_list:
                self.assertEqual(record.args[0][-2], spec[1])
            admin = shlex.split(run.call_args_list[1].args[0][-1])
            self.assertEqual(
                admin[-4:], [hashlib.sha256(package).hexdigest(), "enable", "server-lab", "operator"]
            )
            self.assertIn("-t", run.call_args_list[1].args[0])
            self.assertNotIn("-t", run.call_args_list[0].args[0])
            run.reset_mock()
            result.stdout = b"/tmp/eden-reader-abc12345\nroot\n"
            with self.assertRaises(ValueError):
                install.launch("server-lab", spec, "enable", package)
            self.assertFalse(any("/usr/bin/sudo" in a.args[0][-1] for a in run.call_args_list))

    def test_remote_reply_schema_excludes_addresses_and_command_material(self):
        reply = dict(binding="a" * 24, before=600, lease="", auto=True, bans=False, remaining=0)
        self.assertEqual(control.checked(reply), reply)
        for kwargs in (
            {"ip": "192.0.2.1"},
            {"auto": 1},
            {"remaining": 999},
            {"before": -1},
            {"lease": "wrong"},
        ):
            with self.assertRaises(ValueError):
                control.checked({**reply, **kwargs})

    def test_mac_launcher_noop_and_local_prepare_do_not_connect(self):
        from deploy import defense_install as install
        import io

        with (
            patch("sys.argv", ["operator", "--prepare"]),
            patch("subprocess.run") as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            install.main()
            with (
                patch("sys.argv", ["operator"]),
                patch("sys.stdin.isatty", return_value=True),
                patch.object(install, "registered", return_value={"server-a": ("one", "test.invalid")}),
                patch("builtins.input", side_effect=["server-a", ""]),
            ):
                install.main()
            run.assert_not_called()
