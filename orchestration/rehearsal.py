"""Execute four fixed reviewed Sample jobs on the operator host, outside the VPS."""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any
from uuid import uuid4

from adapters.publisher import validate_patch
from pilot.fixture import BASE, TREE, HEAD, PATCH, build_base, commit_candidate
from verifier.evidence import digest, encoded, private_write, read_file
from . import BUDGET, ROLES, SCOPES, act, snapshot

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXTURE = "example-text-v1"
OBJECTIVE = "Reproduce the reviewed text change through four supervised roles"
MAX_PACK = 64 << 20
GIT = shutil.which("git")


def _private_directory(path):
    path = Path(os.path.abspath(path))
    for ancestor in (*reversed(path.parents), path):
        if not ancestor.exists() and not ancestor.is_symlink():
            ancestor.mkdir(mode=0o700)
        if not ancestor.is_dir() or ancestor.is_symlink():
            raise ValueError("unsafe private artifact path")
    value = path.lstat()
    if not path.is_dir() or path.is_symlink() or value.st_uid != os.getuid() or value.st_mode & 0o077:
        raise ValueError("unsafe private artifact directory")
    return path


def _policy():
    policy = json.loads((PACKAGE_ROOT / "policies/example.json").read_bytes())
    patch = read_file(PACKAGE_ROOT / "pilot", "example.patch")
    checked = validate_patch(patch, policy)
    if (
        policy["repository"] != "example/sample-web"
        or policy["base_sha"] != BASE
        or checked["digest"] != PATCH
    ):
        raise ValueError("reviewed policy, base or patch changed")
    return policy, patch, checked


def _trial_binding(path, *, clock=None):
    raw = read_file(path, "summary.json")
    data = json.loads(raw)
    if (
        data["schema"] != "eden.pilot-summary/v1"
        or data["mode"] != "fixture-only"
        or data["supervised_promotion_credit"] is not False
        or data["base"] != BASE
        or data["candidate"] != HEAD
        or data["patch"]["digest"] != PATCH
        or data["positive"]["decision"] != "accept"
        or data["negative"]["decision"] != "reject"
        or min(data["positive"]["expiry"], data["negative"]["expiry"]) <= (clock or time.time)()
    ):
        raise ValueError("trial is foreign, incomplete or expired")
    return {
        "trial": path.name,
        "summary": digest(raw),
        "base": BASE,
        "candidate": HEAD,
        "patch": PATCH,
        "positive": data["positive"]["proof"],
        "negative": data["negative"]["proof"],
    }


def _scope(binding):
    return (
        "Fixed reviewed Sample fixture. Synthetic data only. No publication or deployment.\n"
        + encoded(binding).decode()
    )


def _trials(directory):
    return sorted(
        (path for path in directory.iterdir() if re.fullmatch(r"[a-f0-9]{32}", path.name)),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )


def proposal(root=None, *, trial_provider=_trials, clock=None):
    """Return the exact preset, with an immutable binding to an existing real trial."""
    try:
        _policy()
        trials = (Path(root) if root is not None else PACKAGE_ROOT) / ".local/trials"
        if trials.is_symlink() or trials.parent.is_symlink():
            raise ValueError("unsafe trial directory")
        for path in trial_provider(trials):
            try:
                if (
                    path.parent != trials
                    or not re.fullmatch(r"[a-f0-9]{32}", path.name)
                    or path.is_symlink()
                ):
                    continue
                binding = _trial_binding(path, clock=clock)
                return {
                    "fixture": FIXTURE,
                    "available": True,
                    "trial_binding": binding,
                    "create_payload": {
                        "action": "create-mission",
                        "repository": "example/sample-web",
                        "objective": OBJECTIVE,
                        "scope": _scope(binding),
                        "budgets": {role: copy.deepcopy(BUDGET) for role in ROLES},
                    },
                    "execution": "fixed reviewed local jobs on operator host, outside VPS",
                    "promotion_credit": False,
                    "automatic_approval": False,
                    "candidate_code_execution": False,
                    "external_actions": False,
                }
            except (ValueError, KeyError, TypeError, OSError):
                continue
        raise ValueError("no unexpired reviewed trial is available")
    except (ValueError, KeyError, TypeError, OSError) as error:
        return {"fixture": FIXTURE, "available": False, "reason": str(error), "promotion_credit": False}


