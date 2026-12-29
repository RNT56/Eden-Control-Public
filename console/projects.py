"""Operator-only project inventory, refresh coordination and searchable local memory."""

from concurrent.futures import ThreadPoolExecutor
from collections import Counter
import json
import os
from pathlib import Path
import re
import threading
import time

from adapters import catalog
from console.hosting import Hosting
from console.overview import stamp
from deploy import servers
import orchestration

INTERVAL = 3600
RETRY = 300
PAGE = 20


def read_catalog(root):
    path = root / ".local/catalog.json"
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Invalid catalog location")
    try:
        data = servers.read_record(path, catalog.MAX_RESPONSE)
    except FileNotFoundError:
        return {}
    if (
        not isinstance(data, dict)
        or data.get("schema") != "eden.catalog/v1"
        or type(data.get("generated_at")) is not int
        or data["generated_at"] < 1
        or not isinstance(data.get("projects"), dict)
        or not data["projects"]
    ):
        raise ValueError("Invalid inventory")
    for key, row in data["projects"].items():
        if (
            key not in catalog.PROJECTS
            or not isinstance(row, dict)
            or str(row.get("repository")).casefold() != catalog.PROJECTS[key][0].casefold()
            or any(
                not isinstance(row.get(name), list)
                for name in ("workflows", "open_issues", "blockers", "pause_findings")
            )
            or any(not isinstance(w, dict) for w in row["workflows"] + row["open_issues"])
            or any(not isinstance(b, str) for b in row["blockers"])
            or type(row.get("observed_at", 0)) is not int
        ):
            raise ValueError("Invalid project")
    return data


class CatalogSync:
    """One bounded job, shared by every tab and the hourly timer."""

    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.Lock()
        self.enabled = bool(catalog.PROJECTS) and all(
            os.getenv(name, "1") != "0" for name in ("EDEN_SYNC_ENABLED", "EDEN_CATALOG_SYNC_ENABLED")
        )
        self.info = dict(state="idle" if self.enabled else "disabled", attempted=0, completed=0, retry_at=0)

    def status(self):
        with self.lock:
            return dict(self.info)

    def start(self, *, automatic=False):
        now = int(time.time())
        with self.lock:
            if (
                not self.enabled
                or self.info["state"] == "running"
                or now < self.info["retry_at"]
                or (automatic and now < self.info.get("next_check", 0))
            ):
                return dict(self.info)
            path = self.root / ".local/catalog.json"
            try:
                signature = stamp(path)
                previous = read_catalog(self.root)
            except (OSError, ValueError, TypeError, RecursionError):
                self.info.update(state="invalid", retry_at=now + 60)
                return dict(self.info)
            selected = list(previous.get("projects") or catalog.PROJECTS)
            if automatic:
                if not previous:
                    return dict(self.info)
                # Retry only unavailable rows between full hourly checks.
                selected = []
                for key, row in previous["projects"].items():
                    failed = row.get("refresh_failed")
                    observed = (
                        previous["generated_at"]
                        if failed
                        else row.get("observed_at", previous["generated_at"])
                    )
                    if not 0 <= now - observed < (RETRY if failed else INTERVAL):
                        selected.append(key)
                if not selected:
                    return dict(self.info)
            self.info.update(state="running", attempted=now)
            threading.Thread(
                target=self._refresh, args=(previous, signature, selected), name="catalog", daemon=True
            ).start()
            return dict(self.info)

    def _refresh(self, previous, signature, selected):
        state = "failed"
        try:
            old = previous.get("projects", {})
            transport = catalog.GhTransport(deadline=time.monotonic() + 120)

            def collect(key):
                try:
                    row = catalog.inventory_project(key, transport, siblings=self.root.parent)
                    if row["inventory_complete"] and (
                        not old.get(key, {}).get("repository_id")
                        or old[key]["repository_id"] == row["repository_id"]
                    ):
                        return dict(row, observed_at=int(time.time()))
                except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
                    pass
                # Preserve the last successful observation with its original age.
                # A failed read cannot establish current branch protection.
                stored = old.get(key, {})
                observed = stored.get(
                    "observed_at",
                    previous.get("generated_at", 0) if stored.get("inventory_complete") else 0,
                )
                return dict(
                    stored,
                    repository=catalog.PROJECTS[key][0],
                    observed_at=observed,
                    inventory_complete=False,
                    refresh_failed=True,
                    branch_protected=None,
                    qualified=False,
                    readiness="blocked",
                    workflows=stored.get("workflows", []),
                    open_issues=stored.get("open_issues", []),
                    pause_findings=stored.get("pause_findings", []),
                    blockers=sorted(
                        set(stored.get("blockers", []))
                        | {
                            "github-metadata-unavailable-or-incomplete",
                            "project-qualification-required",
                            "operator-scope-required",
                        }
                    ),
                )

            rows = {
                k: dict(r, observed_at=r.get("observed_at", previous["generated_at"]))
                for k, r in old.items()
            }
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="github-read") as pool:
                rows.update(zip(selected, pool.map(collect, selected)))
            failed = [k for k, r in rows.items() if not r["inventory_complete"]]
            if len(failed) == len(rows):
                return
            data = dict(
                schema="eden.catalog/v1",
                provider="github-readonly-gh",
                qualified=False,
                generated_at=int(time.time()),
                projects=rows,
                sync_failed=failed,
            )
            catalog.write_catalog(
                data,
                root=self.root,
                unchanged=lambda: stamp(self.root / ".local/catalog.json") == signature,
            )
            state = "partial" if failed else "current"
        except (OSError, ValueError, TypeError, RecursionError):
            pass
        finally:
            now = int(time.time())
            with self.lock:
                self.info.update(
                    state=state,
                    completed=now,
                    retry_at=now + 60,
                    next_check=now + (RETRY if state != "current" else 60),
                )

    def run(self, stop):
        while self.enabled and not stop.is_set():
            self.start(automatic=True)
            stop.wait(60)


