"""Read-only trial selection, receipt verification, redaction and artifact access."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from contextlib import closing
import sqlite3
import stat
import time
from typing import Any, Protocol
from urllib.parse import SplitResult, parse_qs, urlencode

from verifier.evidence import digest, recheck
from orchestration import rehearsal

Record = dict[str, Any]
Artifacts = dict[str, tuple[Path, str, str]]

TRIAL_ID = re.compile("[a-f0-9]{32}")
EVIDENCE_ERRORS = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    IndexError,
    sqlite3.Error,
    OverflowError,
    RecursionError,
)
PRIVATE_KEYS = re.compile(r"(?i)(password|credential|authorization|cookie|secret|token|private.?key)")
SECRET_VALUE = re.compile(
    r"(?i)(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|Bearer [A-Za-z0-9._-]{12,}|-----BEGIN [^-]*PRIVATE KEY-----)"
)


def clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: (
                item
                if key in {"tokens", "max_tokens"} and type(item) is int and item >= 0
                else "[redacted]"
                if PRIVATE_KEYS.search(key)
                else clean(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, str):
        return SECRET_VALUE.sub("[redacted]", re.sub(r"\x1b\[[0-9;]*m", "", value))
    return value


def bounded(path: str | Path, limit: int = 8 << 20) -> bytes:
    path = Path(path).absolute()
    for parent in (*reversed(path.parents), path):
        if parent.is_symlink():
            raise ValueError("unsafe local path")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("unsafe local file")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("local file too large")
    return data


def _browser_metadata(content: bytes) -> Record:
    """Extract optional browser details without requiring check logs to be JSON."""
    if not content.lstrip().startswith(b"{") or not (
        b'"browser"' in content or b'"environments"' in content
    ):
        return {}
    try:
        log = json.loads(content)
    except (ValueError, RecursionError):
        return {}
    if isinstance(log, dict):
        details = log.get("browser", log)
        if isinstance(details, dict) and (
            "browser" in log or isinstance(details.get("environments"), list)
        ):
            return details
    return {}


class Evidence:
    def __init__(self, project: str | Path, trial: str | None = None, summary: str | None = None) -> None:
        self.project = Path(project)
        self.directory = self.project / ".local/trials"
        if trial is not None and not TRIAL_ID.fullmatch(trial):
            raise ValueError("Invalid trial ID")
        self.trial = trial
        self.expected = summary
        self.root = self.directory / trial if trial else None

    def trials(self) -> list[str]:
        if self.directory.parent.is_symlink() or self.directory.is_symlink() or not self.directory.is_dir():
            return []
        rows = []
        for path in self.directory.iterdir():
            if TRIAL_ID.fullmatch(path.name) and not path.is_symlink() and path.is_dir():
                try:
                    # Ignore unfinished runs before opening their summaries. Selected
                    # runs and every file delivery still go through load() in full.
                    state = path / "state"
                    if not stat.S_ISDIR(state.lstat().st_mode) or not stat.S_ISREG(
                        (state / "eden.sqlite3").lstat().st_mode
                    ):
                        continue
                    rows.append((path.stat().st_mtime_ns, path.name))
                except OSError:
                    continue
        return [name for _, name in sorted(rows, reverse=True)]

    def load(self) -> tuple[Record, Artifacts]:
        if self.root is None:
            for name in self.trials():
                try:
                    return Evidence(self.project, name).load()
                except EVIDENCE_ERRORS:
                    continue
            raise FileNotFoundError("Verified evidence unavailable")
        raw_summary = bounded(self.root / "summary.json")
        identity = digest(raw_summary)
        if self.expected and identity != self.expected:
            raise ValueError("Trial changed")
        summary = json.loads(raw_summary)
        if (
            summary["schema"] != "eden.pilot-summary/v1"
            or summary["mode"] != "fixture-only"
            or summary["supervised_promotion_credit"] is not False
            or summary["positive"]["attempt"] == summary["negative"]["attempt"]
        ):
            raise ValueError("Unexpected trial")

        def url(name: str) -> str:
            return "/api/evidence/file?" + urlencode(
                {"name": name, "trial": self.trial, "summary": identity}
            )

        db = self.root / "state/eden.sqlite3"
        bounded(db, 16 << 20)
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            rows = {row["digest"]: dict(row) for row in connection.execute("SELECT * FROM evidence")}
            events = [dict(row) for row in connection.execute("SELECT * FROM events ORDER BY seq")]
            decisions = [dict(row) for row in connection.execute("SELECT * FROM decisions ORDER BY at")]
            tasks = {row["id"]: dict(row) for row in connection.execute("SELECT * FROM tasks")}
            deployments = [dict(row) for row in connection.execute("SELECT * FROM deployments")]
        files: Artifacts = {}
        manifests = []
        indexes = {}
        browsers = {}
        expires = None
        fresh = True
        for label in ("positive", "negative"):
            item = summary[label]
            record = rows.get(item["proof"])
            if (
                record is None
                or record["attempt"] != item["attempt"]
                or record["candidate"] != summary["candidate"]
                or record["task"] != item["task"]
                or record["decision"] != item["decision"]
            ):
                raise ValueError("evidence differs from coordinator ledger")
            lengths: dict[str, int] = {}
            captured: dict[str, bytes] = {}

            details: Record = {}

            def capture(name: str, content: bytes) -> None:
                lengths[name] = len(content)
                if name == "index.json":
                    captured[name] = content
                elif name.endswith(".log") and not details:
                    details.update(_browser_metadata(content))

            verdict = recheck(
                self.root,
                item["proof"],
                candidate=summary["candidate"],
                attempt=item["attempt"],
                now=record["created"],
                capture=capture,
            )
            if (
                verdict["decision"] != item["decision"]
                or verdict["task"] != item["task"]
                or verdict["base"] != summary["base"]
                or verdict["decision"] != ("accept" if label == "positive" else "reject")
                or verdict["expires"] != record["expires"]
                or verdict["created"] != record["created"]
                or verdict["cleanup"] != item["cleanup"]
                or verdict["checks"] != item["checks"]
            ):
                raise ValueError("wrong evidence identity")
            expires = min(expires, verdict["expires"]) if expires is not None else verdict["expires"]
            fresh = fresh and verdict["created"] <= time.time() < verdict["expires"]
            index = json.loads(captured["index.json"])
            browsers[label] = details
            indexes[label] = index
            paths = {"index.json": item["proof"]}
            targets = {}
            for observation in index["observations"]:
                paths.update(observation["files"])
                if any(name.endswith(".png") for name in observation["files"]):
                    targets.update(dict.fromkeys(observation["files"], observation["id"]))
            for relative, expected in paths.items():
                name = label + "/" + relative
                target = self.root / item["attempt"] / relative
                mime = "image/png" if relative.endswith(".png") else "application/json"
                files[name] = (target, expected, mime)
                parts = relative.split(".")
                manifests.append(
                    {
                        "name": name,
                        "mime": mime,
                        "digest": expected,
                        "bytes": lengths[relative],
                        "kind": "screenshot"
                        if mime == "image/png"
                        else "receipt"
                        if relative == "index.json"
                        else "log",
                        "type": "screenshot"
                        if mime == "image/png"
                        else "receipt"
                        if relative == "index.json"
                        else "log",
                        "label": relative,
                        "target": targets.get(relative),
                        "stage": parts[1] if mime == "image/png" else label,
                        "attempt": item["attempt"],
                        "url": url(name),
                    }
                )
        patch = self.project / "pilot/example.patch"
        if digest(bounded(patch)) != summary["patch"]["digest"]:
            raise ValueError("candidate patch changed")
        files["candidate.patch"] = (patch, summary["patch"]["digest"], "text/plain")
        manifests.append(
            {
                "name": "candidate.patch",
                "mime": "text/plain",
                "type": "diff",
                "label": "Reviewed candidate diff",
                "url": url("candidate.patch"),
            }
        )
        result = {
            "schema": "eden.console-evidence/v1",
            "integrity": {"verified": True, "status": "verified"},
            "trial": self.trial,
            "summary_digest": identity,
            "expires": expires,
            "candidate": summary["candidate"],
            "base": summary["base"],
            "decision": summary["positive"]["decision"],
            "cleanup": summary["positive"]["cleanup"],
            "attempt": summary["positive"]["attempt"],
            "checks": summary["positive"]["checks"],
            "positive": dict(summary["positive"], index=indexes["positive"], browser=browsers["positive"]),
            "negative": dict(summary["negative"], index=indexes["negative"], browser=browsers["negative"]),
            "positive_index": indexes["positive"],
            "negative_index": indexes["negative"],
            "browser": browsers["positive"],
            "files": manifests,
            "diff": {
                "name": "candidate.patch",
                "url": url("candidate.patch"),
                "paths": summary["patch"]["paths"],
            },
            "events": events,
            "timeline": events,
            "decisions": decisions,
            "fresh": fresh,
            "observed_at": int(time.time()),
            "published": any(task["pr"] is not None for task in tasks.values()),
            "deployed": any(item.get("observed") is not None for item in deployments),
            "current_state": tasks.get(summary["positive"]["task"], {}).get("state", "unknown"),
            "deployments": deployments,
            "limits": [
                "Reviewed local code",
                "Chromium mobile emulation",
                "No VM qualification",
                "No hosted or legal release clearance",
            ],
            "summary": summary,
            "indexes": indexes,
        }
        return clean(result), files

    def state(self, *, index: bool = False, offset: int = 0) -> Record:
        try:
            result, _ = self.load()
        except EVIDENCE_ERRORS:
            result = {
                "schema": "eden.console-evidence/v1",
                "available": False,
                "error": "Verified local evidence unavailable for this run",
                "files": [],
            }
        if index:
            trials = []
            names = self.trials()
            result["trial_page"] = dict(offset=offset, more=len(names) > offset + 10)
            for name in names[offset : offset + 10]:
                try:
                    if name == result.get("trial"):
                        row = result
                    else:
                        row, _ = Evidence(self.project, name).load()
                    trials.append(
                        {
                            key: row[key]
                            for key in ("trial", "attempt", "candidate", "fresh", "summary_digest")
                        }
                    )
                except EVIDENCE_ERRORS:
                    continue
            result["trials"] = trials
        return result

    def file(self, name: str) -> tuple[bytes, str]:
        _, files = self.load()
        if name not in files:
            raise FileNotFoundError("unknown evidence file")
        path, expected, mime = files[name]
        data = bounded(path)
        if digest(data) != expected:
            raise ValueError("changed evidence file")
        if mime == "application/json":
            data = json.dumps(clean(json.loads(data))).encode()
        elif mime == "text/plain":
            data = clean(data.decode()).encode()
        return data, mime


class EvidenceServer(Protocol):
    evidence: Evidence
    project: Path

    def control(self) -> Record: ...


def response(server: EvidenceServer, route: SplitResult) -> tuple[Record | bytes, str]:
    """The HTTP handler enforces session and origin checks before routing here."""
    params = (
        parse_qs(route.query, strict_parsing=True, keep_blank_values=True, max_num_fields=4)
        if route.query
        else {}
    )
    if any(len(values) != 1 for values in params.values()):
        raise ValueError("Invalid evidence selection")
    query = {key: values[0] for key, values in params.items()}
    choice = server.evidence
    binding = None
    if "mission" in query:
        mission = query.pop("mission")
        if route.path != "/api/evidence" or not TRIAL_ID.fullmatch(mission):
            raise ValueError("Invalid mission")
        row = next(
            (item for item in server.control()["missions"] if item["id"] == mission),
            None,
        )
        binding = rehearsal.evidence_binding(row)
        if not binding:
            raise FileNotFoundError("Mission proof unavailable")
        choice = Evidence(server.project, binding["trial"], binding["summary"])
    elif "trial" in query:
        expected = query.pop("summary", None)
        if expected is not None and not re.fullmatch("[a-f0-9]{64}", expected):
            raise ValueError("Invalid summary")
        choice = Evidence(server.project, query.pop("trial"), expected)
    if route.path == "/api/evidence" and (not query or query.get("index") == "1"):
        offset = query.pop("offset", "0")
        if query not in ({}, {"index": "1"}) or not re.fullmatch("[0-9]{1,6}", offset):
            raise ValueError("Invalid trial page")
        result = choice.state(index=bool(query), offset=int(offset))
        if (
            binding
            and result.get("available") is not False
            and (
                result["candidate"] != binding["candidate"]
                or result["base"] != binding["base"]
                or result["summary"]["patch"]["digest"] != binding["patch"]
                or any(result[k]["proof"] != binding[k] for k in ("positive", "negative"))
            )
        ):
            raise FileNotFoundError("Mission proof changed")
        return result, "application/json"
    elif route.path == "/api/evidence/file" and set(query) == {"name"}:
        data, mime = choice.file(query["name"])
        return data, mime
    else:
        raise ValueError("invalid evidence query")
