"""Simulated HTTPS exchanges and temporary macOS login fixtures. No production writes."""

import http.client
import io
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch, MagicMock

from adapters import catalog
from console import hosting, netlify, site_provider, site_control, touch
from console.projects import Projects
from console.server import clean
from tests.test_projects import seed


def fixture(key="gallery", offline=False):
    identifier = netlify.SITE_IDS[key]
    host = hosting.SITES[key][1]
    return dict(
        id=identifier,
        name=host.split(".")[0],
        ssl_url="https://" + host,
        custom_domain=None,
        domain_aliases=[],
        state="current",
        disabled=offline,
        updated_at="2026-01-01T10:00:00Z",
        build_settings={"repo_url": "https://github.com/" + catalog.PROJECTS[key][0]},
        published_deploy=dict(
            id="a" * 24, site_id=identifier, branch="main", state="ready", context="production"
        ),
    )


def reply(data=None, status=200, headers="Content-Type: application/json"):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    stream = io.BytesIO(f"HTTP/1.1 {status} Status\r\n{headers}\r\n\r\n".encode() + body)
    socket = MagicMock()
    socket.makefile.return_value = stream
    response = http.client.HTTPResponse(socket)
    response.begin()
    return response


class NetlifyTests(unittest.TestCase):
    def setUp(self):
        from tests.connections import install

        install(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.root.mkdir()
        self.profile = Path(temp.name) / "Library/Preferences/netlify/config.json"
        self.profile.parent.mkdir(parents=True)
        for key in netlify.SITE_IDS:
            provider, host, title = hosting.SITES[key]
            hosting.SITES[key] = (provider, host.split(".")[0] + ".netlify.app", title)
        self.save("synthetic-value")
        self.enter(patch.object(Path, "home", return_value=Path(temp.name)))
        self.enter(patch.dict(os.environ, EDEN_NETLIFY_AUTH="profile", PATH=""))
        self.run = self.enter(
            patch("console.netlify.subprocess.run", side_effect=AssertionError("unexpected child"))
        )
        self.client = self.enter(patch("console.netlify.HTTPSConnection"))
        self.connection = self.client.return_value
        self.sleep = self.enter(patch("console.netlify.time.sleep"))

    def enter(self, m):
        self.addCleanup(m.stop)
        return m.start()

    def save(self, value):
        self.profile.write_text(
            json.dumps(
                dict(
                    userId="active",
                    users=dict(
                        active={"auth": dict(token=value)},
                        other={"auth": {"token": "other-account-never-used"}},
                    ),
                )
            )
        )
        self.profile.chmod(0o600)

    def test_no_cli_with_fresh_site_id_and_account(self):
        for key in ("shop", "gallery"):
            self.connection.getresponse.return_value = reply(fixture(key, key == "shop"))
            record = site_provider.inspect(self.root, key)
            self.assertEqual(record["status"], "offline" if key == "shop" else "online")
            self.assertNotIn("synthetic-value", str(record))
            method, path = self.connection.request.call_args.args
            self.assertEqual((method, path), ("GET", "/api/v1/sites/" + netlify.SITE_IDS[key]))
            self.assertEqual(
                self.connection.request.call_args.kwargs["headers"]["Authorization"],
                "Bearer synthetic-value",
            )
            self.assertEqual(self.client.call_args.args, ("api.netlify.com",))
            context = self.client.call_args.kwargs["context"]
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.run.assert_not_called()
        self.assertEqual(self.connection.close.call_count, 2)

    def test_profile_privacy_and_header_validation(self):
        for bad in ["invalid\r\nAuthorization: bypass", "bad value", "a" * 4096, False, {}, []]:
            self.save(bad)
            with self.assertRaises(netlify.Error):
                netlify.inspect("shop")
        for key in netlify.SITE_IDS:
            provider, host, title = hosting.SITES[key]
            hosting.SITES[key] = (provider, host.split(".")[0] + ".netlify.app", title)
        self.save("synthetic-value")
        self.profile.chmod(0o644)
        with self.assertRaises(netlify.Error):
            netlify.inspect("shop")
        self.profile.chmod(0o600)
        file = self.profile.rename(self.profile.with_suffix(".other"))
        self.profile.symlink_to(file)
        with self.assertRaises(netlify.Error):
            netlify.inspect("shop")
        self.profile.unlink()
        with self.assertRaises(netlify.Error):
            netlify.inspect("shop")
        self.client.assert_not_called()
        self.run.assert_not_called()

    def test_profile_keychain_and_dedicated_mode_have_no_account_fallback(self):
        self.save(None)
        self.run.side_effect = None
        self.run.return_value.stdout = b"synthetic-keychain\n"
        self.assertEqual(netlify._login(), "synthetic-keychain")
        self.assertEqual(self.run.call_args.args[0][-5:], ["-s", "netlify-cli", "-a", "active", "-w"])
        self.profile.unlink()
        os.environ["EDEN_NETLIFY_AUTH"] = "keychain"
        self.assertEqual(netlify._login(), "synthetic-keychain")
        self.assertEqual(
            self.run.call_args.args[0][-5:], ["-s", "eden-control.netlify", "-a", "operator", "-w"]
        )
        self.save("fallback-not-allowed")
        self.run.side_effect = subprocess.TimeoutExpired("sensitive-stderr", 5)
        with self.assertRaisesRegex(netlify.Error, "sign-in") as error:
            netlify.inspect("gallery")
        self.assertNotIn("sensitive", str(error.exception))
        os.environ["EDEN_NETLIFY_AUTH"] = "invalid"
        with self.assertRaises(netlify.Error):
            netlify.inspect("gallery")
        self.client.assert_not_called()

    def test_untrusted_or_changed_binding_is_rejected(self):
        site = fixture()
        for bad in [
            dict(id="other"),
            dict(name="other"),
            dict(ssl_url="http://incorrect"),
            dict(custom_domain="example.com"),
            dict(domain_aliases=["example.com"]),
            dict(disabled=None),
            dict(disabled=0),
            dict(build_settings={"repo_url": "https://example.com/other"}),
            dict(updated_at=None),
            dict(published_deploy=None),
            dict(state="pending"),
        ]:
            self.connection.getresponse.return_value = reply(dict(site, **bad))
            with self.assertRaises(netlify.Error):
                netlify.inspect("gallery")
        for bad in [
            dict(site_id="other"),
            dict(branch="dev"),
            dict(id="other"),
            dict(context="preview"),
            dict(state="building"),
        ]:
            self.connection.getresponse.return_value = reply(
                dict(site, published_deploy=dict(site["published_deploy"], **bad))
            )
            with self.assertRaises(netlify.Error):
                netlify.inspect("gallery")

    def test_oversize_malformed_and_truncated_bodies(self):
        valid = json.dumps(fixture()).encode()
        for body, headers in [
            (valid, "Content-Type: text/html"),
            (valid, f"Content-Type: application/json\r\nContent-Length: {len(valid) + 1}"),
            (valid, "Content-Type: application/json\r\nContent-Length: 1500000"),
            (valid + b" " * netlify.MAX_RESPONSE, "Content-Type: application/json"),
            (b"[", "Content-Type: application/json"),
            (b"[]", "Content-Type: application/json"),
            (b"[" * 5000, "Content-Type: application/json"),
        ]:
            response = reply(body, headers=headers)
            self.connection.getresponse.return_value = response
            with self.assertRaises(netlify.Error):
                netlify.inspect("gallery")
            self.assertTrue(response.isclosed())

    def test_no_redirect_or_retry_on_bad_login_rate_limit_or_tls(self):
        codes = (301, 302, 307, 308, 401, 403, 404, 429, 503)
        for code in codes:
            self.connection.getresponse.return_value = reply(
                b"sensitive", code, "Location: https://other.example\r\nRetry-After: 30"
            )
            with self.assertRaises(netlify.Error) as error:
                netlify.inspect("gallery")
            self.assertNotIn("sensitive", str(error.exception))
        self.connection.getresponse.side_effect = ssl.SSLCertVerificationError("sensitive")
        with self.assertRaises(netlify.Error):
            netlify.inspect("gallery")
        self.assertEqual(self.connection.request.call_count, len(codes) + 1)
        self.sleep.assert_not_called()

    def test_transient_read_retry_is_bounded(self):
        for error in [TimeoutError(), ConnectionResetError(), reply(b"", 503)]:
            self.connection.getresponse.side_effect = [error, reply(fixture())]
            self.assertEqual(netlify.inspect("gallery")["status"], "online")
        self.connection.getresponse.side_effect = TimeoutError()
        with self.assertRaises(netlify.Error):
            netlify.inspect("gallery")
        self.assertEqual(self.connection.request.call_count, 8)
        self.assertEqual(self.sleep.call_count, 4)
        with self.assertRaises(netlify.Error):
            netlify._exchange("GET", "/", "fixture-token", time.monotonic() - 1)
        self.assertEqual(self.client.call_count, 8)

    def test_no_mutating_retries_or_redirects(self):
        self.connection.getresponse.return_value = reply(fixture())
        prior = netlify.inspect("gallery")
        self.connection.request.reset_mock()
        for problem in [
            TimeoutError(),
            ConnectionError(),
            reply(b"", 502),
            reply(b"", 307),
            reply(b"", 200),
        ]:
            self.connection.getresponse.side_effect = [problem]
            with self.assertRaises(netlify.Error):
                site_provider.change(self.root, "gallery", "offline", prior)
        self.assertEqual(self.connection.request.call_count, 5)
        self.sleep.assert_not_called()

    def test_wrong_project_direction_or_changed_login_refused(self):
        self.connection.getresponse.return_value = reply(fixture())
        prior = netlify.inspect("gallery")
        self.connection.request.reset_mock()
        for key, target in [
            ("sample-lib", "offline"),
            ("shop", "offline"),
            ("gallery", "online"),
            ("gallery", "delete"),
        ]:
            with self.assertRaises(netlify.Error):
                netlify.change(key, target, prior)
        self.save("replacement-account")
        with self.assertRaises(netlify.Error):
            netlify.change("gallery", "offline", prior)
        self.connection.request.assert_not_called()

    def test_simulated_roundtrip_from_review_through_https_and_journal(self):
        data = seed(self.root, ("gallery",))
        data["projects"]["gallery"]["repository_id"] = site_control.REPOSITORIES["gallery"]
        catalog.write_catalog(data, root=self.root)
        projects = Projects(self.root, clean)
        projects.hosting.enabled = True
        projects.hosting.record("gallery", "online", "200")
        control = site_control.SiteControl(projects)
        self.enter(patch.object(touch, "status", return_value="paired"))
        sign = self.enter(patch.object(touch, "authorize"))
        check = self.enter(patch.object(hosting, "check"))
        session = {}
        for offline in [True, False]:
            before, after = fixture(offline=not offline), fixture(offline=offline)
            direction = "offline" if offline else "online"
            self.connection.getresponse.side_effect = [
                reply(before),
                reply(before),
                reply(b"", 204),
                reply(after),
            ]
            check.return_value = (direction, "fixture")
            plan = control.request(
                session, dict(action="review", project="gallery", target=direction), lambda: True
            )
            result = control.request(
                session, dict(action="confirm", ticket=plan["ticket"], phrase=plan["phrase"]), lambda: True
            )
            self.assertEqual(result["result"], "verified")
            self.assertNotIn("login_tag", str(plan) + str(result))
            self.assertNotIn("synthetic-value", str(sign.call_args) + str(control._history()))
            calls = self.connection.request.call_args_list[-4:]
            self.assertEqual([c.args[0] for c in calls], ["GET", "GET", "PUT", "GET"])
            endpoint = (
                "/disable?reason=Operator-requested+downtime+via+Eden+Control" if offline else "/enable"
            )
            self.assertEqual(calls[2].args[1], "/api/v1/sites/" + netlify.SITE_IDS["gallery"] + endpoint)
            self.assertEqual(calls[2].kwargs["body"], b"")
        self.assertEqual(sign.call_count, 2)