def eligibility(mission, preset):
    """UI convenience only. execute independently checks every approval binding."""
    try:
        template = preset["create_payload"]
        return bool(
            preset["available"]
            and mission["repository"] == template["repository"]
            and mission["objective"] == template["objective"]
            and [stage["role"] for stage in mission["stages"]] == list(ROLES)
            and all(
                stage["scope"] == template["scope"] + "\n" + SCOPES[stage["role"]]
                and stage["budget"] == template["budgets"][stage["role"]]
                for stage in mission["stages"]
            )
        )
    except (KeyError, TypeError):
        return False


def evidence_binding(mission: dict[str, Any] | None) -> dict[str, str] | None:
    """Recognize the immutable review scope, even after its proof has expired."""
    if mission is None:
        return None
    try:
        binding = json.loads(mission["stages"][0]["scope"].split("\n")[1])
        if (
            set(binding) != {"trial", "summary", "base", "candidate", "patch", "positive", "negative"}
            or binding["base"] != BASE
            or binding["candidate"] != HEAD
            or binding["patch"] != PATCH
            or not re.fullmatch("[a-f0-9]{32}", binding["trial"])
            or not all(
                re.fullmatch("[a-f0-9]{64}", binding[k]) for k in ("summary", "positive", "negative")
            )
        ):
            return None
        scope = _scope(binding)
        if (
            mission["repository"] == "example/sample-web"
            and mission["objective"] == OBJECTIVE
            and [s["role"] for s in mission["stages"]] == list(ROLES)
            and all(s["scope"] == scope + "\n" + SCOPES[s["role"]] for s in mission["stages"])
        ):
            return binding
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        pass
    return None


def _bound_preset(mission):
    # Resolve a prior preset from the fixed trial directory. There is no pathname
    # or command field in the execution payload.
    template = proposal()
    if eligibility(mission, template):
        return template
    trials = PACKAGE_ROOT / ".local/trials"
    for path in trials.iterdir():
        if not re.fullmatch(r"[a-f0-9]{32}", path.name) or path.is_symlink():
            continue
        try:
            binding = _trial_binding(path)
            older = copy.deepcopy(template)
            older.update(available=True, trial_binding=binding)
            older["create_payload"] = {
                "action": "create-mission",
                "repository": "example/sample-web",
                "objective": OBJECTIVE,
                "scope": _scope(binding),
                "budgets": {role: copy.deepcopy(BUDGET) for role in ROLES},
            }
            if eligibility(mission, older):
                return older
        except (ValueError, KeyError, TypeError, OSError):
            continue
    raise ValueError("mission does not match the reviewed fixture scope and budgets")


def _guard(root, mission_id, role, actor, *, status):
    missions = [mission for mission in snapshot(root)["missions"] if mission["id"] == mission_id]
    if len(missions) != 1:
        raise ValueError("unknown mission")
    mission = missions[0]
    preset = _bound_preset(mission)
    stage = next(stage for stage in mission["stages"] if stage["role"] == role)
    approval = stage["approval"]
    if (
        stage["effective_status"] != status
        or not approval
        or approval["actor"] != actor
        or approval["digest"] != stage["approval_digest"]
        or approval.get("revoked_at")
    ):
        raise ValueError("stage lacks the current authenticated operator approval")
    return mission, stage, preset


def _git(arguments, cwd, logs, *, data=None, environment=None):
    if GIT is None:
        raise ValueError("reviewed Git executable is unavailable")
    env = {
        "PATH": os.defpath,
        "HOME": str(cwd),
        "LANG": "C",
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_COUNT": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_NO_REPLACE_OBJECTS": "1",
    }
    env.update(environment or {})
    proc = subprocess.run(
        [
            GIT,
            "-c",
            "core.hooksPath=" + os.devnull,
            "-c",
            "core.fsmonitor=false",
            "-c",
            "protocol.allow=never",
            "-c",
            "pack.window=0",
            "-c",
            "pack.threads=1",
            "-c",
            "core.compression=1",
            *arguments,
        ],
        cwd=cwd,
        env=env,
        input=data,
        capture_output=True,
        timeout=30,
        shell=False,
    )
    logs.append(
        {
            "operation": arguments[0] if arguments else "git",
            "exit": proc.returncode,
            "stdout_bytes": len(proc.stdout),
            "stderr_bytes": len(proc.stderr),
        }
    )
    if proc.returncode or len(proc.stdout) > MAX_PACK:
        raise ValueError("fixed Git operation failed or exceeded its output bound")
    return proc.stdout


