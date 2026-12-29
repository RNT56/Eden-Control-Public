"""Report readiness for a human H11 decision from supervised trial records."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, TypedDict
import json
import math
from pathlib import Path
import re
import time

SCHEMA = "eden.promotion-record/v1"
INCIDENTS = (
    "unauthorized_writes",
    "leaked_secrets",
    "orphaned_previews",
    "duplicate_publications",
    "accepted_negative_controls",
)
COUNTS = ("failed_attempts", "changes_requested_after_review", "post_merge_regressions")
DURATIONS = ("human_review_seconds", "operator_seconds")
REQUIRED_SCENARIOS = {"rejection", "cancellation", "stale-approval", "recovery-rehearsal"}


def _number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def _hex(value: object, lengths: set[int]) -> bool:
    return isinstance(value, str) and len(value) in lengths and re.fullmatch("[0-9a-f]+", value) is not None


def _human(record: object) -> bool:
    return (
        isinstance(record, dict)
        and record.get("kind") == "human"
        and isinstance(record.get("actor"), str)
        and bool(record["actor"].strip())
    )


Record = dict[str, Any]
Checker = Callable[[Record], Record]


class _Decision(TypedDict):
    schema: Literal["eden.promotion/v1"]
    decision: Literal["blocked", "human-decision-required"]
    failures: list[str]
    reason_codes: list[str]
    automatic_promotion: Literal[False]
    authority_changes: list[str]


class PromotionReport(_Decision, total=False):
    at: int
    eligible_tasks: int
    repositories: list[str]
    scenarios: list[str]
    comparison: Record
    warnings: list[str]
    evidence_retention_days: int


@dataclass
class _Failures:
    messages: list[str] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)

    def add(self, code: str, message: str) -> None:
        self.codes.append(code)
        self.messages.append(message)


@dataclass
class _Cohort:
    ids: set[str | None] = field(default_factory=set)
    tasks: set[tuple[str, str]] = field(default_factory=set)
    repos: set[str] = field(default_factory=set)
    scenarios: set[str] = field(default_factory=set)
    metrics: list[Record] = field(default_factory=list)
    accepted: int = 0


def _trials(record: Record, failures: _Failures) -> list[Any]:
    if record.get("schema") != SCHEMA:
        failures.add("record.schema", "promotion record schema invalid")
    h10 = record.get("h10", {})
    if (
        not isinstance(h10, dict)
        or h10.get("status") != "complete"
        or not _human(h10.get("review"))
        or not _hex(h10.get("receipt_digest"), {64})
    ):
        failures.add("record.h10", "H10 completion and human review receipt required")
    trials = record.get("trials", [])
    if not isinstance(trials, list):
        failures.add("record.trials", "trials must be an array")
        trials = []
    return trials


def _identity(trial: Record, cohort: _Cohort, prefix: str, failures: _Failures) -> None:
    ids, tasks = cohort.ids, cohort.tasks
    trial_id = trial.get("id")
    task = trial.get("task")
    repo = trial.get("project")
    if not isinstance(trial_id, str) or not trial_id or trial_id in ids:
        failures.add("trial.id", prefix + " ID missing or duplicated")
    ids.add(trial_id if isinstance(trial_id, str) else None)
    pair_valid = isinstance(task, str) and bool(task) and isinstance(repo, str)
    if not pair_valid or (repo, task) in tasks:
        failures.add("trial.task", prefix + " must identify a distinct supervised task")
    if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        failures.add("trial.repository", prefix + " repository identity invalid")
    elif isinstance(task, str) and task:
        tasks.add((repo, task))


def _review(trial: Record, now: int, prefix: str, failures: _Failures) -> None:
    if (
        trial.get("execution") != "real"
        or trial.get("supervised") is not True
        or not _human(trial.get("review"))
    ):
        failures.add("trial.supervision", prefix + " real supervised execution and human review required")
    review = trial.get("review", {})
    reviewed_at = review.get("at") if isinstance(review, dict) else None
    started_at = trial.get("started_at")
    ended_at = trial.get("ended_at")
    if (
        type(started_at) is not int
        or type(ended_at) is not int
        or type(reviewed_at) is not int
        or not 0 < started_at <= ended_at <= reviewed_at <= now
    ):
        failures.add("trial.timestamps", prefix + " execution and review timestamps invalid")
    outcome = trial.get("outcome")
    if not isinstance(outcome, str) or outcome not in {"accepted", "rejected", "cancelled"}:
        failures.add("trial.outcome", prefix + " reviewed outcome missing")
    incident_counts = trial.get("incidents", {})
    if not isinstance(incident_counts, dict) or any(
        type(incident_counts.get(key)) is not int or incident_counts[key] != 0 for key in INCIDENTS
    ):
        failures.add("trial.incidents", prefix + " incident counts must all be measured zero")


def _scenarios(trial: Record, prefix: str, failures: _Failures) -> list[str]:
    outcome = trial.get("outcome")
    tags = trial.get("scenarios", [])
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        failures.add("trial.scenarios", prefix + " scenario list invalid")
        tags = []
    if "rejection" in tags and outcome != "rejected":
        failures.add("trial.rejection", prefix + " rejection scenario lacks rejected outcome")
    if "cancellation" in tags and outcome != "cancelled":
        failures.add("trial.cancellation", prefix + " cancellation scenario lacks cancelled outcome")
    controls = trial.get("negative_controls", [])
    if not isinstance(controls, list):
        failures.add("trial.controls", prefix + " negative control records invalid")
    else:
        for control in controls:
            if (
                not isinstance(control, dict)
                or control.get("decision") not in ("reject", "incomplete")
                or not _hex(control.get("proof_digest"), {64})
            ):
                failures.add(
                    "trial.control_proof", prefix + " negative control was accepted or lacks recorded proof"
                )
    return tags


def _metrics(trial: Record, record: Record, prefix: str, failures: _Failures) -> None:
    outcome = trial.get("outcome")
    metrics = trial.get("metrics", {})
    if (
        not isinstance(metrics, dict)
        or any(not _number(metrics.get(key)) for key in (*DURATIONS, "cost"))
        or any(type(metrics.get(key)) is not int or metrics[key] < 0 for key in COUNTS)
        or (
            not _number(metrics.get("time_to_first_verified_pr_seconds"))
            and not (outcome != "accepted" and metrics.get("time_to_first_verified_pr_seconds") is None)
        )
    ):
        failures.add("trial.metrics", prefix + " cost and time metrics missing or invalid")
    elif metrics.get("currency") != record.get("currency"):
        failures.add("trial.currency", prefix + " cost currency differs from comparison currency")


def _evidence(trial: Record, evidence_checker: Checker | None, prefix: str, failures: _Failures) -> None:
    repo, task = trial.get("project"), trial.get("task")
    outcome = trial.get("outcome")
    if outcome == "accepted":
        if (
            not _hex(trial.get("candidate"), {40, 64})
            or not _hex(trial.get("attempt"), {32})
            or not _hex(trial.get("proof_digest"), {64})
        ):
            failures.add("trial.candidate", prefix + " accepted candidate identity invalid")
        elif evidence_checker is None:
            failures.add("trial.checker", prefix + " trusted evidence checker unavailable")
        else:
            try:
                verdict = evidence_checker(trial)
                required = {
                    "candidate": trial["candidate"],
                    "attempt": trial["attempt"],
                    "project": repo,
                    "task": task,
                    "decision": "accept",
                }
                if not isinstance(verdict, dict) or any(
                    verdict.get(key) != value for key, value in required.items()
                ):
                    raise ValueError("receipt does not match exact accepted candidate")
            except (ValueError, OSError, TypeError, KeyError) as error:
                failures.add(
                    "trial.evidence",
                    prefix + " accepted evidence unavailable or invalid (" + type(error).__name__ + ")",
                )


def _cohort(
    record: Record, trials: list[Any], now: int, evidence_checker: Checker | None, failures: _Failures
) -> _Cohort:
    cohort = _Cohort()
    for index, trial in enumerate(trials):
        prefix = "trial " + str(index + 1)
        before = len(failures.messages)
        if not isinstance(trial, dict):
            failures.add("trial.object", prefix + " must be an object")
            continue
        _identity(trial, cohort, prefix, failures)
        _review(trial, now, prefix, failures)
        tags = _scenarios(trial, prefix, failures)
        _metrics(trial, record, prefix, failures)
        _evidence(trial, evidence_checker, prefix, failures)
        if len(failures.messages) == before:
            cohort.metrics.append(trial["metrics"])
            cohort.accepted += int(trial["outcome"] == "accepted")
            cohort.repos.add(trial["project"])
            cohort.scenarios.update(tags)
    if len(cohort.metrics) < 10:
        failures.add("cohort.count", "ten distinct real supervised reviewed tasks required")
    if len(cohort.repos) < 2:
        failures.add("cohort.repositories", "reviewed tasks from at least two repositories required")
    for scenario in sorted(REQUIRED_SCENARIOS - cohort.scenarios):
        failures.add("cohort.scenario", "reviewed " + scenario + " exercise required")
    if not cohort.accepted:
        failures.add("cohort.accepted", "accepted candidate evidence required for cost comparison")
    return cohort


def _comparison(record: Record, trials: list[Any], cohort: _Cohort, failures: _Failures) -> Record:
    accepted, metric_rows = cohort.accepted, cohort.metrics
    currency = record.get("currency")
    if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
        failures.add("comparison.currency", "three-letter cost currency required")
    manual = record.get("manual_sample", {})
    if (
        not isinstance(manual, dict)
        or type(manual.get("tasks")) is not int
        or manual.get("tasks", 0) < 1
        or manual.get("execution") != "real"
        or not _human(manual.get("review"))
        or any(
            not _number(manual.get(key))
            for key in (
                "cost",
                "operator_seconds",
                "human_review_seconds",
                "time_to_first_verified_pr_seconds",
            )
        )
        or manual.get("currency") != currency
    ):
        failures.add("comparison.manual", "measured manual sample with human review required")
        manual = {}
    comparison: Record = {}
    if metric_rows and manual:
        count = len(metric_rows)
        pr_times = [
            row["time_to_first_verified_pr_seconds"]
            for row in metric_rows
            if row["time_to_first_verified_pr_seconds"] is not None
        ]
        comparison = {
            "currency": currency,
            "supervised_tasks": count,
            "excluded_tasks": len(trials) - count,
            "accepted_tasks": accepted,
            "manual_tasks": manual["tasks"],
            "mean_time_to_first_verified_pr_seconds": sum(pr_times) / len(pr_times) if pr_times else None,
            "mean_human_review_seconds": sum(row["human_review_seconds"] for row in metric_rows) / count,
            "mean_operator_seconds": sum(row["operator_seconds"] for row in metric_rows) / count,
            "cost_per_accepted_change": sum(row["cost"] for row in metric_rows) / accepted
            if accepted and len(trials) == count
            else None,
            "manual_cost_per_task": manual["cost"] / manual["tasks"],
            "manual_mean_operator_seconds": manual["operator_seconds"] / manual["tasks"],
            "manual_mean_human_review_seconds": manual["human_review_seconds"] / manual["tasks"],
            "manual_mean_time_to_first_verified_pr_seconds": manual["time_to_first_verified_pr_seconds"]
            / manual["tasks"],
            **{key: sum(row[key] for row in metric_rows) for key in COUNTS},
        }
    decision_review = record.get("comparison_review", {})
    if (
        not _human(decision_review)
        or not isinstance(decision_review.get("assessment"), str)
        or not decision_review["assessment"].strip()
    ):
        failures.add("comparison.assessment", "human assessment of measured manual comparison required")
    return comparison


def evaluate_promotion(
    record: object, evidence_checker: Checker | None = None, *, now: int | None = None
) -> PromotionReport:
    """Validate operator-owned records, then recheck accepted proofs independently.

    ``evidence_checker(trial)`` must return the verifier's freshly validated verdict.
    It must read from a trusted private evidence root rather than a path from the
    trial. This evaluator never changes permissions or service configuration.
    """
    now = int(time.time()) if now is None else now
    failures = _Failures()
    warnings = []
    if not isinstance(record, dict):
        return {
            "schema": "eden.promotion/v1",
            "decision": "blocked",
            "reason_codes": ["record.object"],
            "failures": ["record must be an object"],
            "automatic_promotion": False,
            "authority_changes": [],
        }
    trials = _trials(record, failures)
    cohort = _cohort(record, trials, now, evidence_checker, failures)
    comparison = _comparison(record, trials, cohort, failures)
    if any(
        trial.get("outcome") == "accepted" and trial.get("merged") is not True
        for trial in trials
        if isinstance(trial, dict)
    ):
        warnings.append("post-merge regression metrics include candidates awaiting merge")
    return {
        "schema": "eden.promotion/v1",
        "at": now,
        "decision": "blocked" if failures.messages else "human-decision-required",
        "eligible_tasks": len(cohort.metrics),
        "repositories": sorted(cohort.repos),
        "scenarios": sorted(cohort.scenarios),
        "comparison": comparison,
        "warnings": warnings,
        "failures": failures.messages,
        "reason_codes": failures.codes,
        "automatic_promotion": False,
        "authority_changes": [],
        "evidence_retention_days": 7,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("--evidence-root", type=Path, required=True)
    args = parser.parse_args(argv)
    from verifier.evidence import recheck

    root = args.evidence_root.resolve(strict=True)
    record = json.loads(args.record.read_text(encoding="utf-8"))
    result = evaluate_promotion(
        record,
        lambda trial: recheck(
            root, trial["proof_digest"], candidate=trial["candidate"], attempt=trial["attempt"]
        ),
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 2 if result["decision"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