def health(row, current):
    workflows = row["workflows"]
    available = row.get("inventory_complete") is True
    checks = {
        "Current inventory": available and current,
        "Repository enabled": available and row.get("archived") is False and row.get("disabled") is False,
        "Protected default branch": available and row.get("branch_protected") is True,
        "Active workflow with known triggers": available
        and any(w.get("state") == "active" and w.get("trigger_inventory") == "parsed" for w in workflows),
        "No recorded pauses or workflow blockers": available
        and bool(workflows)
        and not row["pause_findings"]
        and not any(b.startswith("workflow-") for b in row["blockers"]),
    }
    return {"score": sum(checks.values()) * 20, "checks": checks}


def packages(root, key):
    """Read package names only. Never copy versions, URLs, scripts or workspace paths."""
    name = catalog.PROJECTS[key][1]
    if not name:
        return None
    path = root.parent / name / "package.json"
    if path.parent.is_symlink() or path.is_symlink():
        return None
    try:
        if not path.is_file() or path.stat().st_size > 256 * 1024:
            return None
        with path.open("rb") as file:
            content = file.read(256 * 1024 + 1)
        if len(content) > 256 * 1024:
            return None
        obj = json.loads(content)
        if not isinstance(obj, dict):
            return None
        result = {}
        for field in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
            group = obj.get(field, {})
            if not isinstance(group, dict):
                return None
            for package, ref in group.items():
                if isinstance(ref, str) and re.fullmatch(r"(?:@[\w.-]+/)?[\w.-]{1,160}", package):
                    result[package] = ref
        return result
    except (ValueError, OSError, RecursionError):
        return None


def dependency_map(root, rows, links):
    manifests = {key: packages(root, key) for key in rows}
    edges = set()
    for link in links:
        if link["source"] in rows and link["target"] in rows:
            edges.add((link["source"], link["target"], "Operator"))
    for source, row in rows.items():
        for flow in row["workflows"]:
            for target in flow.get("dependencies", []):
                if target in rows and target != source:
                    edges.add((source, target, "Workflow"))
        for ref in (manifests[source] or {}).values():
            for target in rows:
                if source == target:
                    continue
                repo, folder = catalog.PROJECTS[target]
                if ref.split("#")[0].removeprefix("github:").removeprefix("git+").removeprefix(
                    "https://github.com/"
                ).removesuffix(".git").casefold() == repo.casefold() or (
                    folder and ref in {f"file:../{folder}", f"link:../{folder}"}
                ):
                    edges.add((source, target, "package.json"))
    for key, row in rows.items():
        manifest = manifests[key]
        row["dependencies"] = {
            "outgoing": [[b, k] for a, b, k in sorted(edges) if a == key],
            "incoming": [[a, k] for a, b, k in sorted(edges) if b == key],
            "package_count": len(manifest) if manifest is not None else None,
            "shared": [
                [other, sorted(common)]
                for other, m in manifests.items()
                if other != key and (common := set(manifest or {}) & set(m or {}))
            ],
        }