def _bare(directory, logs):
    empty = directory / "empty-template"
    empty.mkdir()
    repository = directory / "candidate.git"
    _git(
        ["init", "--bare", "--object-format=sha1", "--template=" + str(empty), str(repository)],
        directory,
        logs,
    )
    # Only the reviewed base is a history boundary. No checkout or hook runs.
    (repository / "shallow").write_text(BASE + "\n")
    return repository


def _architect(binding, scratch, logs, previous):
    policy, _, checked = _policy()
    path = PACKAGE_ROOT / ".local/trials" / binding["trial"]
    if _trial_binding(path) != binding:
        raise ValueError("bound trial changed")
    return {
        "repository": policy["repository"],
        "base": BASE,
        "candidate": HEAD,
        "patch": checked,
        "acceptance_criteria": policy["acceptance"],
        "protected_checks": policy["required_checks"],
        "release_checks_outstanding": policy["release_checks"],
        "data": "synthetic-only",
        "trial_binding": binding,
    }, {}


def _implementer(binding, scratch, logs, previous):
    _, patch, checked = _policy()
    repository = _bare(scratch, logs)
    gitdir = ["--git-dir=" + str(repository)]
    build_base(lambda args, **kw: _git([*gitdir, *args], scratch, logs, **kw))
    _git([*gitdir, "read-tree", BASE], scratch, logs)
    _git([*gitdir, "apply", "--cached", "--whitespace=error-all", "-"], scratch, logs, data=patch)
    tree = _git([*gitdir, "write-tree"], scratch, logs).decode().strip()
    if tree != TREE:
        raise ValueError("candidate tree mismatch")
    candidate = commit_candidate(lambda args, **kw: _git([*gitdir, *args], scratch, logs, **kw))
    if candidate != HEAD:
        raise ValueError("candidate revision mismatch")
    actual = _git(
        [*gitdir, "diff", "--no-ext-diff", "--no-textconv", "--binary", BASE, HEAD], scratch, logs
    )
    if actual != patch or digest(actual) != PATCH:
        raise ValueError("reconstructed patch mismatch")
    names = _git([*gitdir, "rev-list", "--objects", HEAD], scratch, logs)
    identifiers = b"\n".join(line.split(b" ", 1)[0] for line in names.splitlines()) + b"\n"
    pack = _git([*gitdir, "pack-objects", "--stdout"], scratch, logs, data=identifiers)
    return {
        "base": BASE,
        "candidate": candidate,
        "tree": tree,
        "patch": checked,
        "pack_sha256": digest(pack),
        "pack_bytes": len(pack),
        "checkout_executed": False,
        "candidate_scripts_executed": False,
    }, {"candidate.pack": pack}


def _previous(root, mission, role, binding):
    stage = next(stage for stage in mission["stages"] if stage["role"] == role)
    refs = stage["report"]["evidence"]
    if len(refs) != 1:
        raise ValueError("prior stage has no unique execution receipt")
    directory = Path(root) / ".local/supervised" / mission["id"] / role
    matches = []
    for path in directory.iterdir():
        if path.is_symlink() or not re.fullmatch(r"[a-f0-9]{32}", path.name):
            continue
        raw = read_file(path, "index.json")
        if digest(raw) == refs[0]:
            index = json.loads(raw)
            if (
                index["mission"] != mission["id"]
                or index["role"] != role
                or index["fixture"] != FIXTURE
                or index["status"] != "completed"
                or index["trial_binding"] != binding
                or index["actor"] != stage["approval"]["actor"]
                or index["approval"]["digest"] != stage["approval"]["digest"]
            ):
                raise ValueError("foreign stage receipt")
            if {entry.name for entry in path.iterdir()} != set(index["files"]) | {"index.json"}:
                raise ValueError("unexpected prior execution artifacts")
            for name, sha in index["files"].items():
                if digest(read_file(path, name, MAX_PACK)) != sha:
                    raise ValueError("prior artifact changed")
            matches.append((path, index))
    if len(matches) != 1:
        raise ValueError("prior execution receipt unavailable or ambiguous")
    return matches[0]


