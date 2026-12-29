"""Authenticated loopback operator console. Candidate processes never access this service."""

from __future__ import annotations

import argparse
import getpass
import warnings
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import json
import os
import pwd
from pathlib import Path
import re
import secrets
import socket
import socketserver
import subprocess
import sys
import webbrowser
import sqlite3
import stat
import threading
import time
from urllib.parse import unquote, urlsplit

from console.collectors import Collectors
from console.evidence import Evidence, bounded, clean, response as evidence_response
from orchestration import rehearsal
from console.hostinger import Grant
from console.cloud import PROVIDERS
from deploy.receiver import VENDORS
from deploy.threats import Monitor as ThreatMonitor
from console.setup import Setup, capabilities
from console.response import Response
from console.mitigation import Mitigations
from console import diagnostics, routes, site_control, touch
from console.overview import Overview
from console.projects import Projects
from deploy import secure

MAX_BODY = 64 * 1024
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'; object-src 'none'"
)


def json_file(path, default):
    try:
        return json.loads(bounded(path))
    except (OSError, ValueError):
        return default


class ConsoleServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, project, *, port=8765, bootstrap_token=None, clock=time.time):
        self.project = Path(project).resolve(strict=True)
        self.require_approvals = secure.configured(self.project)
        self.static = self.project / "console/static"
        self.clock = clock
        self.bootstrap_token = bootstrap_token or secrets.token_urlsafe(32)
        self.bootstrap_expires = clock() + 300
        self.sessions = {}
        self.pending_provider = None
        self.lock = threading.RLock()
        self.execution_lock = threading.Lock()
        self.evidence = Evidence(self.project)
        self.setup = Setup(self.project)
        self.overview = Overview(self, clean)
        self.projects = Projects(self.project, clean)
        self.site_control = site_control.SiteControl(self.projects)
        self.last_assessment = None
        self.started_at = self.loop_at = int(time.time())
        self.read_ms = None
        self.read_failures = 0
        self.threats = ThreatMonitor(self.project, self.setup.channel)
        self.mitigations = Mitigations(self.threats, self.host_inventory)
        self.response_controls = Response(self.threats, self.setup, self.mitigations)
        self.links = importlib.import_module("deploy.links").Monitor(
            self.project, self.connection_inventory, self.setup.channel
        )
        super().__init__(("127.0.0.1", port), Handler)
        self.origin = "http://127.0.0.1:" + str(self.server_address[1])

    def service_actions(self):
        # The heartbeat writer cannot make a stuck HTTP loop appear alive.
        self.loop_at = int(time.time())

    def overview_response(self, known):
        started = time.perf_counter()
        try:
            return self.overview.encode(known)
        except Exception:
            with self.lock:
                self.read_failures += 1
            raise
        finally:
            self.read_ms = round(1000 * (time.perf_counter() - started), 3)

    def control(self):
        return importlib.import_module("orchestration").snapshot(self.project)

    def action(self, payload, *, include_snapshot=True):
        if payload.get("action") == "create-rehearsal":
            template = rehearsal.proposal(self.project)
            if not template.get("available") or set(payload) != {"action", "actor"}:
                raise ValueError("fixed rehearsal unavailable")
            payload = dict(template["create_payload"], actor=payload["actor"])
        elif payload.get("action") == "run-rehearsal-stage":
            if not self.execution_lock.acquire(blocking=False):
                return {"ok": False, "status": "blocked", "error": "Rehearsal already active"}
            try:
                return rehearsal.execute(self.project, {k: v for k, v in payload.items() if k != "action"})
            finally:
                self.execution_lock.release()
        return importlib.import_module("orchestration").act(
            self.project, payload, include_snapshot=include_snapshot
        )

    def coordinator_host(self):
        live = json_file(self.project / ".local/coordinator/live.json", None)
        if isinstance(live, dict) and live and live.get("available") is not False:
            live = dict(live)
            live.update(id="coordinator", coordinator=True)
            live["hostname"] = live.get("hostname") or "Coordinator"
            live["system_name"] = live.get("system_name") or "Ubuntu"
            return live
        return None

    def host_inventory(self):
        live = self.coordinator_host()
        hosts = [live] if live else []
        profiles_available = True
        try:
            hosts.extend(importlib.import_module("deploy.servers").snapshots(self.project))
        except (OSError, ValueError, ImportError):
            # Invalid permissions or malformed records must not disable unrelated tools.
            profiles_available = False
        hosts.extend(self.setup.channel.hosts())
        return hosts, profiles_available

    def connection_inventory(self):
        try:
            bounded(self.project / ".local/coordinator/installed/release.json", 128 * 1024)
            installed = True
        except (ValueError, OSError):
            installed = False
        return self.overview.connection_hosts(), installed

    def project_policy(self):
        policy = json_file(self.project / "policies/example.json", {})
        return {
            key: policy[key]
            for key in (
                "repository",
                "effects",
                "allowed_paths",
                "max_files",
                "test_profiles",
                "classification",
                "branch_enforced",
            )
            if key in policy
        }

    def catalog(self):
        catalog = json_file(self.project / ".local/catalog.json", {"available": False, "projects": {}})
        policy = self.project_policy()
        permitted = {key: value for key, value in policy.items() if key != "repository"}
        for item in catalog.get("projects", {}).values():
            if item.get("repository") == policy.get("repository"):
                item["permissions"] = permitted
        return catalog

    def workspace(self, page):
        result = {"authenticated_actor": pwd.getpwuid(os.getuid()).pw_name}
        if page == "projects":
            return {**result, **self.projects.workspace(self.project_policy())}
        if page in {"missions", "full"}:
            control = self.control()
            preset = rehearsal.proposal(self.project)
            for mission in control.get("missions", []):
                mission["rehearsal_eligible"] = rehearsal.eligibility(mission, preset)
                binding = rehearsal.evidence_binding(mission)
                if binding:
                    mission["evidence_binding"] = binding
            result["rehearsal"] = preset
            result["control"] = control
        else:
            result["control"] = importlib.import_module("orchestration").control_summary(self.project)
        if page != "worker":
            result["catalog"] = self.catalog()
        if page in {"worker", "full"}:
            worker = json_file(self.project / ".local/worker/desktop.json", {})
            result["desktop_worker"] = {
                k: worker[k]
                for k in ("status", "mode", "boundary", "completed_at", "cleanup", "qualified")
                if k in worker
            }
        if page == "settings":
            result["diagnostics"] = diagnostics.snapshot(self)
        if page in {"settings", "full"}:
            assessment = importlib.import_module("coordinator.reliability").summary(self.project)
            result["reliability"] = dict(assessment, expires=int(self.clock()) + 300)
            self.last_assessment = {
                "at": assessment.get("at"),
                "expires": int(self.clock()) + 300,
                "pilot": assessment.get("pilot", {}),
                "qualification": {
                    "eligible_tasks": assessment.get("qualification", {}).get("eligible_tasks")
                },
            }
        elif getattr(self, "last_assessment", None):
            result["reliability"] = self.last_assessment
        return result

    def snapshot(self):
        hosts, profiles_available = self.host_inventory()
        host = hosts[0] if hosts else {"available": False, "status": "No live host observation"}
        return {
            "schema": "eden.console-state/v1",
            "host": host,
            "hosts": hosts,
            "profiles_available": profiles_available,
            **self.workspace("full"),
            "evidence": self.evidence.state(),
            "observed_at": int(self.clock()),
            "sync": getattr(self, "sync_status", {"state": "pending"}),
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "Eden-Control"
    sys_version = ""

    def log_message(self, *_):
        pass

    def response(self, status, data, mime="application/json", cookie=None):
        if isinstance(data, (dict, list)):
            data = json.dumps(clean(data), allow_nan=False).encode()
        elif isinstance(data, str):
            data = data.encode()
        self.send_response(status)
        self.send_header(
            "Content-Type", mime + "; charset=utf-8" if not mime.startswith("image/") else mime
        )
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        try:
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            # Navigation can cancel a read after its response has started.
            # A second response on that socket cannot report a domain failure.
            self.close_connection = True

    def allowed(self, write=False):
        expected = self.server.origin
        if self.headers.get("Host") != expected.removeprefix("http://"):
            return False
        origin = self.headers.get("Origin")
        if (write and origin != expected) or (origin is not None and origin != expected):
            return False
        return self.headers.get("Sec-Fetch-Site") not in ("cross-site",)

    def session(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            token = cookie["eden_session"].value
            with self.server.lock:
                value = self.server.sessions.get(token)
                if value and value["expires"] > self.server.clock():
                    return value
        except (KeyError, ValueError):
            pass
        return None

    def do_GET(self):
        if not self.allowed():
            self.response(403, {"error": "Invalid local origin"})
            return
        route = urlsplit(self.path)
        try:
            if route.path.startswith("/api/"):
                session = self.session()
                if not session:
                    self.response(401, {"error": "Open the private launch link to sign in"})
                    return
                if route.path == "/api/session":
                    self.response(200, {"csrf": session["csrf"], "expires": session["expires"]})
                elif route.path == "/api/state" and not route.query:
                    self.response(200, self.server.snapshot())
                elif route.path in {"/api/projects/status", "/api/projects/memory", "/api/tool"}:
                    routes.workspace(self.server, route, self.response)
                elif route.path == "/api/state" and re.fullmatch(
                    r"view=overview(?:&known=[a-f0-9]{24}(?:,[a-f0-9]{24}){0,32})?", route.query
                ):
                    known = set(route.query.partition("&known=")[2].split(","))
                    self.response(200, self.server.overview_response(known))
                elif route.path in {
                    "/api/observation",
                    "/api/connections",
                    "/api/response/guide",
                    "/api/threats",
                }:
                    routes.observations(self.server, route, self.response)
                elif route.path == "/api/servers" and not route.query:
                    self.response(200, capabilities(session, self.server.setup.channel))
                elif route.path in {"/api/evidence", "/api/evidence/file"}:
                    data, mime = evidence_response(self.server, route)
                    self.response(200, data, mime)
                else:
                    self.response(404, {"error": "Unknown local endpoint"})
                return
            if route.path == "/":
                path = self.server.static / "index.html"
            elif route.path.startswith("/static/"):
                relative = unquote(route.path[len("/static/") :])
                if not re.fullmatch(r"[A-Za-z0-9_.-]+", relative) or relative.startswith("."):
                    raise ValueError("invalid static path")
                path = self.server.static / relative
            else:
                raise FileNotFoundError("unknown route")
            mime = {
                ".js": "text/javascript",
                ".css": "text/css",
                ".html": "text/html",
                ".svg": "image/svg+xml",
            }.get(path.suffix)
            if mime is None:
                raise FileNotFoundError("unsupported asset")
            self.response(200, bounded(path), mime)
        except FileNotFoundError:
            self.response(404, {"error": "Local resource not found"})
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, ImportError):
            self.response(422, {"error": "Local record unavailable or invalid"})

    def do_POST(self):
        if not self.allowed(write=True):
            self.response(403, {"error": "Invalid local origin"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if (
                not 0 < length <= MAX_BODY
                or self.headers.get("Content-Type", "").split(";")[0] != "application/json"
                or self.headers.get("Transfer-Encoding")
            ):
                self.response(413, {"error": "Bounded JSON body required"})
                return
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("object required")
            route = urlsplit(self.path)
            if route.path == "/api/session":
                token = payload.get("token")
                with self.server.lock:
                    if (
                        not isinstance(token, str)
                        or not self.server.bootstrap_token
                        or self.server.clock() > self.server.bootstrap_expires
                        or not secrets.compare_digest(token, self.server.bootstrap_token)
                    ):
                        self.response(401, {"error": "Launch link expired or already used"})
                        return
                    session_id = secrets.token_urlsafe(32)
                    session = {
                        "csrf": secrets.token_urlsafe(32),
                        "expires": int(self.server.clock() + 8 * 3600),
                    }
                    if self.server.pending_provider is not None:
                        session["provider"] = self.server.pending_provider
                        self.server.pending_provider = None
                    self.server.sessions[session_id] = session
                    self.server.bootstrap_token = None
                self.response(
                    200,
                    {
                        "csrf": session["csrf"],
                        "expires": session["expires"],
                        "launchHosted": "provider" in session,
                    },
                    cookie="eden_session="
                    + session_id
                    + "; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800",
                )
                return
            session = self.session()
            if not session:
                self.response(401, {"error": "Private console session required"})
                return
            csrf = self.headers.get("X-Eden-CSRF", "")
            if not secrets.compare_digest(csrf, session["csrf"]):
                self.response(403, {"error": "CSRF check failed"})
                return
            if route.path == "/api/projects/availability" and not route.query:
                # The controller always requires its own signed, one-use approval, even on a new installation.
                try:
                    result = self.server.site_control.request(
                        session, payload, lambda: self.session() is session
                    )
                    self.response(200, result)
                except site_control.Refused as error:
                    self.response(422, {"error": str(error)})
                return
            if route.path == "/api/action":
                payload["actor"] = pwd.getpwuid(os.getuid()).pw_name
            if self.server.require_approvals or secure.configured(self.server.project):
                try:
                    touch.gate(self.server.project, route.path, payload, session)
                except touch.Refused as error:
                    self.response(403, {"error": str(error), "approval": "denied"})
                    return
                if self.session() is not session:
                    self.response(401, {"error": "Session expired during approval."})
                    return
            if route.path == "/api/projects/refresh" and not route.query and payload == {}:
                self.response(200, self.server.projects.sync.start())
            elif route.path == "/api/projects/sites" and not route.query and payload == {}:
                self.response(200, self.server.projects.site_status(start=True))
            elif route.path in {"/api/mitigation", "/api/response", "/api/threats", "/api/servers"}:
                routes.host_action(self.server, route, session, payload, self.response)
            elif route.path == "/api/action":
                # Transactions serialize state. A running rehearsal must not prevent a pause.
                result = self.server.action(
                    payload, include_snapshot=self.headers.get("Prefer") != "return=minimal"
                )
                self.response(200, result)
            elif route.path == "/api/logout":
                cookie = SimpleCookie(self.headers.get("Cookie", ""))
                with self.server.lock:
                    self.server.sessions.pop(cookie["eden_session"].value, None)
                    if session.get("provider"):
                        session["provider"].close()
                self.response(
                    200, {"ok": True}, cookie="eden_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
                )
            else:
                self.response(404, {"error": "Unknown local endpoint"})
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, ImportError):
            self.response(422, {"error": "Local operation refused"})


def operator_directory(project):
    root = Path(project).resolve(strict=True)
    local = root / ".local"
    if not local.exists() and not local.is_symlink():
        local.mkdir(mode=0o700)
    directory = local / "console"
    if not directory.exists() and not directory.is_symlink():
        directory.mkdir(mode=0o700)
    for path in (local, directory):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("private operator directory required")
    return directory


def operator_link(project, provider=None, vendor="hostinger"):
    path = operator_directory(project) / "operator.sock"
    info = path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("invalid operator socket")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.settimeout(3)
        stream.connect(str(path))
        if provider is not None:
            if vendor not in (*PROVIDERS, "hostinger") or not re.fullmatch(r"[!-~]{12,2048}", provider):
                raise ValueError("Check the provider and token format")
            stream.sendall(vendor.encode("ascii") + b"\n" + provider.encode("ascii") + b"\n")
        else:
            stream.sendall(b"link\n")
        raw = stream.recv(2048)
    result = json.loads(raw)
    url = result["url"]
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/#token=[A-Za-z0-9_-]{40,}", url):
        raise ValueError("invalid private launch link")
    return url


class OperatorHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        operation = self.rfile.readline(32)
        grant = None
        if operation in {name.encode("ascii") + b"\n" for name in (*PROVIDERS, "hostinger")}:
            raw = self.rfile.readline(2050)
            if not re.fullmatch(rb"[!-~]{12,2048}\n", raw):
                return
            grant = Grant(raw[:-1].decode("ascii"), operation[:-1].decode("ascii"))
        elif operation != b"link\n":
            return
        http = self.server.console
        with http.lock:
            if http.pending_provider is not None:
                http.pending_provider.close()
            http.pending_provider = grant
            http.bootstrap_token = secrets.token_urlsafe(32)
            http.bootstrap_expires = http.clock() + 300
            link = http.origin + "/#token=" + http.bootstrap_token
        self.wfile.write(json.dumps({"url": link}).encode() + b"\n")


class OperatorSocket(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, console):
        self.console = console
        self.path = operator_directory(console.project) / "operator.sock"
        if self.path.exists() or self.path.is_symlink():
            info = self.path.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                raise ValueError("operator socket path occupied")
            try:
                operator_link(console.project)
            except (OSError, ValueError):
                self.path.unlink()
            else:
                raise ValueError("an operator console is already running")
        super().__init__(str(self.path), OperatorHandler)
        self.path.chmod(0o600)
        self.inode = self.path.stat().st_ino

    def server_close(self):
        super().server_close()
        try:
            info = self.path.lstat()
            if stat.S_ISSOCK(info.st_mode) and info.st_ino == self.inode:
                self.path.unlink()
        except FileNotFoundError:
            pass


def launch(project, port=8765):
    project = Path(project).resolve(strict=True)
    try:
        return operator_link(project)
    except (OSError, ValueError):
        pass
    command = [
        sys.executable,
        "-m",
        "console.server",
        "--project",
        str(project),
        "--port",
        str(port),
        "--quiet",
    ]
    process = subprocess.Popen(
        command,
        cwd=project,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ValueError("Console startup failed. Check whether the local port is occupied.")
        try:
            return operator_link(project)
        except (OSError, ValueError):
            time.sleep(0.1)
    process.terminate()
    process.wait(timeout=5)
    raise ValueError("Console startup timed out")


def sync_loop(server, stop):
    if os.environ.get("EDEN_SYNC_ENABLED", "1") == "0":
        return
    failures = 0
    last_success = None
    last_failure = None
    previous_sources = {}
    while not stop.is_set():
        started = time.monotonic()
        sources = {}
        statuses = {"coordinator": "not-configured", "profiles": "pending"}
        marker = server.project / ".local/coordinator/installed/release.json"
        try:
            # A clean checkout has no authority to contact the installation's fixed SSH target.
            bounded(marker, 128 * 1024)
            configured = True
        except FileNotFoundError:
            configured = False
        except (OSError, ValueError):
            configured = False
            statuses["coordinator"] = "unavailable"
        if configured:
            try:
                live = importlib.import_module("deploy.sync").refresh(server.project)
                sources["coordinator"] = diagnostics.source_samples(
                    [live if isinstance(live, dict) else {}],
                    diagnostics.LIMITS["sampler"],
                    int(time.time()),
                )
                statuses["coordinator"] = "current"
            except (OSError, ValueError, subprocess.SubprocessError, ImportError):
                statuses["coordinator"] = "unavailable"
                # A batch of slow profiles must not hide an already known failure.
                now = int(time.time())
                server.sync_status = dict(
                    statuses,
                    state="unavailable",
                    last_success=last_success,
                    at=now,
                    next_retry=now + 300,
                    failures=failures + 1,
                    message="Coordinator refresh failed. Retaining its last observation.",
                )
        try:
            channel = server.setup.channel
            channel.sync()
            statuses["receiver"] = channel.transport_status()
            enabled = channel.enabled() is True
            sources["paired"] = diagnostics.source_samples(
                channel.hosts() if enabled else [],
                importlib.import_module("deploy.servers").MAX_AGE,
                int(time.time()),
            )
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            statuses["receiver"] = "unavailable"
        try:
            # Profiles are owner-selected and independent of the optional coordinator.
            profiles = importlib.import_module("deploy.servers").refresh_all(server.project)
            sources["profiles"] = diagnostics.source_samples(
                [row for row in profiles if row.get("source") != "offline"],
                diagnostics.LIMITS["sampler"],
                int(time.time()),
            )
            failed_profile = any(
                (row["health"] == "unavailable" or row.get("refresh_failed"))
                and row.get("source") != "offline"
                for row in profiles
            )
            statuses["profiles"] = "unavailable" if failed_profile else "current"
        except (OSError, ValueError, subprocess.SubprocessError, ImportError):
            statuses["profiles"] = "unavailable"
        for name, transport in (
            ("paired", "receiver"),
            ("profiles", "profiles"),
            ("coordinator", "coordinator"),
        ):
            if statuses[transport] == "unavailable" and name not in sources and name in previous_sources:
                sources[name] = dict(previous_sources[name], invalid=True)
        previous_sources = sources
        failed = any(value == "unavailable" for value in statuses.values())
        elapsed = time.monotonic() - started
        now = int(time.time())
        stale = diagnostics.overdue(sources, now)
        if failed or stale:
            failures += 1
            last_failure = now
        else:
            last_success = now
        status = dict(
            statuses,
            sources=sources,
            oldest_sample=min((s["at"] for s in sources.values() if s["at"] is not None), default=None),
            last_success=last_success,
            last_failure=last_failure,
            failures=failures,
            state="unavailable" if failed or stale else "current",
            at=now,
            duration=round(elapsed, 3),
            next_retry=now + max(1, int(300 - elapsed)),
        )
        if stale:
            status["message"] = "Missing or stale observations in " + ", ".join(stale)
        if failed:
            status["message"] = "A host refresh failed. Retaining its last observation."
        server.sync_status = status
        # Count collection time toward the five minutes. Even four batches of
        # timed-out SSH probes (4 × 40 seconds) fit in one observation period.
        stop.wait(max(1, 300 - elapsed))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--port", type=int, default=8765)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--link", action="store_true", help="Request a fresh one-use link from the private local socket"
    )
    group.add_argument(
        "--launch", action="store_true", help="Reuse the running console or start it on demand"
    )
    parser.add_argument(
        "--open", action="store_true", help="Open the private link in the operator's default browser"
    )
    parser.add_argument(
        "--hostinger",
        action="store_true",
        help="Enable hosted setup in a new private session for 15 minutes",
    )
    parser.add_argument(
        "--cloud", action="store_true", help="Choose a hosting provider in the private terminal"
    )
    parser.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535:
        parser.error("Choose an unprivileged loopback port")
    if (args.hostinger or args.cloud) and not (args.launch and args.open and sys.stdin.isatty()):
        parser.error("Use the cloud launcher with --launch --open in an interactive terminal.")
    if args.link or args.launch:
        url = launch(args.project, args.port) if args.launch else operator_link(args.project)
        if args.hostinger or args.cloud:
            vendor = "hostinger"
            if args.cloud:
                options = ("hostinger", *PROVIDERS)
                for index, key in enumerate(options):
                    print(index + 1, VENDORS[key])
                selected = input("Choose a provider number, or press Return to cancel  ").strip()
                if selected not in ("1", "2", "3", "4"):
                    return
                vendor = options[int(selected) - 1]
            print(VENDORS[vendor] + " · 15 minutes of setup access in this private session.")
            print("Use a short-lived API token. Press Return to cancel. No orders are placed here.")
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    provider = getpass.getpass(VENDORS[vendor] + " API token (hidden)  ").strip()
            except (KeyboardInterrupt, EOFError, getpass.GetPassWarning):
                return
            if not provider:
                return
            url = operator_link(args.project, provider, vendor)
            print("Choose + → New hosted VPS to review available plans.")
        if args.open:
            if not webbrowser.open(url, new=2):
                raise ValueError("The local browser could not be opened")
        else:
            print(url, flush=True)
        return
    server = ConsoleServer(args.project, port=args.port)
    collectors = Collectors(server)
    control = None
    try:
        control = OperatorSocket(server)
        threading.Thread(target=control.serve_forever, daemon=True).start()
        collectors.start("heartbeat", diagnostics.publish, server, control.path.parent)
        if os.environ.get("EDEN_SYNC_ENABLED", "1") != "0":
            if server.projects.sync.enabled:
                collectors.start("catalog", server.projects.sync.run)
            collectors.start("sampler", sync_loop, server)
            if server.links.enabled:
                collectors.start("links", server.links.run)
            collectors.start("observer", server.threats.run)
            collectors.start("mitigations", server.mitigations.run)
        url = server.origin + "/#token=" + server.bootstrap_token
        if args.open:
            webbrowser.open(url, new=2)
        elif not args.quiet:
            print(url, flush=True)
            print("Private local console. Launch link expires in five minutes and works once.", flush=True)
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        remaining = collectors.close()
        if remaining:
            print("Readers still shutting down", ", ".join(remaining), file=sys.stderr)
        if control:
            control.shutdown()
            control.server_close()
        server.server_close()


if __name__ == "__main__":
    main()
