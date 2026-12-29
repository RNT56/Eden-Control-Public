"""Local supervised mission planning. This module never executes candidate code."""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from uuid import uuid4

from . import storage

ROLES = ("architect", "implementer", "reviewer", "verifier")
BUDGET = {"max_cost_cents": 0, "max_seconds": 900, "max_actions": 1, "max_tokens": 0}
LIMITS = {"max_cost_cents": 100000, "max_seconds": 86400, "max_actions": 1000, "max_tokens": 10000000}
SCOPES = {
    "architect": "Propose design and acceptance criteria for the approved objective.",
    "implementer": "Prepare a candidate patch within approved scope in a disposable workspace.",
    "reviewer": "Review the candidate independently and record findings.",
    "verifier": "Collect candidate-specific evidence using protected test profiles.",
}
CAPABILITIES = {
    "local_planning": True,
    "local_operator_bookkeeping": True,
    "automatic_execution": False,
    "production_actions": False,
    "worker": {
        "mode": "offline-capable",
        "qualification": "unqualified",
        "external_prerequisites": [
            "independently qualified disposable VM supervisor",
            "reviewed fixed command profile",
            "trusted evidence collector",
        ],
    },
}


def _encoded(value):
    return storage.encode(value)


def _digest(value):
    return hashlib.sha256(_encoded(value).encode()).hexdigest()


def _text(value, label, maximum=4000):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
        raise ValueError(f"invalid {label}")
    return value.strip()


def _repository(value, wildcard=False):
    if wildcard and value == "*":
        return value
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", value
    ):
        raise ValueError("invalid repository")
    return value


def _budget(value):
    if not isinstance(value, dict) or set(value) != set(BUDGET):
        raise ValueError("budget requires all four explicit limits")
    if any(type(value[key]) is not int or not 0 <= value[key] <= LIMITS[key] for key in BUDGET):
        raise ValueError("invalid budget limit")
    if value["max_seconds"] < 1 or value["max_actions"] < 1:
        raise ValueError("time and action budgets must be positive")
    return copy.deepcopy(value)


def _empty():
    return {
        "schema": "eden.orchestration/v1",
        "version": 0,
        "controls": {"version": 0, "emergency_stop": False, "pauses": []},
        "missions": [],
        "lessons": [],
    }


def _connection(root, create):
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError("project root does not exist")
    local = root / ".local"
    try:
        value = local.lstat()
    except FileNotFoundError:
        if not create:
            return None
        local.mkdir(mode=0o700, exist_ok=True)
        value = local.lstat()
    if not stat.S_ISDIR(value.st_mode) or value.st_uid != os.getuid() or value.st_mode & 0o077:
        raise ValueError("local state directory must be private and operator-owned")
    path = local / "orchestration.sqlite3"
    try:
        value = path.lstat()
    except FileNotFoundError:
        if not create:
            return None
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            # Another writer won first creation. Validate its file just like our own.
            pass
        else:
            os.close(descriptor)
        value = path.lstat()
    if (
        not stat.S_ISREG(value.st_mode)
        or value.st_nlink != 1
        or value.st_uid != os.getuid()
        or value.st_mode & 0o077
    ):
        raise ValueError("unsafe orchestration state file")
    connection = sqlite3.connect(
        path if create else path.as_uri() + "?mode=ro", uri=not create, timeout=5, isolation_level=None
    )
    connection.row_factory = sqlite3.Row
    try:
        if not create:
            connection.execute("PRAGMA query_only=ON")
            # A first writer may have created the file but not yet committed the schema.
            if not connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                connection.close()
                return None
        elif connection.execute("PRAGMA user_version").fetchone()[0] == 0:
            _initialize(connection)
        return connection
    except BaseException:
        connection.close()
        raise