def _reviewer(binding, scratch, logs, previous):
    path, index = previous
    report = json.loads(read_file(path, "result.json"))
    pack = read_file(path, "candidate.pack", MAX_PACK)
    if report["candidate"] != HEAD or report["pack_sha256"] != digest(pack):
        raise ValueError("implementer artifact binding mismatch")
    repository = _bare(scratch, logs)
    gitdir = ["--git-dir=" + str(repository)]
    _git([*gitdir, "unpack-objects"], scratch, logs, data=pack)
    _git([*gitdir, "fsck", "--connectivity-only", "--no-reflogs", HEAD], scratch, logs)
    patch = _git([*gitdir, "diff", "--no-ext-diff", "--no-textconv", "--binary", BASE, HEAD], scratch, logs)
    policy, expected, checked = _policy()
    independent = validate_patch(patch, policy)
    tree = _git([*gitdir, "rev-parse", HEAD + "^{tree}"], scratch, logs).decode().strip()
    if patch != expected or independent != checked or tree != TREE:
        raise ValueError("independent candidate scope check failed")
    return {
        "base": BASE,
        "candidate": HEAD,
        "tree": tree,
        "patch": independent,
        "independent_temporary_repository": True,
        "implementer_receipt": digest(read_file(path, "index.json")),
        "verdict": "fixed-scope-match",
        "candidate_scripts_executed": False,
    }, {}


def _verifier(binding, scratch, logs, previous):
    trial = PACKAGE_ROOT / ".local/trials" / binding["trial"]
    if _trial_binding(trial) != binding:
        raise ValueError("bound trial changed")
    from pilot.review import review

    data, row = review(trial, reject=False)
    return {
        "candidate": HEAD,
        "base": BASE,
        "positive": data["positive"]["decision"],
        "negative": data["negative"]["decision"],
        "positive_proof": data["positive"]["proof"],
        "negative_proof": data["negative"]["proof"],
        "checks": data["positive"]["checks"],
        "coordinator_state": row["state"],
        "proof_rehashed": True,
        "browser_tests_rerun": False,
        "publication_enabled": False,
        "deployed": False,
    }, {}


JOBS = {"architect": _architect, "implementer": _implementer, "reviewer": _reviewer, "verifier": _verifier}


