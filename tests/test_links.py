"""Fictional sockets only. This suite never opens a transport."""

import json
import os
import threading
import time
import unittest
from unittest.mock import patch

from deploy import links, probe, servers

KEY = "37" * 32
A = "a" * 12
B = "b" * 12


class LinksTests(unittest.TestCase):
    @patch("deploy.sync.COORDINATOR_USER", "observer")
    @patch("deploy.sync.COORDINATOR_IP", "192.0.2.1")
    def test_paired_and_ssh_reports_share_one_round_without_credentials(self):
        left = self.sample("tcp4 0 0 192.0.2.3.55444 192.0.2.1.443 ESTABLISHED")
        right = self.sample("TCP 192.0.2.1:443 192.0.2.3:55444 ESTABLISHED")
        node = "c" * 32
        paired = {"key": KEY, "at": int(time.time()), "flows": {node: left}}
        hosts = [{"id": "coordinator"}, {"id": "server-node-" + node, "source": "paired"}]
        with (
            patch.object(servers, "list_profiles", return_value=[]),
            patch.object(servers, "_remote", return_value=right) as read,
        ):
            result = links.collect(None, hosts, installed=True, paired=paired)
            self.assertEqual(len(result["links"]), 1)
            self.assertEqual(result["links"][0]["b"]["host"], hosts[1]["id"])
            self.assertNotIn(KEY, json.dumps(result))
            self.assertEqual(read.call_args.kwargs["connection_sample"][0], KEY)
            paired["at"] -= links.TTL
            self.assertFalse(links.collect(None, hosts, installed=True, paired=paired)["links"])

    def sample(self, line, key=KEY):
        with (
            patch.object(probe, "_tool", return_value="/sample"),
            patch.dict(os.environ, SSH_CONNECTION=""),
        ):
            return probe.connection_sample(key, {}, family="Darwin", runner=lambda _: line)

    def test_match_reciprocal_tcp_only_no_endpoint_disclosure(self):
        left = self.sample("tcp4 0 0 192.0.2.3.55444 192.0.2.1.443 ESTABLISHED")
        right = self.sample("TCP 192.0.2.1:443 192.0.2.3:55444 ESTABLISHED")
        for value in (left, right):
            self.assertNotIn("192.0.2", json.dumps(value))
            self.assertNotIn("55444", json.dumps(value))
        reports = {"vps": links._report(left, KEY, {}), "pi": links._report(right, KEY, {})}
        graph = links.combine(reports, 1800000001)
        self.assertEqual(
            graph["links"],
            [{"a": {"host": "pi", "instance": ""}, "b": {"host": "vps", "instance": ""}, "count": 1}],
        )
        self.assertNotIn(left["sockets"][0][0], json.dumps(graph))
        self.assertFalse(links.combine({"pi": reports["pi"]}, 1)["links"])
        self.assertFalse(links.combine({"pi": reports["pi"], "vps": reports["pi"]}, 1)["links"])
        self.assertFalse(links.combine(dict(reports, other=reports["pi"]), 1)["links"])
        with self.assertRaises(ValueError):
            links._report(left, "01" * 32, {})

    def test_proc_and_nonlinux_edge_cases(self):
        lines = [
            "3: 030200C0:D894 010200C0:01BB 01",
            "3: 030200C0:D894 010200C0:01BB 0A",
            "3: broken bad 01",
        ]
        self.assertEqual(list(probe._established(lines)), [(("192.0.2.3", 55444), ("192.0.2.1", 443))])
        for line in [
            "tcp4 0 0 127.0.0.1.443 192.0.2.3.55444 ESTABLISHED",
            "tcp4 0 0 192.0.2.1.443 192.0.2.3.55444 LISTEN",
            "udp4 0 0 192.0.2.1.443 192.0.2.3.55444 ESTABLISHED",
        ]:
            self.assertFalse(self.sample(line)["sockets"])
        line = "tcp6 0 0 2001:db8::1.2345 2001:db8::2.45678 ESTABLISHED"
        self.assertEqual(len(self.sample(line)["sockets"]), 1)
        with (
            patch.object(probe, "_tool", return_value="/sample"),
            patch.dict(os.environ, SSH_CONNECTION="2001:db8::2 45678 2001:db8::1 2345"),
        ):
            self.assertFalse(
                probe.connection_sample(KEY, {}, family="Darwin", runner=lambda _: line)["sockets"]
            )

    def test_network_membership_separate_from_connections(self):
        instances = {"docker": [A, B]}

        def runner(args):
            self.assertIn("inspect", args)
            self.assertNotIn("Env", str(args))
            return "\n".join(f"{i * 5}aaaa 0 {'d' * 64}" for i in [A, B])

        with patch.object(probe, "_engine_argv", return_value=["docker"]):
            raw = probe.connection_sample(KEY, instances, family="other", runner=runner)
        report = links._report(raw, KEY, instances)
        graph = links.combine({"pi": report}, 1)
        self.assertEqual(graph["networks"], [{"host": "pi", "instances": [A, B]}])
        self.assertEqual(graph["links"], [])
        self.assertEqual(graph["coverage"], [{"host": "pi", "state": "partial"}])
        self.assertNotIn("d" * 64, json.dumps(raw))
        with self.assertRaises(ValueError):
            links._report(raw, KEY, {"docker": [A]})
        for item in (["x", 0, ""], ["e" * 32, 3, A], ["e" * 32, 1, "other"]):
            with self.assertRaises(ValueError):
                links._report(dict(raw, sockets=[item], tables=1), KEY, instances)

    def test_distinct_workloads_even_on_same_host(self):
        sockets = {("1", 0, A), ("1", 1, B), ("2", 1, A), ("2", 0, B), ("3", 0, A), ("3", 1, A)}
        edges = links.combine({"vps": ("observed", sockets, [])}, 1)["links"]
        self.assertEqual(len(edges), 1)
        self.assertEqual(edges[0]["count"], 2)
        self.assertEqual(edges[0]["a"]["instance"], A)

    def test_only_registered_online_hosts_and_failure_isolation(self):
        fixtures = [
            {"id": "pi", "kind": "ssh"},
            {"id": "other", "kind": "ssh"},
            {"id": "archive", "kind": "offline"},
        ]
        hosts = [{"id": "server-" + v["id"]} for v in fixtures] + [{"id": "coordinator"}, {"id": "other"}]

        def read(profile, *_):
            if profile["id"] == "pi":
                raise OSError("private")
            return ("observed", [], [])

        with (
            patch.object(servers, "list_profiles", return_value=fixtures),
            patch.object(links, "_read", side_effect=read) as observer,
        ):
            result = links.collect(None, hosts, installed=False)
            self.assertEqual(observer.call_count, 2)
            self.assertEqual(
                result["coverage"],
                [
                    {"host": "server-other", "state": "observed"},
                    {"host": "server-pi", "state": "unavailable"},
                ],
            )

    def test_deadline_retains_pair_rejects_late_reports_and_bounds_workers(self):
        profiles = [{"kind": "ssh", "id": str(i)} for i in range(16)]
        hosts = [{"id": "server-" + p["id"]} for p in profiles]
        released = threading.Event()
        self.addCleanup(released.set)
        seen = set()

        def sample(profile, key, instances, deadline):
            seen.add(threading.current_thread())
            if profile["id"] in {"0", "1"}:
                return "observed", {("1" * 32, int(profile["id"]), "")}, []
            released.wait(2)
            return "observed", {("1" * 32, 1, "")}, []

        with (
            patch.object(servers, "list_profiles", return_value=profiles),
            patch.object(links, "_read", sample),
        ):
            start = time.monotonic()
            result = links.collect(None, hosts, deadline=start + 0.1)
            for _ in range(3):
                links.collect(None, hosts, deadline=time.monotonic() + 0.02)
            released.set()
            self.assertLess(time.monotonic() - start, 1)
            self.assertLessEqual(len(seen), 4)
            self.assertEqual(len(result["links"]), 1)
            self.assertEqual(sum(r["state"] == "unavailable" for r in result["coverage"]), 14)
            self.assertEqual(links.combine({}, result["at"])["ttl"], links.TTL)

    def test_probe_inherits_time_left_and_paired_failure_is_visible(self):
        with patch.object(servers, "_remote", return_value={}) as remote, self.assertRaises(ValueError):
            links._read({"kind": "ssh"}, KEY, {}, time.monotonic() + 0.5)
        self.assertTrue(0 < remote.call_args.kwargs["timeout"] <= 0.5)
        with patch.object(servers, "list_profiles", return_value=[]):
            result = links.collect(None, [{"id": "test", "source": "paired"}])
            self.assertEqual(result["coverage"], [{"host": "test", "state": "unavailable"}])

    def test_waiting_for_paired_receiver_consumes_budget_without_dispatch(self):
        from deploy.receiver import Channel

        channel = Channel(None)
        with (
            patch.object(channel, "enabled", return_value=True),
            channel.lock,
            patch("deploy.receiver.remote") as call,
        ):
            with self.assertRaises(TimeoutError):
                channel.sync(observe=True, deadline=time.monotonic() + 0.01)
            call.assert_not_called()
        profiles = [{"kind": "ssh", "id": str(i)} for i in range(3)]
        hosts = [{"id": "server-" + p["id"]} for p in profiles]
        with (
            patch.object(servers, "list_profiles", return_value=profiles),
            patch.object(links, "_read") as read,
        ):
            result = links.collect(None, hosts, deadline=time.monotonic() - 1)
            read.assert_not_called()
            self.assertEqual(result["skipped"], [row["id"] for row in hosts])
            self.assertTrue(all(row["state"] == "unavailable" for row in result["coverage"]))

    def test_expiry_disable_and_session_interest(self):
        with patch.dict(os.environ, EDEN_SYNC_ENABLED="1", EDEN_LINKS_ENABLED="1"):
            monitor = links.Monitor(None, None)
            self.assertEqual(monitor.visible_until, 0)
            monitor.latest = links.combine({}, 100)
            with patch.object(links.time, "time", return_value=120):
                self.assertEqual(monitor.view()["state"], "sampled")
                self.assertTrue(monitor.wake.is_set())
            with patch.object(links.time, "time", return_value=145):
                self.assertEqual(monitor.view()["state"], "expired")
        with patch.dict(os.environ, EDEN_LINKS_ENABLED="0"):
            monitor = links.Monitor(None, None)
            self.assertEqual(monitor.view()["state"], "disabled")
            self.assertFalse(monitor.wake.is_set())
