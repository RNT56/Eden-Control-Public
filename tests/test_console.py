"""Console boundary tests use only a temporary loopback HTTP service."""

import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from console.server import ConsoleServer, clean, bounded, Evidence


class ResponseTransportTests(unittest.TestCase):
    def test_browser_metadata_is_optional_and_independent_of_log_name(self):
        from console.evidence import _browser_metadata

        for log in (b"Plain observation", b'{"browser":', b'{"browser":null}', b'{"unrelated":true}'):
            with self.subTest(log=log):
                self.assertEqual(_browser_metadata(log), {})
        details = {"environments": ["a", "b"]}
        for record in (details, {"browser": details}):
            self.assertEqual(_browser_metadata(json.dumps(record).encode()), details)

    def test_browser_disconnect_closes_response_without_retry(self):
        from console.server import Handler
        from unittest.mock import Mock

        for stage in ("end_headers", "write"):
            for error in (BrokenPipeError, ConnectionResetError):
                with self.subTest(stage=stage, error=error):
                    handler = Handler.__new__(Handler)
                    handler.send_response = Mock()
                    handler.send_header = Mock()
                    handler.end_headers = Mock()
                    handler.wfile = Mock()
                    handler.close_connection = False
                    if stage == "end_headers":
                        handler.end_headers.side_effect = error()
                    else:
                        handler.wfile.write.side_effect = error()
                    handler.response(200, {"ok": True})
                    self.assertTrue(handler.close_connection)
                    handler.send_response.assert_called_once_with(200)
                    if stage == "end_headers":
                        handler.wfile.write.assert_not_called()
                    else:
                        handler.wfile.write.assert_called_once()

    def test_other_response_failures_remain_visible(self):
        from console.server import Handler
        from unittest.mock import Mock

        handler = Handler.__new__(Handler)
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.wfile = Mock()
        handler.wfile.write.side_effect = OSError("transport unavailable")
        with self.assertRaises(OSError):
            handler.response(200, {"ok": True})


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        from tests.connections import install

        install(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "console/static").mkdir(parents=True)
        (self.root / "console/static/index.html").write_text("<main>Private console</main>")
        (self.root / "console/static/test.js").write_text("export const ok=true;")
        self.now = 1000
        self.server = ConsoleServer(
            self.root, port=0, bootstrap_token="private-test-fragment", clock=lambda: self.now
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.shutdown)
        self.cookie = None
        self.csrf = None

    def shutdown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(self, method, path, body=None, headers=None):
        h = {"Host": self.server.origin.removeprefix("http://")}
        if self.cookie:
            h["Cookie"] = self.cookie
        if method == "POST":
            h.update({"Origin": self.server.origin, "Content-Type": "application/json"})
        if headers:
            h.update(headers)
        if body is not None and not isinstance(body, (str, bytes)):
            body = json.dumps(body)
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            conn.request(method, path, body=body, headers=h)
            response = conn.getresponse()
            data = response.read()
            return response.status, dict(response.getheaders()), data
        finally:
            conn.close()

    def login(self):
        status, headers, data = self.request("POST", "/api/session", {"token": "private-test-fragment"})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        self.cookie = headers["Set-Cookie"].split(";")[0]
        self.csrf = json.loads(data)["csrf"]

    def test_approval_boundary_rechecks_session_and_never_prompts_for_emergency_stop(self):
        self.login()
        self.server.require_approvals = True
        headers = {"X-Eden-CSRF": self.csrf}
        with patch.object(self.server, "action", return_value={"ok": True}) as dispatch:
            op = {"action": "approve-stage", "mission_id": "m"}
            code, _, body = self.request("POST", "/api/action", op, headers)
            self.assertEqual(code, 403)
            self.assertEqual(json.loads(body)["approval"], "denied")
            dispatch.assert_not_called()
            with patch("console.touch.authorize") as sign:
                self.assertEqual(self.request("POST", "/api/action", op)[0], 403)
                self.assertEqual(
                    self.request("POST", "/api/action", {"action": "emergency-stop"}, headers)[0], 200
                )
                sign.assert_not_called()
                self.assertEqual(self.request("POST", "/api/action", op, headers)[0], 200)
                sign.assert_called_once()
                sign.side_effect = lambda *a: self.server.sessions.clear()
                self.assertEqual(self.request("POST", "/api/action", op, headers)[0], 401)
                self.assertEqual(dispatch.call_count, 2)

    def test_minimal_pause_during_concurrent_settings_reads_avoids_full_history(self):
        from concurrent.futures import ThreadPoolExecutor
        from benchmarks.projects import fixture

        fixture(self.root)
        self.login()
        start = threading.Barrier(3, timeout=5)

        def exercise(write):
            start.wait()
            for _ in range(10):
                if write:
                    response = self.request(
                        "POST",
                        "/api/action",
                        dict(action="pause", repository="*", role="*"),
                        {"Prefer": "return=minimal", "X-Eden-CSRF": self.csrf},
                    )
                else:
                    response = self.request("GET", "/api/tool?settings")
                code, _, body = response
                self.assertEqual(code, 200, body[:100])
                self.assertLess(len(body), 50000)
                data = json.loads(body)
                if write:
                    self.assertTrue(data["ok"], data)
                    self.assertNotIn("snapshot", data)
                else:
                    self.assertNotIn("lessons", data["control"])

        with (
            patch("orchestration.storage.read", side_effect=AssertionError),
            ThreadPoolExecutor(max_workers=3) as pool,
        ):
            list(pool.map(exercise, [True, False, False]))
        view = self.server.control()
        self.assertEqual(view["controls"]["version"], 10)
        self.assertEqual(len(view["events"]), 10)
        self.assertEqual(len(view["lessons"]), 10000)

    def test_authenticated_reads_reject_unknown_parameters(self):
        self.login()
        self.assertEqual(self.request("GET", "/api/projects/status")[0], 200)
        for path in [
            "/api/tool?unknown",
            "/api/projects/status?invalid",
            "/api/projects/memory",
            "/api/connections?other",
        ]:
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path)[0], 404)
        for query in ["a=1", "revision=no", "revision=" + "a" * 24 + "&workload=q&workload=w"]:
            with self.subTest(query=query):
                self.assertEqual(self.request("GET", "/api/observation?" + query)[0], 422)

    def test_private_project_endpoints_do_not_expand_missions(self):
        from tests.test_projects import seed

        seed(self.root, count=2)
        memory = "/api/projects/memory?project=sample"
        for path in [memory, "/api/projects/status", "/api/tool?projects"]:
            self.assertEqual(self.request("GET", path)[0], 401)
        self.login()
        with patch.object(self.server, "control", side_effect=AssertionError):
            _, headers, raw = self.request("GET", "/api/tool?projects")
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertNotIn(b"Trial 1", raw)
            self.assertEqual(json.loads(raw)["catalog"]["projects"]["sample"]["memory"], {"pending": 2})
            self.assertEqual(json.loads(self.request("GET", memory)[2])["total"], 2)
        self.assertEqual(self.request("GET", memory + "&q=A&q=B")[0], 422)
        self.assertEqual(self.request("POST", "/api/projects/refresh", {})[0], 403)
        headers = {"X-Eden-CSRF": self.csrf}
        with patch.object(self.server.projects.sync, "start", return_value={"state": "running"}) as start:
            self.assertEqual(
                self.request("POST", "/api/projects/refresh", {"project": "other"}, headers)[0], 404
            )
            self.assertEqual(self.request("POST", "/api/projects/refresh", {}, headers)[0], 200)
            start.assert_called_once_with()

    def test_site_changes_private_post_only_same_origin_and_csrf(self):
        path = "/api/projects/availability"
        req = dict(action="review", project="shop", target="online")
        with patch.object(self.server.site_control, "request", return_value={"ticket": "preview"}) as site:
            self.assertEqual(self.request("POST", path, req)[0], 401)
            self.login()
            headers = {"X-Eden-CSRF": self.csrf}
            self.assertEqual(self.request("GET", path)[0], 404)
            self.assertEqual(self.request("POST", path, req)[0], 403)
            invalid = dict(headers, Origin="https://invalid.example")
            self.assertEqual(self.request("POST", path, req, invalid)[0], 403)
            self.assertEqual(self.request("POST", path + "?target=other", req, headers)[0], 404)
            site.assert_not_called()
            self.assertEqual(self.request("POST", path, req, headers)[0], 200)
            site.assert_called_once()
        with patch("console.site_provider.change") as change:
            request = dict(action="confirm", ticket="unknown", phrase="ONLINE shop")
            self.assertEqual(self.request("POST", path, request, headers)[0], 422)
            change.assert_not_called()

    def test_sites_require_session_csrf_and_no_client_targets(self):
        path = "/api/projects/sites"
        self.assertEqual(self.request("POST", path, {})[0], 401)
        self.login()
        self.assertEqual(self.request("POST", path, {})[0], 403)
        headers = {"X-Eden-CSRF": self.csrf}
        with patch.object(self.server.projects, "site_status", return_value={"running": True}) as start:
            self.assertEqual(self.request("POST", path, {"url": "other"}, headers)[0], 404)
            self.assertEqual(self.request("POST", path + "?project=other", {}, headers)[0], 404)
            self.assertEqual(self.request("POST", path, {}, headers)[0], 200)
            start.assert_called_once_with(start=True)

    def test_incremental_overview_details_expiry_and_permission_changes(self):
        from deploy import servers
        from tests.test_servers import discovery

        route = "/api/state?view=overview"
        self.assertEqual(self.request("GET", route)[0], 401)
        self.login()
        sample = discovery(containers=True)
        sample["at"] = int(time.time())
        for row in sample["engines"][0]["containers"]:
            row["started_at"] = sample["at"] - row["age_seconds"]
        profile = servers.add(self.root, "one", "Test", kind="offline", first_observation=sample)
        servers.add(self.root, "two", "Other", kind="local")
        with (
            patch("coordinator.reliability.summary", side_effect=AssertionError),
            patch.object(self.server.evidence, "state", side_effect=AssertionError),
        ):
            status, headers, raw = self.request("GET", route)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        body = json.loads(raw)
        self.assertNotIn("host", body)
        one, two = body["hosts"]
        self.assertEqual(one["id"], body["default_host"])
        self.assertEqual(len(one["samples"]), 1)
        self.assertNotIn("services", one)
        self.assertNotIn("generation", raw.decode())
        detail = "/api/observation?revision=" + one["revision"]
        self.assertEqual(json.loads(self.request("GET", detail)[2])["host"]["at"], one["at"])
        row = one["fleet"]["rows"][0]
        self.assertIn(
            "limits", json.loads(self.request("GET", detail + "&workload=" + row[0])[2])["workload"]
        )
        known = route + "&known=" + one["revision"] + "," + two["revision"]
        with patch.object(servers, "_host", side_effect=AssertionError):
            cached = json.loads(self.request("GET", known)[2])
            self.assertTrue(all(h["unchanged"] for h in cached["hosts"]))
        with patch("time.time", return_value=one["at"] + servers.MAX_AGE + 1):
            expired = json.loads(self.request("GET", known)[2])
            self.assertEqual(expired["hosts"][0]["health"], "stale")
        path = servers._records(servers._root(self.root), profile) / "snapshot.json"
        path.chmod(0o644)
        changed = json.loads(self.request("GET", known)[2])
        self.assertEqual(changed["hosts"][0]["health"], "unavailable")
        self.assertTrue(changed["hosts"][1]["unchanged"])
        self.assertEqual(self.request("GET", detail)[0], 404)
        servers.remove(self.root, "one")
        self.assertEqual(len(json.loads(self.request("GET", known)[2])["hosts"]), 1)

    def test_simultaneous_tabs_share_one_projection_and_expire_on_failure(self):
        from concurrent.futures import ThreadPoolExecutor
        from deploy import servers
        from tests.test_servers import discovery

        sample = discovery()
        sample["at"] = int(time.time())
        profile = servers.add(self.root, "one", "Test", kind="local", first_observation=sample)
        with patch.object(servers, "_host", wraps=servers._host) as read:
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _: json.loads(self.server.overview.encode()), range(16)))
            self.assertEqual(read.call_count, 1)
        (revision,) = {result["hosts"][0]["revision"] for result in results}
        path = servers._records(servers._root(self.root), profile)
        servers._failure(path, "failed", time.time_ns())
        changed = json.loads(self.server.overview.encode({revision}))["hosts"][0]
        self.assertTrue(changed["refresh_failed"])
        self.assertEqual(changed["sample_health"], "healthy")
        self.assertNotEqual(changed["revision"], revision)
        with self.assertRaises(FileNotFoundError):
            self.server.overview.detail(revision)

    def test_stale_paired_inspector_remains_bound_until_revocation(self):
        self.login()
        channel = self.server.setup.channel
        channel.devices = {
            "a": dict(
                id="server-node-a",
                hostname="Device",
                health="healthy",
                source="paired",
                at=int(time.time()) - 901,
                checks={"observation": {"status": "pass"}},
            )
        }
        with patch.object(channel, "enabled", return_value=True):
            host = json.loads(self.request("GET", "/api/state?view=overview")[2])["hosts"][0]
            self.assertEqual(host["health"], "stale")
            link = "/api/observation?revision=" + host["revision"]
            self.assertEqual(self.request("GET", link)[0], 200)
            channel.devices.clear()
            self.assertEqual(self.request("GET", link)[0], 404)

    def test_overview_redaction_and_source_replacement(self):
        from deploy import servers

        self.login()
        path = self.root / ".local/coordinator/live.json"
        path.parent.mkdir(parents=True)
        path.parent.chmod(0o700)
        servers._write(path, {"hostname": "ghp_" + "Z" * 24, "password": "no", "health": "healthy"})
        route = "/api/state?view=overview"
        body = json.loads(self.request("GET", route)[2])
        host = body["hosts"][0]
        self.assertEqual(host["hostname"], "[redacted]")
        self.assertNotIn("password", host)
        revision = host["revision"]
        self.assertNotIn(b'"no"', self.request("GET", "/api/observation?revision=" + revision)[2])
        servers._write(path, {"hostname": "replaced", "health": "healthy"})
        changed = json.loads(self.request("GET", route + "&known=" + revision)[2])
        self.assertEqual(changed["hosts"][0]["hostname"], "replaced")
        self.assertEqual(self.request("GET", "/api/observation?revision=" + revision)[0], 404)
        self.assertEqual(self.request("GET", route + "&known=bad")[0], 404)

    def test_replay_index_checks_only_page_and_selected_trial(self):
        def read(instance):
            name = instance.trial
            if name == "0" * 32:
                raise ValueError("unavailable")
            return dict(
                trial=name, attempt="b" * 32, candidate="d" * 40, summary_digest="e" * 64, fresh=False
            ), {}

        for count in (1, 100, 1000):
            ids = [f"{i:032x}" for i in range(count)]
            selected = Evidence(self.root, ids[-1])
            with (
                patch.object(selected, "trials", return_value=ids),
                patch.object(Evidence, "load", autospec=True, side_effect=read) as load,
            ):
                page = selected.state(index=True, offset=0)
                self.assertEqual(len(page["trials"]), min(len(ids), 10) - 1)
                self.assertLessEqual(load.call_count, 11)
                self.assertEqual(page["trial_page"]["more"], count > 10)
                if count > 10:
                    last = selected.state(index=True, offset=count - 10)
                    self.assertFalse(last["trial_page"]["more"])
                    self.assertEqual(last["trials"][-1]["trial"], ids[-1])
                    self.assertFalse(last["trials"][-1]["fresh"])

    def test_exact_mission_trial_expiry_and_changed_artifacts(self):
        from tests.console_fixtures import make_trial
        from orchestration import rehearsal
        from verifier.evidence import digest

        self.login()
        (self.root / "pilot").mkdir()
        (self.root / "pilot/example.patch").write_text("fixture")
        at = int(time.time())
        first = make_trial(self.root, "1" * 32, at)
        second = make_trial(self.root, "2" * 32, at)
        incomplete = self.root / ".local/trials" / ("3" * 32)
        incomplete.mkdir()
        (incomplete / "summary.json").write_text(json.dumps(first))
        self.assertNotIn(incomplete.name, self.server.evidence.trials())
        missing = self.request("GET", "/api/evidence?trial=" + incomplete.name)
        self.assertFalse(json.loads(missing[2])["available"])
        self.assertTrue(json.loads(self.request("GET", "/api/evidence")[2])["integrity"]["verified"])
        route = "/api/evidence?index=1&trial=" + "1" * 32
        response = json.loads(self.request("GET", route)[2])
        self.assertEqual(len(response["trials"]), 2)
        self.assertEqual(response["attempt"], first["positive"]["attempt"])
        self.assertNotEqual(response["attempt"], second["positive"]["attempt"])
        summary = self.root / ".local/trials" / ("1" * 32) / "summary.json"
        binding = dict(
            trial="1" * 32,
            summary=digest(summary.read_bytes()),
            base=first["base"],
            candidate=first["candidate"],
            patch=first["patch"]["digest"],
            positive=first["positive"]["proof"],
            negative=first["negative"]["proof"],
        )
        mission = dict(
            id="c" * 32,
            repository="example/sample-web",
            objective=rehearsal.OBJECTIVE,
            stages=[
                dict(role=r, scope=rehearsal._scope(binding) + "\n" + rehearsal.SCOPES[r])
                for r in rehearsal.ROLES
            ],
        )
        with (
            patch.multiple(
                rehearsal, HEAD=binding["candidate"], BASE=binding["base"], PATCH=binding["patch"]
            ),
            patch.object(self.server, "control", return_value={"missions": [mission]}),
        ):
            link = "/api/evidence?mission=" + mission["id"]
            self.assertEqual(
                json.loads(self.request("GET", link)[2])["attempt"], first["positive"]["attempt"]
            )
            mission["stages"][0]["scope"] += "edited"
            self.assertEqual(self.request("GET", link)[0], 404)
        with patch("time.time", return_value=at + 8 * 86400):
            self.assertFalse(json.loads(self.request("GET", route)[2])["fresh"])
        file_url = response["diff"]["url"]
        self.assertEqual(self.request("GET", file_url)[2], b"fixture")
        summary.write_bytes(summary.read_bytes() + b" ")
        self.assertEqual(self.request("GET", file_url)[0], 422)
        self.assertEqual(self.request("GET", "/api/evidence?trial=../other")[0], 422)
        self.assertEqual(self.request("GET", route + "&trial=" + "2" * 32)[0], 422)
        summary.unlink()
        self.assertFalse(json.loads(self.request("GET", route)[2])["available"])

    def test_fragment_exchange_is_one_use_and_session_expires(self):
        self.assertEqual(self.request("GET", "/api/state")[0], 401)
        self.login()
        self.assertEqual(self.request("POST", "/api/session", {"token": "private-test-fragment"})[0], 401)
        self.assertEqual(self.request("GET", "/api/session")[0], 200)
        self.now += 28801
        self.assertEqual(self.request("GET", "/api/session")[0], 401)

    def test_bootstrap_lifetime_and_foreign_origin_and_host_are_rejected(self):
        for headers in (
            {"Origin": "https://evil.invalid"},
            {"Host": "evil.invalid"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            self.assertEqual(
                self.request("POST", "/api/session", {"token": "private-test-fragment"}, headers)[0], 403
            )
        self.now += 301
        self.assertEqual(self.request("POST", "/api/session", {"token": "private-test-fragment"})[0], 401)

    def test_csrf_and_authenticated_actor_are_enforced(self):
        self.login()
        with patch.object(self.server, "action", return_value={"ok": True}) as action:
            payload = {"action": "pause", "actor": "injected"}
            self.assertEqual(self.request("POST", "/api/action", payload)[0], 403)
            status, _, _ = self.request("POST", "/api/action", payload, {"X-Eden-CSRF": self.csrf})
            self.assertEqual(status, 200)
            self.assertNotEqual(action.call_args.args[0]["actor"], "injected")
        self.assertEqual(self.request("POST", "/api/logout", {}, {"X-Eden-CSRF": self.csrf})[0], 200)
        self.assertEqual(self.request("GET", "/api/session")[0], 401)

    def test_connection_and_setup_routes_require_local_authentication(self):
        for path in ("/api/servers", "/api/connections"):
            self.assertEqual(self.request("GET", path)[0], 401)
        self.login()
        for path in ("/api/servers", "/api/connections"):
            self.assertEqual(self.request("GET", path)[0], 200)
        self.assertEqual(self.request("POST", "/api/servers", {"action": "status"})[0], 403)
        header = {"X-Eden-CSRF": self.csrf}
        self.assertEqual(self.request("POST", "/api/servers", {"action": "status"}, header)[0], 200)
        self.assertEqual(self.request("POST", "/api/servers", {"action": "create"}, header)[0], 422)
        self.assertEqual(self.request("POST", "/api/servers?x", {"action": "status"}, header)[0], 404)

    def test_threat_routes_require_session_csrf_and_registered_target(self):
        path = "/api/threats"
        request = {"action": "enable", "host": "coordinator"}
        self.assertEqual(self.request("GET", path)[0], 401)
        self.login()
        self.assertEqual(self.request("POST", path, request)[0], 403)
        self.assertEqual(self.request("GET", path)[0], 200)
        self.assertEqual(self.request("GET", path + "?x")[0], 404)
        header = {"X-Eden-CSRF": self.csrf}
        self.assertEqual(self.request("POST", path, request, header)[0], 422)
        self.assertEqual(self.request("POST", path, dict(request, command="ignored"), header)[0], 422)
        self.assertFalse(self.server.threats.path.exists())

    def test_mitigations_are_local_authenticated_and_bound_to_registered_islands(self):
        path = "/api/mitigation"
        body = {"action": "check", "host": "server-sample"}
        self.assertEqual(self.request("POST", path, body)[0], 401)
        self.login()
        self.assertEqual(self.request("POST", path, body)[0], 403)
        headers = {"X-Eden-CSRF": self.csrf}
        self.assertEqual(self.request("GET", path)[0], 404)
        self.assertEqual(self.request("POST", path, body, headers)[0], 422)
        self.server.mitigations.enabled = self.server.threats.allowed = True
        self.server.threats.candidates = lambda: {"server-sample": ("1", "test.invalid")}
        self.assertEqual(self.request("POST", path, dict(body, command="shell"), headers)[0], 422)
        self.assertEqual(self.request("POST", path + "?x", body, headers)[0], 404)
        self.assertEqual(self.request("POST", path, body, headers)[0], 200)
        data = json.loads(self.request("GET", "/api/threats")[2])
        self.assertEqual(data["hosts"]["server-sample"]["defense"]["state"], "checking")
        self.assertFalse(self.server.threats.path.exists())

    def test_response_controls_require_a_private_session_csrf_and_a_fresh_signal(self):
        body = {"action": "review", "host": "coordinator", "change": "hold"}
        path = "/api/response"
        (self.root / "docs").mkdir()
        (self.root / "docs/response.md").write_text("Local recovery")
        self.assertEqual(self.request("GET", path + "/guide")[0], 401)
        self.assertEqual(self.request("POST", path, body)[0], 401)
        self.login()
        self.assertEqual(self.request("POST", path, body)[0], 403)
        headers = {"X-Eden-CSRF": self.csrf}
        self.assertEqual(self.request("POST", path, body, headers)[0], 422)
        self.assertEqual(self.request("POST", path, dict(body, command="shell"), headers)[0], 422)
        self.assertEqual(self.request("POST", path + "?x", body, headers)[0], 404)
        self.assertEqual(self.request("GET", path + "/guide?file=another")[0], 404)
        status, h, raw = self.request("GET", path + "/guide")
        self.assertEqual((status, raw), (200, b"Local recovery"))
        self.assertIn("text/plain", h["Content-Type"])
        self.assertFalse(json.loads(self.request("GET", "/api/threats")[2])["setup_hold"])

    def test_history_query_is_authenticated_and_single_host_only(self):
        path = "/api/threats?history="
        self.assertEqual(self.request("GET", path + "coordinator")[0], 401)
        self.login()
        with patch.object(self.server.threats, "view", return_value={"hosts": {}}) as view:
            for key in ["coordinator", "server-sample-a", "server-node-" + "b" * 32]:
                self.assertEqual(self.request("GET", path + key)[0], 200)
                view.assert_called_with(history=key)
            for key in ["", "all", "server-a&history=server-b", "server-../a", "server-" + "x" * 49]:
                self.assertEqual(self.request("GET", path + key)[0], 404)
            self.assertEqual(view.call_count, 3)

    def test_operator_response_drives_the_real_setup_boundary(self):
        self.login()
        headers = {"X-Eden-CSRF": self.csrf}
        monitor = self.server.threats
        spec = ("sample", "test.invalid")
        key = "server-sample"
        monitor.candidates = lambda: {key: spec}
        monitor.allowed = True
        monitor.choices = {key: spec[0]}
        monitor.view()
        now = int(time.time()) // 5 * 5
        monitor.histories[key, spec].accept(
            {
                "coverage": [2, 0, 0, 0],
                "limited": False,
                "at": now,
                "buckets": [[now - 5, 20, 0, 0, 0, 0, 0, 0]],
            },
            now,
        )

        def act(change):
            payload = {"action": "review", "host": "" if change == "release" else key, "change": change}
            status, _, raw = self.request("POST", "/api/response", payload, headers)
            self.assertEqual(status, 200)
            confirm = {"action": "confirm", "ticket": json.loads(raw)["ticket"]}
            self.assertEqual(self.request("POST", "/api/response", confirm, headers)[0], 200)
            self.assertEqual(self.request("POST", "/api/response", confirm, headers)[0], 422)
            return json.loads(self.request("GET", "/api/threats")[2])

        self.assertIn("early_until", act("early")["hosts"][key])
        self.assertNotIn("early_until", act("normal")["hosts"][key])
        self.assertGreater(act("hold")["setup_hold"], now)
        review = {
            "action": "review",
            "values": {"kind": "ssh", "target": "sample-vps", "label": "Test", "labels": False},
        }
        self.assertEqual(self.request("POST", "/api/servers", review, headers)[0], 422)
        self.assertEqual(act("release")["setup_hold"], 0)
        with patch.dict("os.environ", EDEN_SYNC_ENABLED="1"):
            self.assertEqual(self.request("POST", "/api/servers", review, headers)[0], 200)
        self.assertFalse(monitor.path.exists())

    def test_hosted_setup_uses_only_the_activated_session_and_no_provider_secret_in_http(self):
        from console.server import OperatorSocket, operator_link

        self.login()
        old_cookie = self.cookie
        control = OperatorSocket(self.server)
        thread = threading.Thread(target=control.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(control.server_close)
        self.addCleanup(control.shutdown)
        fictional = "test-only-session-provider-material"
        link = operator_link(self.root, fictional)
        self.assertNotIn(fictional, link)
        status, headers, raw = self.request("POST", "/api/session", {"token": link.split("#token=")[1]})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["launchHosted"])
        self.assertNotIn(fictional, raw.decode())
        csrf = json.loads(raw)["csrf"]
        self.assertFalse(json.loads(self.request("GET", "/api/servers")[2])["hostinger"])
        self.cookie = headers["Set-Cookie"].split(";")[0]
        self.assertNotEqual(self.cookie, old_cookie)
        data = self.request("GET", "/api/servers")[2]
        self.assertTrue(json.loads(data)["hostinger"])
        self.assertNotIn(fictional, data.decode())
        self.assertEqual(
            self.request("POST", "/api/servers", {"action": "disconnect"}, {"X-Eden-CSRF": csrf})[0], 200
        )
        self.assertFalse(json.loads(self.request("GET", "/api/servers")[2])["hostinger"])

    def test_bounded_json_and_fixed_routes(self):
        self.login()
        self.assertEqual(
            self.request("POST", "/api/action", "{" * 65537, {"X-Eden-CSRF": self.csrf})[0], 413
        )
        self.assertEqual(self.request("POST", "/api/action", "[]", {"X-Eden-CSRF": self.csrf})[0], 422)
        self.assertEqual(self.request("POST", "/api/shell", {}, {"X-Eden-CSRF": self.csrf})[0], 404)

    def test_operator_launcher_scopes_each_provider_and_cannot_activate_receiver(self):
        from console.server import OperatorSocket, operator_link

        control = OperatorSocket(self.server)
        threading.Thread(target=control.serve_forever, daemon=True).start()
        self.addCleanup(control.server_close)
        self.addCleanup(control.shutdown)
        for vendor in ("hetzner", "digitalocean", "vultr"):
            fictional = "fixture-only-" + vendor
            link = operator_link(self.root, fictional, vendor)
            self.assertNotIn(fictional, link)
            status, headers, raw = self.request("POST", "/api/session", {"token": link.split("#token=")[1]})
            self.assertEqual(status, 200)
            self.cookie = headers["Set-Cookie"].split(";")[0]
            csrf = {"X-Eden-CSRF": json.loads(raw)["csrf"]}
            data = self.request("GET", "/api/servers")[2]
            self.assertEqual(json.loads(data)["vendor"], vendor)
            self.assertFalse(json.loads(data)["pairing"])
            self.assertNotIn(fictional, (data + raw).decode())
            self.assertEqual(self.request("POST", "/api/servers", {"action": "enable"}, csrf)[0], 422)
            self.assertEqual(self.request("POST", "/api/servers", {"action": "disconnect"}, csrf)[0], 200)
            self.assertIsNone(json.loads(self.request("GET", "/api/servers")[2])["vendor"])

    def test_static_paths_and_response_policy(self):
        status, headers, data = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Private console", data)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Cache-Control"], "no-store")
        for path in ("/static/../secret", "/static/%2e%2e%2fsecret", "/static/.env", "/other"):
            self.assertIn(self.request("GET", path)[0], (404, 422))
        outside = self.root / "outside.js"
        outside.write_text("secret")
        (self.root / "console/static/link.js").symlink_to(outside)
        self.assertEqual(self.request("GET", "/static/link.js")[0], 422)

    def test_state_snapshot_combines_local_records_without_remote_actions(self):
        self.login()
        directory = self.root / ".local/coordinator"
        directory.mkdir(parents=True)
        (directory / "live.json").write_text('{"mode":"observe-only","credential":"private"}')
        with patch.object(self.server, "control", return_value={"missions": []}):
            status, _, raw = self.request("GET", "/api/state")
        data = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual(data["host"]["mode"], "observe-only")
        self.assertEqual(data["host"]["credential"], "[redacted]")
        self.assertEqual(data["control"], {"missions": []})
        self.assertEqual(data["evidence"]["available"], False)
        self.assertFalse(json.loads(self.request("GET", "/api/evidence")[2])["available"])

    def test_authenticated_actions_reach_real_orchestration_and_persist(self):
        self.login()
        payload = {
            "action": "create-mission",
            "repository": "example/sample-web",
            "objective": "Fixture mission",
            "actor": "injected",
        }
        status, _, raw = self.request("POST", "/api/action", payload, {"X-Eden-CSRF": self.csrf})
        response = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertTrue(response["ok"])
        self.assertNotEqual(response["snapshot"]["missions"][0]["created_by"], "injected")
        status, _, raw = self.request("GET", "/api/state")
        snapshot = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual(snapshot["control"]["missions"][0]["objective"], "Fixture mission")
        self.assertEqual(snapshot["control"]["missions"][0]["stages"][0]["budget"]["max_tokens"], 0)
        self.assertFalse(snapshot["control"]["missions"][0]["rehearsal_eligible"])
        self.assertFalse(snapshot["control"]["capabilities"]["automatic_execution"])
        self.assertTrue((self.root / ".local/orchestration.sqlite3").is_file())

    def test_redaction_and_bounded_file_links(self):
        self.assertEqual(
            clean({"tokens": "sensitive", "max_tokens": 20}), {"tokens": "[redacted]", "max_tokens": 20}
        )
        value = clean({"access_token": "private", "message": "Bearer abcdefghijklmnop", "safe": 42})
        self.assertEqual(value, {"access_token": "[redacted]", "message": "[redacted]", "safe": 42})
        target = self.root / "raw"
        target.write_text("x" * 10)
        with self.assertRaises(ValueError):
            bounded(target, 5)
        link = self.root / "linked"
        link.symlink_to(target)
        with self.assertRaises(ValueError):
            bounded(link)


