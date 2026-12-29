"""In-memory, per-source dashboard projections for authenticated local readers."""

from dataclasses import dataclass
import json
import secrets
import threading
import time

from deploy import servers

HOST_FIELDS = (
    "id",
    "hostname",
    "system_name",
    "health",
    "at",
    "source",
    "coordinator",
    "last_success",
    "sample_health",
    "last_refresh",
    "refresh_failed",
    "provider",
    "observer_mode",
    "labels_included",
    "threats_allowed",
    "memory_total",
    "disk_total",
    "cpu_count",
    "incidents",
    "canary",
    "image",
)
# These are the fields used for layout, matching, filtering and hover metrics.
ROW_FIELDS = ("id", "instance", "project", "label", "health", "kind", "status", "engine")


def project(host):
    result = {key: host[key] for key in HOST_FIELDS if key in host}
    result["samples"] = host.get("samples", [])[-1:]
    if host.get("coordinator"):
        result["last_success"] = host.get("sync", {}).get("fetched_at") or host.get("at")
    system = host.get("system", {})
    result["system"] = {key: system[key] for key in ("architecture", "uptime_seconds") if key in system}
    fleet = host.get("fleet") or {}
    result["fleet"] = {
        "at": fleet.get("at"),
        "complete": fleet.get("complete"),
        "rows": [
            [row.get(key) for key in ROW_FIELDS]
            + [row.get("usage", {}).get(key) for key in ("cpu_pct", "memory_bytes")]
            for row in fleet.get("containers", [])
        ],
    }
    return result


def stamp(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_uid,
        info.st_mode,
    )


@dataclass
class Entry:
    key: tuple
    revision: str
    host: dict
    summary: dict
    expires: int


class Overview:
    """One bounded cache per server. Recheck access and membership on every read."""

    def __init__(self, server, clean):
        self.server = server
        self.clean = clean
        self.lock = threading.Lock()
        self.entries = {}

    def _entry(self, key, identifier, read):
        cached = self.entries.get(identifier)
        now = int(time.time())
        if cached and cached.key == key and (not cached.expires or now < cached.expires):
            return cached
        host = read()
        if not host:
            return None
        expiry = host.get("at", 0) + (661 if identifier == "coordinator" else servers.MAX_AGE + 1)
        if expiry <= now:
            expiry = 0
        revision = secrets.token_hex(12)
        return Entry(key, revision, host, self.clean(dict(project(host), revision=revision)), expiry)

    def _collect(self):
        project_root = self.server.project
        current = {}
        live = project_root / ".local/coordinator/live.json"
        try:
            key = tuple(stamp(path) for path in (live.parent.parent, live.parent, live))
            if key[-1]:
                item = self._entry(key, "coordinator", self.server.coordinator_host)
                if item:
                    current["coordinator"] = item
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        available = True
        try:
            root = servers._root(project_root)
            profiles = servers._profiles(root)
        except (OSError, ValueError, TypeError):
            profiles = []
            available = False
        for profile in profiles:
            identifier = "server-" + profile["id"]
            try:
                path = servers._records(root, profile)
                key = (
                    tuple(profile.items()),
                    stamp(path.parent),
                    stamp(path),
                    *(
                        stamp(path / name)
                        for name in ("snapshot.json", "state.json", "history.json", "previous.json")
                    ),
                )
                current[identifier] = self._entry(key, identifier, lambda: servers._host(root, profile))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                available = False
        # The receiver accepts only advancing timestamps for a device. A stale
        # view is a new dict on each read and must still retain its revision.
        for host in self.server.setup.channel.hosts():
            identifier = host["id"]
            key = ("paired", host["at"], host["health"], host["hostname"])
            current[identifier] = self._entry(key, identifier, lambda: host)
        self.entries = current
        return available

    def connection_hosts(self):
        with self.lock:
            self._collect()
            return [entry.host for entry in self.entries.values()]

    def encode(self, known=()):
        with self.lock:
            available = self._collect()
            entries = tuple(self.entries.values())
        body = self.clean(
            {
                "schema": "eden.overview/v1",
                "profiles_available": available,
                "default_host": entries[0].host["id"] if entries else None,
                "observed_at": int(self.server.clock()),
                "sync": getattr(self.server, "sync_status", {"state": "pending"}),
                "columns": [*ROW_FIELDS, "cpu_pct", "memory_bytes"],
            }
        )
        # Only previously sanitized summaries may bypass Handler's redaction.
        body["hosts"] = [
            {"revision": entry.revision, "unchanged": True} if entry.revision in known else entry.summary
            for entry in entries
        ]
        return json.dumps(body, separators=(",", ":"), allow_nan=False).encode()

    def detail(self, revision, workload=None):
        with self.lock:
            self._collect()
            entry = next((item for item in self.entries.values() if item.revision == revision), None)
        if not entry:
            raise FileNotFoundError("Observation changed. Refresh the environment.")
        host = entry.host
        if workload is not None:
            for row in host.get("fleet", {}).get("containers", []):
                if row["id"] == workload:
                    return {"revision": revision, "workload": row}
            raise FileNotFoundError("Workload unavailable")
        detail = {k: v for k, v in host.items() if k not in {"services", "fleet"}}
        # Infrastructure only needs the coordinator start/restart counters.
        detail["fleet"] = {
            "containers": [
                {k: row.get(k) for k in ("project", "started_at", "restarts")}
                for row in host.get("fleet", {}).get("containers", [])
                if row.get("project") == "eden"
            ][:1]
        }
        return {"revision": revision, "host": detail}
