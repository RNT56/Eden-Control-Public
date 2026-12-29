"""Fictional local records. No remote accounts, SSH sessions or real system logs."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock

from deploy import guard_probe as probe, servers, threats

NOW = 1800000000
EMPTY_FILES = [(None, False)] * 4


def journal(message, stamp=NOW - 1, tag="sshd", **extra):
    return json.dumps(
        {
            "MESSAGE": message,
            "__REALTIME_TIMESTAMP": str(stamp * 1_000_000),
            "_COMM": tag,
            "_UID": "0",
            **extra,
        }
    ).encode()


def summary(counts=(0,) * 7, at=NOW):
    return {
        "at": at,
        "limited": False,
        "coverage": [2, 1, 3, 0],
        "buckets": [[at - 5, *counts]] if any(counts) else [],
    }


class ProbeTests(unittest.TestCase):
    def test_journal_projection_and_origin_correlation_no_identifiers(self):
        failed = "Failed password for private_user from 192.0.2.89 port 58221 ssh2"
        rows = [journal(failed, NOW - 15 + i) for i in range(5)]
        rows.append(journal("Accepted publickey for private_user from 192.0.2.89 port 58221 ssh2"))
        rows.append(journal("[UFW BLOCK] IN=ens4 OUT= SRC=198.51.100.8 DST=10.1.1.2", _TRANSPORT="kernel"))
        rows.append(journal("pam_unix(sudo:auth): authentication failure; user=private_user", tag="sudo"))
        rows.append(journal("NOTICE [ssh] Ban 203.0.113.1", _SYSTEMD_UNIT="fail2ban.service"))
        rows.append(
            journal(
                json.dumps(
                    {"logger": "http.log.access.main", "status": 429, "request": {"uri": "/secret"}}
                ),
                _SYSTEMD_UNIT="caddy.service",
            )
        )
        rows.append(journal(failed, _UID="1000"))
        rows.append(journal(failed, stamp=NOW + 9))
        projection = probe.summarize(NOW, rows[::-1], EMPTY_FILES)
        self.assertEqual(projection["coverage"], [2, 2, 2, 2])
        self.assertEqual([sum(v) for v in list(zip(*projection["buckets"]))[1:]], [5, 1, 1, 1, 0, 1, 1])
        self.assertNotRegex(json.dumps(projection), r"private_user|192\.0|198\.51|secret|58221|ens4|Ban")
        self.assertIs(threats.valid(projection, NOW), projection)

    def test_accepted_requires_same_origin_recent_and_correct_order(self):
        failed = journal("Failed password for test from 192.0.2.2 port 1234")
        accepted = journal("Accepted publickey for test from 192.0.2.2 port 3210")
        other = journal("Accepted publickey for test from 192.0.2.3 port 3210")
        older = journal("Failed password for test from 192.0.2.2 port 1234", stamp=NOW - 70)
        for events, expected in (
            ([failed] * 5 + [other], 0),
            ([accepted] + [failed] * 5, 0),
            ([older] * 5 + [accepted], 0),
            ([failed] * 5 + [accepted, accepted], 1),
        ):
            data = probe.summarize(NOW, events[::-1], EMPTY_FILES)
            self.assertEqual(sum(r[-1] for r in data["buckets"]), expected)

    def test_files_and_journal_are_not_added_twice(self):
        stamp = datetime.fromtimestamp(NOW - 1, timezone.utc)
        ssh = "Failed password for test from 192.0.2.2 port 1234"
        auth = (stamp.isoformat() + " box sshd[84]: " + ssh).encode()
        syslog = (
            datetime.fromtimestamp(NOW - 1).strftime("%b %d %H:%M:%S")
            + " local kernel: [7331] DROP IN=eth0 SRC=192.0.2.2"
        ).encode()
        ban = (
            datetime.fromtimestamp(NOW - 1).strftime("%Y-%m-%d %H:%M:%S")
            + ",125 fail2ban.actions [22]: NOTICE [sshd] Ban 192.0.2.55"
        ).encode()
        web = (
            "192.0.2.2 - - ["
            + stamp.strftime("%d/%b/%Y:%H:%M:%S %z")
            + '] "GET /private?name=Eden HTTP/1.1" 403 127 "-" "test"'
        ).encode()
        lines = [
            ([auth], False),
            ([syslog], False),
            ([ban], False),
            ([web, web.replace(b"403", b"429")], False),
        ]
        values = probe.summarize(NOW, [journal(ssh)], lines)
        self.assertEqual(values["buckets"], [[NOW - 5, 1, 1, 1, 0, 1, 1, 0]])
        self.assertEqual(values["coverage"], [3] * 4)
        self.assertNotIn("private", json.dumps(values))
        self.assertNotIn("192.0", json.dumps(values))

    def test_malformed_and_oversize_become_partial(self):
        data = probe.summarize(NOW, [b"invalid", journal("x" * 20000)], EMPTY_FILES)
        self.assertTrue(data["limited"])
        self.assertEqual(data["buckets"], [])
        self.assertEqual(probe.summarize(NOW, None, EMPTY_FILES)["coverage"], [0] * 4)
        with patch.object(probe.sys, "platform", "darwin"):
            self.assertEqual(probe.collect(NOW)["coverage"], [0] * 4)

    def test_tail_bounds_and_rotation(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "log"
            path.write_bytes(b"keep\n" * 4000 + b"partial")
            lines, capped = probe._tail([path])
            self.assertTrue(capped)
            self.assertEqual(len(lines), probe.MAX_LINES)
            self.assertEqual(lines[-1], b"keep")
            path.rename(Path(root) / "old")
            path.write_bytes(b"new\n")
            self.assertEqual(probe._tail([path]), ([b"new"], False))
            link = Path(root) / "link"
            link.symlink_to(path)
            self.assertEqual(probe._tail([link]), (None, False))


class HistoryTests(unittest.TestCase):
    def test_summary_and_incremental_minutes_match_full_recount(self):
        h = threats.History()
        reference = {}
        for i in range(2500):
            now = NOW + i * 5
            if 20 < i % 100 < 43:
                continue
            data = summary(at=now)
            data["coverage"] = [3] * 4
            for t in range(now - 60, now, 5):
                counts = [(t + j + i) % 8 for j in range(7)]
                data["buckets"].append([t, *counts])
                previous = reference.setdefault(t, [0] * 7)
                reference[t] = list(map(max, previous, counts))
            h.accept(data, now)
            if i % 47:
                continue
            minutes = {}
            recent = [0] * 7
            for t, counts in sorted(reference.items()):
                if t < now - 10800:
                    continue
                bucket = minutes.setdefault(t - t % 60, [0] * 8)
                bucket[-1] += 1
                for j, value in enumerate(counts):
                    bucket[j] += value
                    if t >= now - 60:
                        recent[j] += value
            overview = h.view(now, history=False)
            self.assertNotIn("history", overview)
            self.assertEqual(overview["counts"], recent)
            self.assertEqual(h.view(now)["history"], [[t, *row] for t, row in minutes.items()])
            self.assertLessEqual(len(h.bins), 2160)
        self.assertEqual(h.view(now + 10801)["history"], [])
        self.assertFalse(h.minutes)

    def test_partial_expiry_rollback_and_copies(self):
        h = threats.History()
        h.accept(summary((5, 0, 0, 0, 0, 0, 0)), NOW)
        view = h.view(NOW)
        view["history"][0][1] = view["coverage"][0] = 0
        self.assertEqual(h.view(NOW)["level"], "watch")
        self.assertEqual(h.view(NOW + 10800 - 6)["history"], [[NOW - 60, 5, 0, 0, 0, 0, 0, 0, 1]])
        self.assertEqual(h.view(NOW - 10)["history"], [])
        self.assertFalse(h.bins)

    def test_boundaries_and_severity(self):
        for i in range(6):
            with self.subTest(category=i):
                counts = [0] * 7
                self.assertEqual(threats.level(counts), "quiet")
                counts[i] = threats.WATCH[i]
                self.assertEqual(threats.level(counts), "watch")
                counts[i] = threats.HIGH[i]
                self.assertEqual(threats.level(counts), "high")
                counts[6] = 1
                self.assertEqual(threats.level(counts), "critical")

    def test_window_replay_late_writes_and_gaps(self):
        h = threats.History()
        h.accept(summary((5, 0, 0, 0, 0, 0, 0)), NOW)
        h.accept(summary((50, 0, 0, 0, 0, 0, 0)), NOW)
        self.assertEqual(h.view(NOW)["level"], "watch")
        fresh = summary(at=NOW + 5)
        fresh["buckets"] = [[NOW - 5, 6, 0, 0, 0, 0, 0, 0]]
        h.accept(fresh, NOW + 5)
        self.assertEqual(h.view(NOW + 5)["counts"][0], 6)
        self.assertEqual(h.view(NOW + 31)["state"], "stale")
        self.assertEqual(h.view(NOW + 31)["level"], "unknown")
        self.assertIsNone(h.view(NOW + 31)["counts"])
        h.accept(summary(at=NOW + 300), NOW + 300)
        self.assertEqual(h.view(NOW + 300)["level"], "quiet")
        self.assertNotIn(NOW + 90, h.bins)
        self.assertEqual(h.view(NOW + 300 + 10800)["history"], [])
        self.assertFalse(h.bins)

    def test_manual_clear_does_not_restore_old_events(self):
        h = threats.History()
        h.accept(summary((90, 0, 0, 0, 0, 0, 0)), NOW)
        h.clear(NOW + 1)
        data = summary(at=NOW + 10)
        data["buckets"] = [[NOW - 5, 90, 0, 0, 0, 0, 0, 0], [NOW + 5, 1, 0, 0, 0, 0, 0, 0]]
        h.accept(data, NOW + 10)
        self.assertEqual(h.view(NOW + 10)["counts"][0], 1)

    def test_invalid_or_unreadable_is_not_quiet(self):
        h = threats.History()
        self.assertEqual(h.view(NOW)["state"], "waiting")
        h.accept(dict(summary(), coverage=[0] * 4), NOW)
        self.assertEqual(h.view(NOW)["state"], "unreadable")
        self.assertEqual(h.view(NOW)["level"], "unknown")
        h.accept(dict(summary(at=NOW + 5), coverage=[1] * 4), NOW + 5)
        self.assertEqual(h.view(NOW + 5)["state"], "unconfirmed")
        self.assertIsNone(h.view(NOW + 5)["counts"])
        for update in (
            {"message": "extra"},
            {"coverage": [1, 2, 3, 4]},
            {"at": NOW - 100},
            {"buckets": [[NOW - 5, 1, 0, 0, 0, 0, 0, 0]] * 2},
            {"buckets": [[NOW - 5, True, 0, 0, 0, 0, 0, 0]]},
            {"buckets": [[NOW, 0, 0, 0, 0, 0, 0, 0]]},
            {"buckets": [[NOW - 5, 0, 0, 0, 0, 5, 0, 0]]},
        ):
            with self.assertRaises(ValueError):
                h.accept(dict(summary(), **update), NOW)


@patch("deploy.sync.COORDINATOR_USER", "observer")
@patch("deploy.sync.COORDINATOR_IP", "192.0.2.1")
class MonitorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.channel = Mock()
        self.channel.hosts.return_value = []
        guard = patch.dict(os.environ, EDEN_SYNC_ENABLED="1", EDEN_THREATS_ENABLED="1")
        guard.start()
        self.addCleanup(guard.stop)
        self.m = threats.Monitor(self.root, self.channel)

    def test_off_by_default_and_no_authority_over_unregistered_machines(self):
        self.assertFalse(self.m.view()["hosts"])
        with self.assertRaises(ValueError):
            self.m.change({"host": "coordinator", "action": "enable"})
        self.assertFalse(self.m.path.exists())
        self.assertFalse(self.m.workers)
        with patch.dict(os.environ, EDEN_THREATS_ENABLED="0"):
            self.assertFalse(threats.Monitor(self.root, self.channel).view()["allowed"])

    def test_settings_only_no_storage_and_stop(self):
        servers._write(self.root / ".local/coordinator/installed/release.json", {"test": 1})
        self.assertEqual(self.m.view()["hosts"]["coordinator"]["state"], "off")
        with self.assertRaises(ValueError):
            self.m.change({"host": "coordinator", "action": "enable", "target": "sample"})
        arrived = threading.Event()
        stopped = threading.Event()

        def fake(target, cancel):
            yield summary((17, 0, 0, 0, 0, 0, 0), int(time.time()) // 5 * 5)
            arrived.set()
            cancel.wait(2)
            stopped.set()

        stop = threading.Event()
        with patch.object(threats, "_stream", side_effect=fake):
            thread = threading.Thread(target=self.m.run, args=(stop,), daemon=True)
            thread.start()
            try:
                self.m.change({"host": "coordinator", "action": "enable"})
                self.assertTrue(arrived.wait(3))
                self.assertEqual(self.m.view()["hosts"]["coordinator"]["level"], "high")
                self.assertEqual(servers._read(self.m.path), {"coordinator": "installed"})
                self.assertEqual(list(self.m.path.parent.iterdir()), [self.m.path])
                self.m.change({"host": "coordinator", "action": "clear"})
                self.assertFalse(self.m.view(history="coordinator")["hosts"]["coordinator"]["history"])
                self.m.change({"host": "coordinator", "action": "disable"})
                self.assertTrue(stopped.wait(1))
                self.assertFalse(self.m.histories)
                self.assertFalse(servers._read(self.m.path))
            finally:
                stop.set()
                self.m.wake.set()
                thread.join(3)

    def test_new_profile_generation_does_not_inherit_permission(self):
        profile = {"kind": "ssh", "id": "alpha", "target": "example.invalid", "generation": "a" * 32}
        with patch.object(servers, "list_profiles", return_value=[profile]):
            self.m.change({"host": "server-alpha", "action": "enable"})
            profile["generation"] = "b" * 32
            self.assertEqual(self.m.view()["hosts"]["server-alpha"]["state"], "off")
            self.assertNotIn("example.invalid", self.m.path.read_text())

    def test_overview_excludes_history_and_detail_is_scoped(self):
        spec = ("sample", "test.invalid")
        servers = {"server-one": spec, "server-two": spec}
        now = int(time.time()) // 5 * 5
        with patch.object(self.m, "candidates", return_value=servers):
            for i, key in enumerate(servers):
                self.m.change({"host": key, "action": "enable"})
                self.m._receive(key, spec, summary((i + 1, 0, 0, 0, 0, 0, 0), now), threading.Event())
            for host in self.m.view()["hosts"].values():
                self.assertNotIn("history", host)
            detail = self.m.view(history="server-two")["hosts"]
            self.assertNotIn("history", detail["server-one"])
            self.assertEqual(detail["server-two"]["history"][-1][1], 2)
            self.m.change({"host": "server-two", "action": "disable"})
            self.assertNotIn("history", self.m.view(history="server-two")["hosts"]["server-two"])

    def test_pairing_requires_device_consent(self):
        identity = "server-node-" + "b" * 32
        self.channel.hosts.return_value = [{"id": identity, "threats_allowed": False}]
        with self.assertRaises(ValueError):
            self.m.change({"host": identity, "action": "enable"})
        self.channel.hosts.return_value[0]["threats_allowed"] = True
        self.m.change({"host": identity, "action": "enable"})
        data = summary(at=int(time.time()) // 5 * 5)
        with patch.object(threats.receiver, "remote", return_value={"frames": {"b" * 32: data}}) as invoke:
            self.m._paired(self.m._active(self.m.candidates()), threading.Event())
            invoke.assert_called_once_with({"action": "signals", "ids": ["b" * 32]})
        self.assertEqual(self.m.view()["hosts"][identity]["state"], "live")

    def test_paired_reply_cannot_repopulate_a_replaced_history(self):
        device = "c" * 32
        identity = "server-node-" + device
        self.channel.hosts.return_value = [{"id": identity, "threats_allowed": True}]
        self.m.change({"host": identity, "action": "enable"})

        def delayed(_):
            self.m.change({"host": identity, "action": "disable"})
            self.m.change({"host": identity, "action": "enable"})
            return {"frames": {device: summary((55, 0, 0, 0, 0, 0, 0), int(time.time()) // 5 * 5)}}

        with patch.object(threats.receiver, "remote", side_effect=delayed):
            self.m._paired(self.m._active(self.m.candidates()), threading.Event())
        self.assertEqual(self.m.view()["hosts"][identity]["state"], "waiting")

    def test_early_eof_immediately_retires_last_good_alarm(self):
        servers._write(self.root / ".local/coordinator/installed/release.json", {"test": 1})
        self.m.change({"host": "coordinator", "action": "enable"})
        sample = summary((55, 0, 0, 0, 0, 0, 0), int(time.time()) // 5 * 5)
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.return_value = True
        with patch.object(threats, "_stream", return_value=iter([sample])):
            self.m._watch("coordinator", self.m.candidates()["coordinator"], stop)
        self.assertEqual(self.m.view()["hosts"]["coordinator"]["state"], "stale")
        self.assertEqual(self.m.view()["hosts"]["coordinator"]["level"], "unknown")