class OperatorLinkTests(unittest.TestCase):
    def setUp(self):
        from tests.connections import install

        install(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_private_socket_renews_a_fragment_and_launch_reuses_server(self):
        from console.server import OperatorSocket, operator_link, launch

        server = ConsoleServer(self.root, port=0)
        socket_server = OperatorSocket(server)
        thread = threading.Thread(target=socket_server.serve_forever, daemon=True)
        thread.start()
        try:
            first = operator_link(self.root)
            second = operator_link(self.root)
            self.assertNotEqual(first, second)
            self.assertTrue(second.startswith(server.origin + "/#token="))
            self.assertEqual(socket_server.path.stat().st_mode & 0o777, 0o600)
            with patch("console.server.subprocess.Popen") as process:
                self.assertTrue(launch(self.root).startswith(server.origin))
                process.assert_not_called()
        finally:
            socket_server.shutdown()
            socket_server.server_close()
            server.server_close()
            thread.join(timeout=3)
        self.assertFalse((self.root / ".local/console/operator.sock").exists())

    def test_open_cli_uses_local_browser_without_printing_link(self):
        import io
        from console.server import main

        link = "http://127.0.0.1:8765/#token=" + "a" * 43
        with (
            patch("console.server.operator_link", return_value=link),
            patch("console.server.webbrowser.open", return_value=True) as browser,
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            main(["--project", str(self.root), "--link", "--open"])
        browser.assert_called_once_with(link, new=2)
        self.assertEqual(output.getvalue(), "")

    def test_launch_uses_fixed_quiet_module_command(self):
        from console.server import launch
        from unittest.mock import Mock

        link = "http://127.0.0.1:8765/#token=" + "a" * 43
        process = Mock()
        process.poll.return_value = None
        with (
            patch("console.server.operator_link", side_effect=[FileNotFoundError(), link]),
            patch("console.server.subprocess.Popen", return_value=process) as popen,
        ):
            self.assertEqual(launch(self.root), link)
        args = popen.call_args.args[0]
        self.assertEqual(args[1:3], ["-m", "console.server"])
        self.assertIn("--quiet", args)
        self.assertEqual(popen.call_args.kwargs["cwd"], self.root.resolve())

    def test_operator_socket_rejects_non_private_directory(self):
        from console.server import operator_directory

        (self.root / ".local").mkdir()
        (self.root / ".local").chmod(0o755)
        with self.assertRaises(ValueError):
            operator_directory(self.root)


if __name__ == "__main__":
    unittest.main()