def execute(root, payload):
    """Execute one already-approved fixed role. Never approve a stage implicitly."""
    directory = None
    started_run = False
    begin = time.monotonic()
    try:
        root = Path(root).resolve(strict=True)
        if (
            not isinstance(payload, dict)
            or set(payload) - {"mission_id", "role", "expected_version", "actor"}
            or payload.get("role") not in ROLES
            or not isinstance(payload.get("actor"), str)
            or not re.fullmatch(r"[a-f0-9]{32}", payload.get("mission_id", ""))
        ):
            raise ValueError("invalid fixed execution request")
        mission_id, role, actor = payload["mission_id"], payload["role"], payload["actor"]
        mission, stage, preset = _guard(root, mission_id, role, actor, status="approved")
        if (
            type(payload.get("expected_version")) is not int
            or mission["version"] != payload["expected_version"]
        ):
            raise ValueError("stale mission version")
        _policy()
        prior = (
            _previous(root, mission, ROLES[ROLES.index(role) - 1], preset["trial_binding"])
            if role != "architect"
            else None
        )
        started = act(root, {"action": "start-stage", **payload})
        if not started["ok"]:
            return started
        started_run = True
        directory = _private_directory(Path(root) / ".local/supervised" / mission_id / role / uuid4().hex)
        begin = time.monotonic()
        logs = []
        with tempfile.TemporaryDirectory(prefix="eden-supervised-") as temporary:
            result, attachments = JOBS[role](preset["trial_binding"], Path(temporary), logs, prior)
        elapsed = time.monotonic() - begin
        _guard(root, mission_id, role, actor, status="in-progress")
        artifacts = {"result.json": encoded(result), "commands.json": encoded(logs), **attachments}
        for name, data in artifacts.items():
            private_write(directory / name, data)
        index = {
            "schema": "eden.supervised-execution/v1",
            "fixture": FIXTURE,
            "mission": mission_id,
            "role": role,
            "actor": actor,
            "status": "completed",
            "approval": copy.deepcopy(stage["approval"]),
            "trial_binding": preset["trial_binding"],
            "elapsed_seconds": round(elapsed, 6),
            "command_count": len(logs),
            "files": {name: digest(data) for name, data in artifacts.items()},
            "temporary_cleanup": "confirmed",
            "promotion_credit": False,
            "external_actions": False,
            "candidate_scripts_executed": False,
        }
        private_write(directory / "index.json", encoded(index))
        proof = digest(encoded(index))
        current = next(item for item in snapshot(root)["missions"] if item["id"] == mission_id)
        recorded = act(
            root,
            {
                "action": "record-stage",
                "actor": actor,
                "mission_id": mission_id,
                "role": role,
                "expected_version": current["version"],
                "outcome": "completed",
                "summary": f"Executed fixed reviewed {role} job, measured artifacts retained.",
                "evidence": [proof],
                "usage": {"cost_cents": 0, "seconds": math.ceil(elapsed), "actions": 1, "tokens": 0},
            },
        )
        if not recorded["ok"]:
            return recorded
        recorded["result"].update(
            execution=index,
            proof=proof,
            artifact_directory=str(directory),
            result=result,
            promotion_credit=False,
        )
        return recorded
    except (ValueError, KeyError, TypeError, OSError, StopIteration, subprocess.SubprocessError) as error:
        response = {"ok": False, "status": "blocked", "error": str(error)}
        if directory is not None:
            try:
                private_write(
                    directory / "failure.json",
                    encoded(
                        {
                            "schema": "eden.supervised-failure/v1",
                            "fixture": FIXTURE,
                            "error": str(error),
                            "promotion_credit": False,
                        }
                    ),
                )
            except OSError:
                response["failure_artifact_unavailable"] = True
            response["artifact_directory"] = str(directory)
        if started_run:
            current = next(
                (
                    mission
                    for mission in snapshot(root)["missions"]
                    if mission["id"] == payload["mission_id"]
                ),
                None,
            )
            if current is not None:
                failed = act(
                    root,
                    {
                        "action": "record-stage",
                        "actor": payload["actor"],
                        "mission_id": payload["mission_id"],
                        "role": payload["role"],
                        "expected_version": current["version"],
                        "outcome": "failed",
                        "summary": "Fixed reviewed job failed. " + str(error),
                        "usage": {
                            "cost_cents": 0,
                            "seconds": math.ceil(time.monotonic() - begin),
                            "actions": 1,
                            "tokens": 0,
                        },
                    },
                )
                response["failure_recorded"] = failed["ok"]
                response["snapshot"] = snapshot(root)
        return response


def demo(destination):
    """Explicit fictional approvals are confined to a new isolated demo database."""
    destination = Path(destination)
    if destination.exists():
        raise ValueError("demo root must be new")
    destination.mkdir(parents=True, mode=0o700)
    preset = proposal()
    if not preset["available"]:
        raise ValueError(preset["reason"])
    actor = "isolated-fixture-supervisor"
    created = act(destination, {**preset["create_payload"], "actor": actor})
    if not created["ok"]:
        raise ValueError(created["error"])
    mission_id = created["result"]["mission_id"]
    results = []
    for role in ROLES:
        mission = next(item for item in snapshot(destination)["missions"] if item["id"] == mission_id)
        stage = next(item for item in mission["stages"] if item["role"] == role)
        approval = act(
            destination,
            {
                "action": "approve-stage",
                "actor": actor,
                "mission_id": mission_id,
                "role": role,
                "expected_version": mission["version"],
                "approval_digest": stage["approval_digest"],
            },
        )
        if not approval["ok"]:
            raise ValueError(approval["error"])
        mission = next(item for item in approval["snapshot"]["missions"] if item["id"] == mission_id)
        result = execute(
            destination,
            {
                "actor": actor,
                "mission_id": mission_id,
                "role": role,
                "expected_version": mission["version"],
            },
        )
        if not result["ok"]:
            raise ValueError(result["error"])
        results.append(result["result"])
    summary = {
        "schema": "eden.supervised-demo/v1",
        "fixture": FIXTURE,
        "mission": mission_id,
        "isolated_database": str(destination / ".local/orchestration.sqlite3"),
        "promotion_credit": False,
        "user_database_modified": False,
        "stages": results,
    }
    private_write(destination / "summary.json", encoded(summary))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", required=True)
    parser.parse_args()
    parent = _private_directory(PACKAGE_ROOT / ".local/supervised-demo")
    result = demo(parent / uuid4().hex)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