class Projects:
    def __init__(self, root, clean):
        self.root = Path(root)
        self.sync = CatalogSync(root)
        self.hosting = Hosting()
        self.availability = None
        self.lock = threading.Lock()
        self.clean = clean
        self.signature = None
        self.payload_lock = threading.Lock()
        self.payload_key = None

    def encode(self, build):
        """One redacted response shared across tabs until a source or freshness changes."""
        local = self.root / ".local"
        paths = [
            local,
            local / "catalog.json",
            local / "security/availability.json",
            local / "orchestration.sqlite3",
            local / "orchestration.sqlite3-wal",
            self.root / "policies",
            self.root / "policies/example.json",
        ]
        for _, name in catalog.PROJECTS.values():
            if name:
                folder = self.root.parent / name
                paths.append(folder)
                if not folder.is_symlink():
                    paths.append(folder / "package.json")
        with self.payload_lock:
            try:
                key = (tuple(stamp(path) for path in paths), self.sync.status(), self.hosting.revision)
            except OSError:
                # An optional checkout may be inaccessible.
                key = object()
            now = int(time.time())
            if self.payload_key == key and self.created <= now < self.expires:
                return self.payload
            data = build()
            encoded = json.dumps(self.clean(data), separators=(",", ":"), allow_nan=False).encode()
            expiry = [row["observed_at"] + INTERVAL for row in data["catalog"].get("projects", {}).values()]
            expiry.extend(site.get("expires_at", 0) for site in data["hosting"]["sites"].values())
            self.expires = min((at for at in expiry if at > now), default=now + INTERVAL)
            self.created, self.payload_key, self.payload = now, key, encoded
            return encoded

    def _load(self):
        local = self.root / ".local"
        # Include directory and database permissions. Negative lookups are also invalidated.
        key = tuple(
            stamp(path)
            for path in (local, local / "orchestration.sqlite3", local / "orchestration.sqlite3-wal")
        )
        if self.signature != key:
            version, lessons, links = orchestration.project_records(self.root)
            index = {}
            ordered = []
            for item in reversed(lessons):
                safe = self.clean(item)
                words = " ".join(
                    str(safe.get(k, ""))
                    for k in ("text", "repository", "proposed_by", "kind", "mission_id", "reviewed_by")
                ).casefold()
                entry = (safe, words)
                index.setdefault(item["repository"].casefold(), []).append(entry)
                ordered.append(entry)
            self.ordered = ordered
            self.version, self.index, self.links = version, index, links
            self.counts = {
                repo: dict(Counter(item["status"] for item, _ in values)) for repo, values in index.items()
            }
            self.signature = key

    def _sites(self, keys, *, start=False):
        result = self.hosting.snapshot(keys, start=start)
        return self.availability.annotate(result) if self.availability else result

    def site_status(self, *, start=False):
        try:
            keys = read_catalog(self.root).get("projects", {})
        except (OSError, TypeError, ValueError, RecursionError):
            keys = {}
        return self._sites(keys, start=start)

    def workspace(self, policy):
        now = int(time.time())
        status = self.sync.status()
        try:
            data = read_catalog(self.root)
        except (OSError, TypeError, ValueError, RecursionError):
            data = {}
            status["state"] = "invalid"
        rows = data.get("projects", {})
        if status["state"] == "idle" and data.get("sync_failed"):
            status["state"] = "partial"
        with self.lock:
            self._load()
            version, links, counts = self.version, self.links, self.counts
        for key, row in rows.items():
            at = row.get("observed_at", data.get("generated_at", 0) if row.get("inventory_complete") else 0)
            fresh = 0 <= now - at < INTERVAL and status["state"] not in ("failed", "invalid")
            row.update(
                observed_at=at,
                health=health(row, fresh),
                qualified=False,
                readiness="blocked",
                memory=counts.get(row["repository"].casefold(), {}),
            )
            if row["repository"] == policy.get("repository"):
                row["permissions"] = policy
        dependency_map(self.root, rows, links)
        return dict(
            catalog=data,
            catalog_sync=status,
            hosting=self._sites(rows),
            control=dict(version=version, capabilities=orchestration.CAPABILITIES),
        )

    def memory(self, query):
        if set(query) - {"project", "status", "q", "offset"} or any(len(v) != 1 for v in query.values()):
            raise ValueError("Invalid memory filters")
        params = {k: v[0] for k, v in query.items()}
        project = params.get("project")
        status = params.get("status", "all")
        q = params.get("q", "")
        offset = params.get("offset", "0")
        if (
            (project != "all" and project not in catalog.PROJECTS)
            or status not in {"all", "pending", "accepted", "rejected"}
            or len(q) > 160
            or not re.fullmatch(r"[0-9]{1,8}", offset)
        ):
            raise ValueError("Invalid project search")
        offset = int(offset)
        projects = read_catalog(self.root).get("projects", {})
        if project != "all" and project not in projects:
            raise ValueError("Project unavailable")
        selected = {catalog.PROJECTS[key][0].casefold() for key in projects}
        terms = q.casefold().split()
        with self.lock:
            self._load()
            rows = (
                self.ordered
                if project == "all"
                else self.index.get(catalog.PROJECTS[project][0].casefold(), [])
            )
            version = self.version
        if project == "all":
            rows = [row for row in rows if row[0]["repository"].casefold() in selected]
        if terms or status != "all":
            rows = [
                (row, body)
                for row, body in rows
                if (status == "all" or row["status"] == status) and all(t in body for t in terms)
            ]
        return dict(
            items=[r for r, _ in rows[offset : offset + PAGE]],
            total=len(rows),
            offset=offset,
            version=version,
            limit=PAGE,
        )
