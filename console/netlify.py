"""Small Netlify REST client for reviewed availability changes. No Node or CLI runtime."""

from functools import lru_cache
import hmac
from http.client import HTTPException, HTTPSConnection, IncompleteRead
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import stat
import subprocess
import sys
import time
from urllib.parse import urlencode

from adapters import catalog
from console.hosting import SITES
from deploy import servers

from adapters.settings import SITE_IDS

API_HOST = "api.netlify.com"
MAX_RESPONSE = 1 << 20
_LOGIN_KEY = secrets.token_bytes(32)
_LOGIN = "Netlify sign-in unavailable. Check the active Netlify account or Eden’s Keychain settings."
_INVALID = "Netlify returned an unexpected response. Check the site in Netlify."
_BINDING = "Netlify deployment identity or domains changed. Verify the site before continuing."
_NETWORK = "Netlify could not be reached securely. Check the connection and try a fresh review."


class Error(ValueError):
    """Fixed operator messages only. Do not include provider text or credentials."""


def _keychain(service, account):
    result = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", service, "-a", account, "-w"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    return result.stdout.decode("ascii").rstrip("\r\n")


def _login():
    """Use one explicitly selected source. Never copy, migrate, or enumerate other accounts."""
    source = os.environ.get("EDEN_NETLIFY_AUTH", "profile")
    try:
        if source == "keychain":
            value = _keychain("eden-control.netlify", "operator")
        elif source == "profile":
            folder = Path.home() / "Library/Preferences/netlify"
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise Error(_LOGIN)
            profile = folder / "config.json"
            if not stat.S_ISREG(profile.lstat().st_mode):
                raise Error(_LOGIN)
            config = servers.read_record(profile, 256 * 1024)
            account = config["userId"]
            if not isinstance(account, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", account):
                raise Error(_LOGIN)
            auth = config["users"][account].get("auth", {})
            value = auth.get("token")
            if value is None:
                value = _keychain("netlify-cli", account)
        else:
            raise Error(_LOGIN)
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9._~+/-]{12,2048}={0,2}", value):
            return value
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
        subprocess.SubprocessError,
    ):
        pass
    raise Error(_LOGIN)


def _binding(login):
    # A process-local tag binds the review to one sign-in without retaining its credential.
    return hmac.digest(_LOGIN_KEY, login.encode("ascii"), "sha256").hex()


@lru_cache(maxsize=1)
def _tls():
    # The framework Python on macOS may ship without its own CA bundle.
    return ssl.create_default_context(cafile="/etc/ssl/cert.pem" if sys.platform == "darwin" else None)


class _Transient(Exception):
    pass


def _exchange(method, path, login, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Error(_NETWORK)
    connection = HTTPSConnection(API_HOST, timeout=min(remaining, 5), context=_tls())
    try:
        connection.request(
            method,
            path,
            body=b"" if method == "PUT" else None,
            headers={
                "Authorization": "Bearer " + login,
                "Accept": "application/json",
                "User-Agent": "Eden-Control/1",
                "Connection": "close",
                "Cache-Control": "no-cache",
            },
        )
        with connection.getresponse() as response:
            return _decode(response, method, deadline)
    finally:
        connection.close()


def _decode(response, method, deadline):
    if response.status in (401, 403):
        raise Error("Netlify denied access. Check the signed-in account and site permissions.")
    if response.status == 429:
        raise Error("Netlify rate limit reached. Wait before reviewing again.")
    if response.status in (408, 500, 502, 503, 504) and not response.getheader("Retry-After"):
        raise _Transient()
    if method == "PUT":
        if response.status != 204:
            raise Error(_INVALID)
        return
    if (
        response.status != 200
        or response.getheader("Content-Type", "").partition(";")[0].strip().lower() != "application/json"
    ):
        raise Error(_INVALID)
    size = response.getheader("Content-Length")
    if size is not None and (not re.fullmatch(r"[0-9]{1,10}", size) or int(size) > MAX_RESPONSE):
        raise Error(_INVALID)
    data = bytearray()
    while len(data) <= MAX_RESPONSE:
        if time.monotonic() >= deadline:
            raise Error(_NETWORK)
        chunk = response.read1(min(65536, MAX_RESPONSE + 1 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
    if len(data) > MAX_RESPONSE or (size is not None and len(data) != int(size)):
        raise Error(_INVALID)
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        raise Error(_INVALID) from None


def _request(key, login, target=None):
    if key not in SITE_IDS or target not in (None, "online", "offline"):
        raise Error(_BINDING)
    path = "/api/v1/sites/" + SITE_IDS[key]
    if target == "online":
        path += "/enable"
    elif target == "offline":
        path += "/disable?" + urlencode({"reason": "Operator-requested downtime via Eden Control"})
    deadline = time.monotonic() + 12
    for attempt in range(2):
        try:
            return _exchange("PUT" if target else "GET", path, login, deadline)
        except ssl.SSLError:
            break
        except (_Transient, TimeoutError, ConnectionError, IncompleteRead):
            if target or attempt or deadline - time.monotonic() < 1:
                break
            time.sleep(0.25)
        except (OSError, HTTPException):
            break
    raise Error(_NETWORK)


def inspect(key):
    if key not in SITE_IDS:
        raise Error(_BINDING)
    login = _login()
    site = _request(key, login)
    try:
        published = site["published_deploy"]
        host = SITES[key][1]
        if (
            site["id"] != SITE_IDS[key]
            or site["name"] + ".netlify.app" != host
            or site["ssl_url"] != "https://" + host
            or site["custom_domain"] is not None
            or site["domain_aliases"] not in ([], None)
            or type(site["disabled"]) is not bool
            or site["state"] != "current"
            or site["build_settings"]["repo_url"].removesuffix(".git")
            != "https://github.com/" + catalog.PROJECTS[key][0]
            or published["site_id"] != site["id"]
            or published["state"] != "ready"
            or published["context"] != "production"
            or published["branch"] != "main"
            or not re.fullmatch("[a-f0-9]{24}", published["id"])
            or not isinstance(site["updated_at"], str)
            or not 1 <= len(site["updated_at"]) <= 64
        ):
            raise Error(_BINDING)
        return dict(
            id=site["id"],
            deployment=published["id"],
            updated=site["updated_at"],
            status="offline" if site["disabled"] else "online",
            login_tag=_binding(login),
        )
    except (TypeError, KeyError, AttributeError):
        raise Error(_INVALID) from None


def change(key, target, expected):
    if (
        key not in SITE_IDS
        or target not in ("online", "offline")
        or (
            expected.get("id") != SITE_IDS[key]
            or expected.get("status") != {"online": "offline", "offline": "online"}[target]
            or not re.fullmatch("[a-f0-9]{24}", expected.get("deployment", ""))
        )
    ):
        raise Error(_BINDING)
    login = _login()
    if expected.get("login_tag") != _binding(login):
        raise Error("Netlify sign-in changed. Start a fresh review.")
    _request(key, login, target)