def _initialize(connection):
    connection.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
              BEGIN SELECT RAISE(ABORT,'append only'); END;
            CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
              BEGIN SELECT RAISE(ABORT,'append only'); END;
        """)
    connection.execute("INSERT OR IGNORE INTO state VALUES(1,?)", (_encoded(_empty()),))
    connection.commit()


def _lessons(state, repository):
    return [
        lesson
        for lesson in state["lessons"]
        if lesson["repository"] == repository and lesson["status"] == "accepted"
    ]


def _approval_digest(state, mission, stage, lessons=None):
    return _digest(
        {
            "mission": mission["id"],
            "repository": mission["repository"],
            "objective": mission["objective"],
            "expires_at": mission["expires_at"],
            "role": stage["role"],
            "scope": stage["scope"],
            "budget": stage["budget"],
            "lessons": lessons if lessons is not None else _lessons(state, mission["repository"]),
        }
    )


def _effective(state, mission, stage, now, approval_digest=None):
    if stage["status"] in ("completed", "failed"):
        return stage["status"]
    if state["controls"]["emergency_stop"]:
        return "emergency-stopped"
    if any(
        pause["repository"] in ("*", mission["repository"]) and pause["role"] in ("*", stage["role"])
        for pause in state["controls"]["pauses"]
    ):
        return "paused"
    approval = stage.get("approval")
    if now >= mission["expires_at"] or (approval and now >= approval["expires_at"]):
        return "expired"
    if stage["status"] in ("approved", "in-progress"):
        if (
            not approval
            or approval.get("revoked_at")
            or approval["digest"] != (approval_digest or _approval_digest(state, mission, stage))
        ):
            return "proposed"
        if any(
            previous["status"] != "completed"
            for previous in mission["stages"][: ROLES.index(stage["role"])]
        ):
            return "waiting"
    return stage["status"]


def _snapshot(state, events, now):
    view = copy.deepcopy(state)
    view.update(at=now, capabilities=copy.deepcopy(CAPABILITIES), events=events)
    accepted = {}
    for lesson in state["lessons"]:
        if lesson["status"] == "accepted":
            accepted.setdefault(lesson["repository"], []).append(lesson)
    for mission in view["missions"]:
        lessons = accepted.get(mission["repository"], [])
        mission["reviewed_lessons"] = copy.deepcopy(lessons)
        for stage in mission["stages"]:
            approval = _approval_digest(state, mission, stage, lessons)
            stage["approval_digest"] = approval
            stage["effective_status"] = _effective(state, mission, stage, now, approval)
    return view


def _read_state(root, *, history):
    connection = _connection(root, False)
    if connection is None:
        return _empty(), []
    try:
        connection.execute("BEGIN")
        state = storage.read(connection)
        events = (
            [
                json.loads(row[0])
                for row in connection.execute("SELECT body FROM events ORDER BY seq DESC LIMIT 100")
            ]
            if history
            else []
        )
        return state, events
    finally:
        connection.close()


def control_summary(root) -> dict:
    db = _connection(root, False)
    if db is None:
        controls, count = _empty()["controls"], 0
    else:
        try:
            db.execute("BEGIN")
            controls, count = storage.summary(db)
        finally:
            db.close()
    return dict(controls=controls, mission_count=count, capabilities=copy.deepcopy(CAPABILITIES))


def snapshot(root, *, clock=None):
    """Read local mission state without initializing a database or making changes."""
    state, events = _read_state(root, history=True)
    return _snapshot(state, events, int((clock or time.time)()))


def project_records(root):
    """Read only the fields needed for project memory. Avoid expanding mission approvals."""
    state, _ = _read_state(root, history=False)
    return state["version"], state["lessons"], state.get("dependencies", [])


def _mission(state, payload):
    matches = [mission for mission in state["missions"] if mission["id"] == payload.get("mission_id")]
    if len(matches) != 1:
        raise ValueError("unknown mission")
    mission = matches[0]
    if (
        type(payload.get("expected_version")) is not int
        or payload["expected_version"] != mission["version"]
    ):
        raise ValueError("stale mission version")
    return mission


def _stage(mission, payload):
    role = payload.get("role")
    if role not in ROLES:
        raise ValueError("unknown role")
    return next(stage for stage in mission["stages"] if stage["role"] == role)


def _invalidate(mission, now):
    for stage in mission["stages"]:
        if stage["status"] in ("approved", "in-progress"):
            stage["status"] = "proposed"
            if stage["approval"]:
                stage["approval"]["revoked_at"] = now


def _identifier():
    return uuid4().hex


def _create(state: dict, payload: dict, actor: str, now: int, identifier=_identifier) -> dict:
    repository = _repository(payload.get("repository"))
    objective = _text(payload.get("objective"), "objective")
    expires = payload.get("expires_at", now + 86400)
    if type(expires) is not int or not now < expires <= now + 7 * 86400:
        raise ValueError("mission expiry must be within seven days")
    budgets = payload.get("budgets", {})
    if not isinstance(budgets, dict) or set(budgets) - set(ROLES):
        raise ValueError("unknown role budget")
    scope = _text(payload.get("scope", objective), "scope")
    mission = {
        "id": identifier(),
        "repository": repository,
        "objective": objective,
        "created_at": now,
        "created_by": actor,
        "expires_at": expires,
        "version": 1,
        "stages": [],
    }
    for role in ROLES:
        mission["stages"].append(
            {
                "role": role,
                "status": "proposed",
                "scope": scope + "\n" + SCOPES[role],
                "budget": _budget(budgets.get(role, BUDGET)),
                "approval": None,
                "started_at": None,
                "report": None,
            }
        )
    state["missions"].append(mission)
    return {"mission_id": mission["id"]}


def _pause(state: dict, payload: dict, actor: str, now: int) -> dict:
    action = payload["action"]
    repository = _repository(payload.get("repository"), wildcard=True)
    role = payload.get("role")
    if role not in (*ROLES, "*"):
        raise ValueError("unknown role")
    controls = state["controls"]
    if action == "resume" and (
        type(payload.get("controls_version")) is not int
        or payload["controls_version"] != controls["version"]
    ):
        raise ValueError("stale controls version")
    controls["pauses"] = [
        entry for entry in controls["pauses"] if (entry["repository"], entry["role"]) != (repository, role)
    ]
    if action == "pause":
        controls["pauses"].append({"repository": repository, "role": role, "actor": actor, "at": now})
    controls["version"] += 1
    return {"repository": repository, "role": role}


def _stop(state: dict, payload: dict, actor: str, now: int) -> dict:
    action = payload["action"]
    controls = state["controls"]
    reason = _text(payload.get("reason"), "reason", 1000)
    if action == "reset-emergency-stop" and (
        type(payload.get("controls_version")) is not int
        or payload["controls_version"] != controls["version"]
    ):
        raise ValueError("stale controls version")
    controls.update(emergency_stop=action == "emergency-stop", reason=reason, actor=actor, at=now)
    controls["version"] += 1
    if action == "emergency-stop":
        for mission in state["missions"]:
            _invalidate(mission, now)
            mission["version"] += 1
    return {"emergency_stop": controls["emergency_stop"]}


def _dependency(state: dict, payload: dict, actor: str, now: int) -> dict:
    action = payload["action"]
    from adapters.catalog import PROJECTS

    source, target = payload.get("source"), payload.get("target")
    if source not in PROJECTS or target not in PROJECTS or source == target:
        raise ValueError("Select two distinct catalog projects.")
    if type(payload.get("version")) is not int or state["version"] != payload["version"]:
        raise ValueError("Project records changed. Refresh and review the link again.")
    links = state.setdefault("dependencies", [])
    found = next((d for d in links if (d["source"], d["target"]) == (source, target)), None)
    if action == "add-dependency":
        if found:
            raise ValueError("Dependency already recorded.")
        links.append(dict(source=source, target=target, by=actor, at=now))
    else:
        if not found:
            raise ValueError("Dependency already removed.")
        links.remove(found)
    return {"source": source, "target": target}


def _propose_lesson(state: dict, payload: dict, actor: str, now: int, identifier=_identifier) -> dict:
    kind = payload.get("kind")
    if kind not in ("memory", "policy"):
        raise ValueError("unknown lesson kind")
    lesson = {
        "id": identifier(),
        "repository": _repository(payload.get("repository")),
        "kind": kind,
        "text": _text(payload.get("text"), "lesson"),
        "status": "pending",
        "proposed_by": actor,
        "proposed_at": now,
        "reviewed_by": None,
        "reviewed_at": None,
    }
    state["lessons"].append(lesson)
    return {"lesson_id": lesson["id"]}


def _review_lesson(state: dict, payload: dict, actor: str, now: int) -> dict:
    lessons = [lesson for lesson in state["lessons"] if lesson["id"] == payload.get("lesson_id")]
    if len(lessons) != 1 or lessons[0]["status"] != "pending":
        raise ValueError("lesson is unavailable for review")
    decision = payload.get("decision")
    if decision not in ("accept", "reject"):
        raise ValueError("unknown review decision")
    lesson = lessons[0]
    lesson.update(
        status="accepted" if decision == "accept" else "rejected", reviewed_by=actor, reviewed_at=now
    )
    if decision == "accept":
        for mission in state["missions"]:
            if mission["repository"] == lesson["repository"]:
                _invalidate(mission, now)
                mission["version"] += 1
    return {"lesson_id": lesson["id"], "status": lesson["status"]}


def _record_stage(state: dict, mission: dict, stage: dict, payload: dict, actor: str, now: int) -> None:
    if stage["status"] != "in-progress":
        raise ValueError("stage has not started")
    outcome = payload.get("outcome")
    if outcome not in ("completed", "failed"):
        raise ValueError("unknown stage outcome")
    usage = payload.get("usage")
    names = {
        "cost_cents": "max_cost_cents",
        "seconds": "max_seconds",
        "actions": "max_actions",
        "tokens": "max_tokens",
    }
    if (
        not isinstance(usage, dict)
        or set(usage) != set(names)
        or any(type(value) is not int or value < 0 for value in usage.values())
    ):
        raise ValueError("explicit nonnegative usage required")
    exceeded = any(usage[key] > stage["budget"][limit] for key, limit in names.items())
    unavailable = _effective(state, mission, stage, now) != "in-progress"
    if outcome == "completed" and (exceeded or unavailable):
        raise ValueError("stage expired, paused or exceeded its approved budget")
    evidence = payload.get("evidence", [])
    if (
        not isinstance(evidence, list)
        or len(evidence) > 16
        or any(not isinstance(item, str) or not re.fullmatch(r"[a-f0-9]{64}", item) for item in evidence)
    ):
        raise ValueError("invalid evidence references")
    stage["report"] = {
        "actor": actor,
        "at": now,
        "outcome": outcome,
        "summary": _text(payload.get("summary"), "summary"),
        "evidence": evidence,
        "usage": usage,
        "verification": "operator-reported",
    }
    stage["status"] = outcome


def _change_stage(state: dict, payload: dict, actor: str, now: int, identifier=_identifier) -> dict:
    action = payload["action"]
    mission = _mission(state, payload)
    stage = _stage(mission, payload)
    if action in ("set-budget", "set-scope"):
        if stage["status"] in ("completed", "failed"):
            raise ValueError("recorded stages are immutable; create a new mission")
        if action == "set-budget":
            stage["budget"] = _budget(payload.get("budget"))
        else:
            stage["scope"] = _text(payload.get("scope"), "scope")
        _invalidate(mission, now)
    elif action == "approve-stage":
        if stage["status"] not in ("proposed", "approved"):
            raise ValueError("stage is unavailable for approval")
        if (
            _effective(state, mission, stage, now) in ("paused", "emergency-stopped")
            or now >= mission["expires_at"]
        ):
            raise ValueError("stage is paused, stopped or expired")
        expected = _approval_digest(state, mission, stage)
        if payload.get("approval_digest") != expected:
            raise ValueError("scope, budget or reviewed lessons changed")
        stage["approval"] = {
            "actor": actor,
            "at": now,
            "digest": expected,
            "expires_at": min(mission["expires_at"], now + stage["budget"]["max_seconds"]),
        }
        stage["status"] = "approved"
    elif action == "start-stage":
        if _effective(state, mission, stage, now) != "approved":
            raise ValueError("stage lacks current approval or completed prerequisites")
        stage.update(status="in-progress", started_at=now)
    elif action == "record-stage":
        _record_stage(state, mission, stage, payload, actor, now)
    mission["version"] += 1
    result = {"mission_id": mission["id"], "role": stage["role"], "status": stage["status"]}
    if action == "approve-stage":
        result.update(
            approval=copy.deepcopy(stage["approval"]),
            scope=stage["scope"],
            budget=copy.deepcopy(stage["budget"]),
        )
    if action == "record-stage":
        result["report"] = copy.deepcopy(stage["report"])
        # Completion and the draft commit together. Only an explicit review
        # can put a lesson in the approval digest of a future stage.
        if all(s["status"] == "completed" for s in mission["stages"]):
            reports = {s["role"]: s["report"] for s in mission["stages"]}
            text = (
                "For similar work, review the following recorded outcome.\n"
                + "Objective — "
                + mission["objective"][:800]
                + "\nReview — "
                + reports["reviewer"]["summary"][:1200]
                + "\nVerification — "
                + reports["verifier"]["summary"][:1200]
            )
            draft = _mutate(
                state,
                dict(action="propose-lesson", kind="memory", repository=mission["repository"], text=text),
                "Eden",
                now,
                identifier,
            )
            state["lessons"][-1].update(
                mission_id=mission["id"],
                evidence=list(
                    dict.fromkeys(ref for report in reports.values() for ref in report["evidence"])
                ),
            )
            result.update(draft)
    if action in ("set-budget", "set-scope"):
        result.update(scope=stage["scope"], budget=copy.deepcopy(stage["budget"]))
    return result


_COMMANDS = {
    "create-mission": _create,
    "pause": _pause,
    "resume": _pause,
    "emergency-stop": _stop,
    "reset-emergency-stop": _stop,
    "add-dependency": _dependency,
    "remove-dependency": _dependency,
    "propose-lesson": _propose_lesson,
    "review-lesson": _review_lesson,
    "approve-stage": _change_stage,
    "set-budget": _change_stage,
    "set-scope": _change_stage,
    "start-stage": _change_stage,
    "record-stage": _change_stage,
}


def _mutate(state: dict, payload: dict, actor: str, now: int, identifier=_identifier) -> dict:
    handler = _COMMANDS.get(payload["action"])
    if handler is None:
        raise ValueError("unknown action")
    if handler in (_create, _propose_lesson, _change_stage):
        return handler(state, payload, actor, now, identifier)
    return handler(state, payload, actor, now)


def _dry_run(view, payload):
    missions = [mission for mission in view["missions"] if mission["id"] == payload.get("mission_id")]
    if len(missions) != 1:
        raise ValueError("unknown mission")
    mission = missions[0]
    stage = _stage(mission, payload)
    return {
        "mission_id": mission["id"],
        "role": stage["role"],
        "repository": mission["repository"],
        "scope": stage["scope"],
        "effective_status": stage["effective_status"],
        "approval_digest": stage["approval_digest"],
        "budget": stage["budget"],
        "impact": "Local planning and operator-entered stage bookkeeping only.",
        "permissions": [
            "read local mission metadata",
            "write local mission state after explicit operator action",
        ],
        "external_permissions": [],
        "estimated_cost_cents": 0,
        "approved_cost_ceiling_cents": stage["budget"]["max_cost_cents"],
        "recovery": "Pause the repository or role. Emergency stop revokes outstanding stage approvals.",
        "worker": copy.deepcopy(CAPABILITIES["worker"]),
        "automatic_execution": False,
    }


def act(root, payload, *, include_snapshot=True, clock=None, identifier=_identifier):
    """Perform one authenticated local operator action, with transactional audit."""
    try:
        if not isinstance(payload, dict) or len(_encoded(payload)) > 32768:
            raise ValueError("invalid or oversized action")
        action = _text(payload.get("action"), "action", 64)
        if action == "dry-run":
            view = snapshot(root, clock=clock)
            return {"ok": True, "status": "dry-run", "result": _dry_run(view, payload), "snapshot": view}
        actor = _text(payload.get("actor"), "operator actor", 100)
        connection = _connection(root, True)
        try:
            connection.execute("BEGIN IMMEDIATE")
            storage.migrate(connection)
            now = int((clock or time.time)())
            if action in ("pause", "resume"):
                result, before, after = storage.control_change(
                    connection, lambda state: _mutate(state, payload, actor, now, identifier)
                )
            else:
                state = storage.read(connection)
                before = _digest(state)
                result = _mutate(state, payload, actor, now, identifier)
                state["version"] += 1
                after = _digest(state)
                storage.save(connection, state)
            event = {
                "id": identifier(),
                "action": action,
                "actor": actor,
                "at": now,
                "before": before,
                "after": after,
                "result": result,
            }
            connection.execute("INSERT INTO events(body) VALUES(?)", (_encoded(event),))
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        response = {"ok": True, "status": "recorded", "result": result}
        if include_snapshot:
            response["snapshot"] = snapshot(root, clock=clock)
        return response
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as error:
        return {"ok": False, "status": "blocked", "error": str(error)}


__all__ = ["snapshot", "act", "ROLES", "BUDGET"]
