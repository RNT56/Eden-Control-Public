"""Read-only private reliability reporting; never grant execution authority."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import time

from coordinator.promotion import REQUIRED_SCENARIOS, evaluate_promotion
from verifier.evidence import HEX, read_file, recheck, require

REGISTER = Path(".local/reliability/promotion.private.json")
EVIDENCE = Path(".local/reliability/evidence")


def _directory(root, relative):
    """Reject symlinks in every component below the operator-selected project."""
    path = root
    for part in relative.parts:
        path = path / part
        if path.is_symlink() or not stat.S_ISDIR(path.stat().st_mode):
            raise ValueError("unsafe private directory")
    return path


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON field")
        value[key] = item
    return value


def _json(root, name):
    def invalid_constant(value):
        raise ValueError("non-finite JSON number")

    return json.loads(
        read_file(root, name, 1024 * 1024),
        object_pairs_hook=_object,
        parse_constant=invalid_constant,
    )


def _pilot(root, now):
    result = dict(recorded_trials=0, valid_proof_trials=0, invalid_trials=0, qualification_credit=0)
    try:
        trials = _directory(root, Path(".local/trials"))
    except (OSError, ValueError):
        return result
    seen = set()
    for entry in sorted(trials.iterdir()):
        # A summary is one integrated rehearsal, not its individual browser attempts.
        if not (entry / "summary.json").exists():
            continue
        result["recorded_trials"] += 1
        try:
            directory = _directory(trials, Path(entry.name))
            data = _json(directory, "summary.json")
            if (
                not isinstance(data, dict)
                or data.get("schema") != "eden.pilot-summary/v1"
                or data.get("mode") != "fixture-only"
                or data.get("supervised_promotion_credit") is not False
            ):
                raise ValueError("not an integrated fixture rehearsal")
            candidate = require(data["candidate"], HEX + "{40}")
            pair = tuple(
                require(data[label]["attempt"], HEX + "{32}") for label in ("positive", "negative")
            )
            if pair[0] == pair[1] or any(attempt in seen for attempt in pair):
                raise ValueError("duplicate rehearsal attempts")
            seen.update(pair)
            for label, decision in (("positive", "accept"), ("negative", "reject")):
                item = data[label]
                require(item["proof"], HEX + "{64}")
                _directory(directory, Path(item["attempt"]))
                verdict = recheck(
                    directory,
                    item["proof"],
                    candidate=candidate,
                    attempt=item["attempt"],
                    now=now,
                )
                if (
                    verdict["task"] != item["task"]
                    or verdict["decision"] != item["decision"]
                    or verdict["decision"] != decision
                    or verdict["cleanup"] != item["cleanup"]
                    or verdict["cleanup"] != "confirmed"
                ):
                    raise ValueError("rehearsal proof mismatch")
            result["valid_proof_trials"] += 1
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            result["invalid_trials"] += 1
    return result


def summary(project_root, *, now=None):
    """Reopen the private register and current proofs for a redacted UI report.

    Only fixed operator-owned paths below ``project_root`` are consulted. No path
    in the register selects evidence. Missing, unsafe or malformed inputs block
    qualification; fixture pilots always receive zero qualification credit.
    """
    now = int(time.time()) if now is None else now
    root = Path(project_root).resolve(strict=True)
    status = "missing"
    record = {}
    issue = "private operator trial register missing"
    try:
        directory = _directory(root, REGISTER.parent)
        path = directory / REGISTER.name
        metadata = path.lstat()
        if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
            raise ValueError("private register permissions required")
        record = _json(directory, REGISTER.name)
        if not isinstance(record, dict):
            raise ValueError("register must be an object")
        status = "loaded"
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, OverflowError):
        status, issue = "invalid", "private operator trial register invalid or unsafe"
        record = {}

    def checker(trial):
        evidence = _directory(root, EVIDENCE)
        _directory(evidence, Path(require(trial["attempt"], HEX + "{32}")))
        return recheck(
            evidence,
            trial["proof_digest"],
            candidate=trial["candidate"],
            attempt=trial["attempt"],
            now=now,
        )

    try:
        report = evaluate_promotion(record, checker, now=now)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        status, issue = "invalid", "private operator trial register invalid or unsafe"
        record = {}
        report = evaluate_promotion({}, now=now)
    failures = report["failures"]
    if status != "loaded":
        failures = [issue, *failures]
    trials = record.get("trials", [])
    scenarios = report.get("scenarios", [])
    return {
        "schema": "eden.reliability/v1",
        "at": now,
        "register": {"status": status, "path": str(REGISTER)},
        "pilot": _pilot(root, now),
        "qualification": {
            "registered_trials": len(trials) if isinstance(trials, list) else 0,
            "eligible_tasks": report.get("eligible_tasks", 0),
            "required_tasks": 10,
            "repositories": report.get("repositories", []),
            "required_repositories": 2,
            "scenarios": scenarios,
            "missing_scenarios": sorted(REQUIRED_SCENARIOS - set(scenarios)),
            "decision": report["decision"],
            "failures": failures,
            "warnings": report.get("warnings", []),
            "comparison": report.get("comparison", {}),
        },
        "automatic_promotion": False,
        "authority_changes": [],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    result = summary(args.project_root)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 2 if result["qualification"]["decision"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
