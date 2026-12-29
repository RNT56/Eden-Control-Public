"""Public homepage observations, independent of GitHub inventory and qualification."""

from concurrent.futures import ThreadPoolExecutor
from html import unescape
import os
import re
import subprocess
import threading
import time

from adapters.settings import SITES, REPOSITORIES

INTERVAL = 300
EXPIRY = 600
COOLDOWN = 60


def check(key):
    _, host, title = SITES[key]
    try:
        # Use the OS trust store. Skip curlrc, proxies, cookies and redirects.
        result = subprocess.run(
            [
                "/usr/bin/curl",
                "-q",
                "--silent",
                "--proto",
                "=https",
                "--noproxy",
                "*",
                "--connect-timeout",
                "3",
                "--max-time",
                "7",
                "--max-filesize",
                "262144",
                "--write-out",
                "\n%{http_code}",
                "https://" + host + "/",
            ],
            env={"PATH": "/usr/bin:/bin"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=9,
            check=True,
        )
        body, _, code = result.stdout.rpartition(b"\n")
        if not re.fullmatch(rb"[1-5]\d\d", code):
            return "unknown", "No valid HTTP response"
        status = int(code)
        if status == 200:
            heading = re.search(rb"<title(?:\s[^>]*)?>([^<]{1,512})</title>", body, re.I)
            if heading and title.casefold() in unescape(heading[1].decode("utf-8", "replace")).casefold():
                return "online", "HTTP 200 · Project title verified"
            return "unknown", "HTTP 200 · Project title unverified"
        if status in {404, 410} or status >= 500:
            return "offline", f"HTTP {status} · Homepage unavailable"
        return "unknown", f"HTTP {status} · Access or redirect needs review"
    except (OSError, subprocess.SubprocessError):
        return "unknown", "Could not verify HTTPS from this computer"


class Hosting:
    """Share one in-memory batch between tabs. No network access on the workspace read path."""

    def __init__(self):
        self.enabled = bool(SITES) and all(
            os.getenv(k, "1") != "0" for k in ("EDEN_SYNC_ENABLED", "EDEN_HOSTING_ENABLED")
        )
        self.lock = threading.Lock()
        self.revision = 0
        self.running = False
        self.retry_at = 0
        self.results = {}
        self.changes = {}

    def record(self, key, status, reason):
        """A pre-change batch may still finish after a signed operator action."""
        with self.lock:
            self.results[key] = (status, reason, int(time.time()))
            self.revision += 1
            self.changes[key] = self.revision

    def snapshot(self, keys, *, start=False):
        keys = tuple(dict.fromkeys(keys))
        now = int(time.time())
        targets = [k for k in keys if k in SITES]
        with self.lock:
            if start and self.enabled and targets and not self.running and now >= self.retry_at:
                self.running = True
                self.retry_at = now + COOLDOWN
                self.revision += 1
                threading.Thread(
                    target=self._refresh, args=(targets, self.revision), daemon=True, name="sites"
                ).start()
            sites = {}
            for key in keys:
                if key not in SITES:
                    sites[key] = dict(status="github", reason="No deployment linked in Eden")
                    continue
                provider, host, _ = SITES[key]
                state, reason, at = self.results.get(key, ("unknown", "Awaiting a site check", 0))
                if not self.enabled:
                    state, reason = "unknown", "Public site checks disabled"
                elif at and not 0 <= now - at < EXPIRY:
                    state, reason = "unknown", "Site check expired"
                sites[key] = dict(
                    status=state,
                    provider=provider,
                    controllable=key in REPOSITORIES,
                    host=host,
                    reason=reason,
                    checked_at=at,
                    expires_at=at + EXPIRY if at else 0,
                )
            return dict(
                sites=sites,
                running=self.running,
                enabled=self.enabled,
                retry_at=self.retry_at,
                interval=INTERVAL,
            )

    def _refresh(self, targets, started):
        results = {}
        try:

            def observe(key):
                return (*check(key), int(time.time()))

            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="homepage") as pool:
                results.update(zip(targets, pool.map(observe, targets)))
        finally:
            with self.lock:
                for key in targets:
                    if self.changes.get(key, 0) <= started:
                        self.results.pop(key, None)
                        if key in results:
                            self.results[key] = results[key]
                self.running = False
                self.revision += 1
