"""Owner-only connection to the independent, optional HTTPS receiver.

No receiver settings in a clean checkout. Requests from the browser cannot
choose an SSH target, network address, bootstrap program, or management command.
"""

import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import threading
import time
import zipfile

from deploy import servers, sync

PROJECT = Path(__file__).resolve().parents[1]
NAME = "eden-receiver"
PORT = 9443
REMOTE = "docker exec -i eden-receiver /receiver admin /state"
VENDORS = {
    "hostinger": "Hostinger",
    "hetzner": "Hetzner",
    "digitalocean": "DigitalOcean",
    "vultr": "Vultr",
    "hardware": "Home server",
    "other": "Other",
}
TRANSPORT_ERRORS = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    OverflowError,
    RecursionError,
    subprocess.SubprocessError,
)


class ReceiverError(ValueError):
    pass


def bundle(program=None):
    """Fixed zip metadata makes the local digest reproducible at installation."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, path in (
            ("__main__.py", PROJECT / "receiver/observer.py"),
            ("probe.py", PROJECT / "deploy/probe.py"),
            ("guard_probe.py", PROJECT / "deploy/guard_probe.py"),
        ):
            archive.writestr(
                zipfile.ZipInfo(name),
                program if name == "probe.py" and program is not None else path.read_bytes(),
            )
    return out.getvalue()


def fingerprint(value):
    return hashlib.sha256(value).hexdigest()


def read_config(project):
    path = Path(project) / ".local/receiver"
    if not path.exists():
        return None
    for folder in (path.parent, path):
        meta = folder.lstat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.geteuid() or meta.st_mode & 0o077:
            raise ReceiverError("Private receiver directory required")
    try:
        value = servers.read_record(path / "enabled.json", 4096)
    except FileNotFoundError:
        return None
    if not value.get("enabled"):
        return None
    if (
        value["host"] != sync.target().split("@")[-1]
        or value["port"] != PORT
        or any(not re.fullmatch("[0-9a-f]{64}", value[field]) for field in ("certificate", "bundle"))
    ):
        raise ReceiverError("Receiver binding unavailable")
    return value


def remote(operation, *, timeout=22):
    job = subprocess.run(
        [
            *sync.SSH_ARGV[:-2],
            "-T",
            "-o",
            "PermitLocalCommand=no",
            "-o",
            "UpdateHostKeys=no",
            "--",
            sync.target(),
            REMOTE,
        ],
        input=servers._encoded(operation),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=min(22, timeout),
        check=True,
    )
    if len(job.stdout) > 64 * 1024 * 1024:
        raise ReceiverError("Receiver record too large")
    return json.loads(job.stdout)


# No redirects or system trust store. The package digest and pinned certificate
# are both checked before execution. The invite is passed to the client via stdin.
BOOTSTRAP = """import base64,hashlib,http.client,json,ssl,subprocess,sys,tempfile,pathlib
x=json.load(sys.stdin)
ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
ctx.minimum_version=ssl.TLSVersion.TLSv1_3
ctx.load_verify_locations(cadata=base64.b64decode(x["ca"]))
c=http.client.HTTPSConnection(x["host"],x["port"],timeout=20,context=ctx)
c.connect()
c.sock.getpeercert(binary_form=True)==base64.b64decode(x["ca"]) or sys.exit("Receiver identity changed")
c.request("POST","/v1/package",b"",{"Authorization":"Bearer "+x["key"]})
r=c.getresponse()
data=r.read(512001)
c.close()
r.status==200 and hashlib.sha256(data).hexdigest()==x.pop("digest") or sys.exit("Eden invite expired or installer verification failed")
d=tempfile.TemporaryDirectory()
p=pathlib.Path(d.name)/"observer.pyz"
p.write_bytes(data)
mode=x.pop("mode")
sys.exit(subprocess.run([sys.executable,"-I",str(p),mode],input=json.dumps(x).encode()).returncode)"""


def command(config, invite, labels, mode, threats=False):
    host = str(ipaddress.ip_address(config["host"]))
    if (
        mode not in ("install", "foreground")
        or type(labels) is not bool
        or type(threats) is not bool
        or not 1 <= config["port"] <= 65535
        or not re.fullmatch("[a-f0-9]{64}", invite["invite"])
        or not re.fullmatch("[a-f0-9]{32}", invite["id"])
        or invite["bundle"] != config["bundle"]
        or not re.fullmatch("[A-Za-z0-9+/=]{200,4096}", invite["ca"])
        or fingerprint(invite["ca"].encode()) != config["certificate"]
    ):
        raise ReceiverError("Receiver identity changed. Check the operator installation.")
    details = {
        "host": host,
        "port": config["port"],
        "key": invite["invite"],
        "digest": config["bundle"],
        "mode": mode,
        "labels": labels,
        "threats": threats,
        "ca": invite["ca"],
    }
    return (
        "printf %s "
        + shlex.quote(servers._encoded(details).decode())
        + " | python3 -I -c "
        + shlex.quote(BOOTSTRAP.replace("\n", ";"))
    )


def _island(row):
    # Revalidate received data with the exact same bounds as direct SSH.
    key = row["id"]
    if (
        not re.fullmatch("[a-f0-9]{32}", key)
        or type(row["labels"]) is not bool
        or row["vendor"] not in VENDORS
    ):
        raise ValueError("Invalid host")

    def verified(value):
        snap = servers._validate_observation(value, offline=True)
        if snap["labels_included"] != row["labels"]:
            raise ValueError("Label scope mismatch")
        return snap

    last = verified(row["last"])
    previous = verified(row["previous"]) if row.get("previous") else None
    if last["at"] != row["at"] or previous and last["at"] <= previous["at"]:
        raise ValueError("Inconsistent sample times")
    points = []
    prior = None
    if not isinstance(row["trend"], list) or not 1 <= len(row["trend"]) <= servers.MAX_HISTORY:
        raise ValueError("Invalid trend")
    for point in row["trend"]:
        sample = verified(dict(point, engines=[], services=[], duration_ms=0))
        points.append(servers._point(sample, prior))
        prior = sample
    if points[-1]["at"] != last["at"]:
        raise ValueError("Missing trend sample")
    profile = {
        "kind": "paired",
        "label": servers._label(row["label"]),
        "id": "node-" + key,
        "include_labels": row["labels"],
    }
    view = servers.host_view(
        profile, last, previous, servers._history(points), {"at": last["at"], "status": "live"}
    )
    view.update(vendor=row["vendor"], provider=VENDORS[row["vendor"]])
    view["threats_allowed"] = row.get("threats") is True
    return view


class Channel:
    def __init__(self, project):
        self.project = project
        self.lock = threading.Lock()
        self.devices = {}
        self.pending = set()
        # The receiver does not attest process lifetime. Show only the mode requested
        # on this computer while the invitation or the resulting island is still known.
        self.requested_modes = {}
        self.last = 0
        self.invalid_samples = 0

    def enabled(self):
        try:
            return os.environ.get("EDEN_SYNC_ENABLED", "1") != "0" and bool(read_config(self.project))
        except TRANSPORT_ERRORS:
            return False

    def transport_status(self) -> str:
        """Distinguish an unreadable opt-in record from a deliberately disabled channel."""
        try:
            if os.environ.get("EDEN_SYNC_ENABLED") == "0" or not read_config(self.project):
                return "disabled"
        except TRANSPORT_ERRORS:
            return "unavailable"
        return "unavailable" if self.invalid_samples else "current"

    def _active(self):
        if not self.enabled():
            raise ReceiverError("One-command enrollment is off. Open Eden-Receiver.command to opt in.")

    def issue(self, label="", labels=False, mode="install", vendor="other", threats=False):
        self._active()
        label = servers._label(label) if label else ""
        if (
            type(labels) is not bool
            or type(threats) is not bool
            or mode not in ("install", "foreground")
            or vendor not in VENDORS
            or len(label) > 48
            or any(0x202A <= ord(c) <= 0x202E for c in label)
        ):
            raise ReceiverError("Check the island name and connection options.")
        config = read_config(self.project)
        if config["bundle"] != fingerprint(bundle()):
            raise ReceiverError(
                "The observer package changed. Review the installed receiver before pairing new devices."
            )
        with self.lock:
            invite = remote(
                {"action": "invite", "label": label, "labels": labels, "vendor": vendor, "threats": threats}
            )
            if "id" not in invite:
                raise ReceiverError(
                    "The receiver is full. Cancel an unused invitation or remove an old device."
                )
            line = command(config, invite, labels, mode, threats)
            self.pending.add(invite["id"])
            self.requested_modes[invite["id"]] = mode
            self.last = 0
            return {"id": invite["id"], "expires": invite["expires"], "command": line}

    def discard(self, identifier, *, revoke=False):
        self._active()
        if not re.fullmatch(r"[a-f0-9]{32}", identifier):
            raise ReceiverError("Invalid server selection.")
        with self.lock:
            result = remote({"action": "revoke" if revoke else "cancel", "id": identifier})
            if not result.get("ok"):
                raise ReceiverError(
                    "This invitation or server is no longer active. Refresh the environment."
                )
            self.pending.discard(identifier)
            self.requested_modes.pop(identifier, None)
            if revoke:
                self.devices = {k: v for k, v in self.devices.items() if k != identifier}

    def hosts(self):
        if not self.enabled():
            return []
        result = []
        for host in sorted(self.devices.values(), key=lambda item: (item["hostname"], item["id"])):
            if host["health"] != "stale" and time.time() - host["at"] > servers.MAX_AGE:
                host = dict(
                    host,
                    health="stale",
                    checks={"observation": dict(host["checks"]["observation"], status="unknown")},
                    incidents=[
                        {
                            "project": host["id"],
                            "label": "Server observation",
                            "detail": "Last observation is stale",
                        }
                    ],
                )
            result.append(host)
        return result

    def sync(self, observe=False, *, deadline=None):
        if not self.enabled():
            return {}
        wait = -1 if deadline is None else max(0, deadline - time.monotonic())
        if not self.lock.acquire(timeout=wait):
            raise TimeoutError("Receiver busy")
        try:
            if not observe and time.monotonic() - self.last < 2:
                return {}
            config = read_config(self.project)
            if not config:
                return {}
            operation = {
                "action": "sync",
                "observe": observe,
                "after": {k: v["at"] for k, v in self.devices.items()},
            }
            if deadline is None:
                data = remote(operation)
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Receiver round expired")
                data = remote(operation, timeout=remaining)
                if time.monotonic() >= deadline:
                    raise TimeoutError("Receiver round expired")
            if data.get("certificate") != config["certificate"] or len(data["devices"]) > 16:
                raise ReceiverError("Receiver identity changed.")
            updated = {}
            invalid_samples = 0
            for row in data["devices"]:
                try:
                    key = row["id"]
                    if not re.fullmatch("[a-f0-9]{32}", key):
                        invalid_samples += 1
                        continue
                    current = self.devices.get(key)
                    if current and row["at"] == current["at"]:
                        updated[key] = current
                    elif not current or row["at"] > current["at"]:
                        updated[key] = _island(row)
                        if key in self.requested_modes:
                            updated[key]["observer_mode"] = self.requested_modes[key]
                    else:
                        updated[key] = current
                        invalid_samples += 1
                except TRANSPORT_ERRORS:
                    invalid_samples += 1
                    # An invalid node cannot suppress unrelated healthy machines.
                    if (
                        isinstance(row, dict)
                        and isinstance(row.get("id"), str)
                        and row["id"] in self.devices
                    ):
                        updated[row["id"]] = self.devices[row["id"]]
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("Receiver round expired")
            self.devices = updated
            self.invalid_samples = invalid_samples
            self.pending = set(data.get("pending", []))
            self.requested_modes = {
                k: v for k, v in self.requested_modes.items() if k in updated or k in self.pending
            }
            self.last = time.monotonic()
            return {k: data[k] for k in ("key", "at", "flows") if k in data}
        finally:
            self.lock.release()

    def status(self, identifier):
        self._active()
        self.sync()
        if identifier in self.devices:
            return {
                "state": "done",
                "host": self.devices[identifier]["id"],
                "label": self.devices[identifier]["hostname"],
            }
        return {"state": "waiting" if identifier in self.pending else "expired"}
