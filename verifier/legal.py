"""Private legal evidence consistency and rendered notice checks.

Inputs are collected by the trusted verifier at a protected revision. Worker supplied
records cannot establish source authority, operator facts or legal applicability.
No content, operator details, URLs or evidence references appear in public_status.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

CHECKER_PATH = Path(__file__).with_name("records.py")
CHECKER_SHA256 = "40540c7d450fec849e09b03b75828dc1bd71ab0ef2ad362807d225b8adfe3331"
CONSENT_STATES = ("initial", "refused", "partial", "accepted", "withdrawn", "revisit")
SIX_CHECKS = ("age", "fonts", "replay", "marketing", "subscriptions", "uploads")
OPAQUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\Z")


def _fresh(expires: str, today: str) -> bool:
    try:
        return dt.date.fromisoformat(expires) > dt.date.fromisoformat(today)
    except (ValueError, TypeError):
        return False


def _checker():
    if hashlib.sha256(CHECKER_PATH.read_bytes()).hexdigest() != CHECKER_SHA256:
        raise ValueError("offline checker revision mismatch")
    from verifier import records

    return records


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.language, self.heading = "", ""
        self.text, self.links = [], []
        self.in_heading, self.hidden = False, 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "html":
            self.language = attrs.get("lang", "")
        if tag == "h1":
            self.in_heading = True
        if tag in ("script", "style"):
            self.hidden += 1
        if tag == "a":
            self.links.append(attrs.get("href", ""))

    def handle_endtag(self, tag):
        if tag == "h1":
            self.in_heading = False
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)
            if self.in_heading:
                self.heading += data


def check_public_notices(observations: list[dict], policy: dict) -> dict:
    """Check collector observations, including failed HTTP responses and 200 placeholders.

    The protected policy lists each exact path, heading, locale and stable surface ID.
    Caller performs requests only in the independently approved environment. This
    function never follows URLs or causes infrastructure actions.
    """
    checker = _checker()
    errors = []
    expected = {(row["id"], row["locale"]): row for row in policy["surfaces"]}
    seen = set()
    if not expected or len(expected) != len(policy["surfaces"]):
        errors.append("protected-surface-inventory-empty-or-duplicate")
    for index, row in enumerate(observations):
        key = (row.get("id"), row.get("locale"))
        prefix = f"observation-{index}"
        if key in seen or key not in expected:
            errors.append(prefix + ".duplicate-or-unexpected")
            continue
        seen.add(key)
        wanted = expected[key]
        if row.get("status") != 200:
            errors.append(prefix + ".http-status")
        if row.get("path") != wanted["path"]:
            errors.append(prefix + ".route")
        page = _Page()
        html = row.get("html", "")
        if not isinstance(html, str) or len(html) > 2 * 1024 * 1024:
            errors.append(prefix + ".body")
            continue
        page.feed(html)
        if page.language != wanted["locale"] or row.get("content_language") != wanted["locale"]:
            errors.append(prefix + ".locale")
        if checker.normalized(page.heading.replace("\u00ad", "")) != wanted["heading"]:
            errors.append(prefix + ".heading")
        content = checker.normalized(" ".join(page.text))
        if len(content) < wanted.get("minimum_chars", 80) or checker.PLACEHOLDER.search(content):
            errors.append(prefix + ".incomplete-content")
        if not isinstance(row.get("evidence"), str) or not OPAQUE.fullmatch(row["evidence"]):
            errors.append(prefix + ".evidence")
        for link in wanted.get("links", []):
            if link not in page.links:
                errors.append(prefix + ".missing-link")
    if seen != set(expected):
        errors.append("missing-surface-or-locale")
    return {"decision": "reject" if errors else "accept", "failures": errors}


def check_consent_transitions(trace: list[dict], policy: dict) -> list[str]:
    """Require category state observations from browser AND server collectors.

    Counts refer to actual categories, never full URLs, cookies, or payloads. An
    application with no optional providers still records zero counts in all states.
    """
    errors = []
    if [row.get("state") for row in trace] != list(CONSENT_STATES):
        return ["consent.states-missing-or-reordered"]
    allowed = set(policy.get("optional_categories", []))
    partial = set(policy.get("partial_categories", []))
    for index, row in enumerate(trace):
        prefix = f"consent-{index}"
        permitted = (
            allowed if row["state"] == "accepted" else partial if row["state"] == "partial" else set()
        )
        for collector in ("browser", "server"):
            counts = row.get(collector)
            if not isinstance(counts, dict) or set(counts) != allowed:
                errors.append(prefix + ".missing-collector")
                continue
            for category, count in counts.items():
                if type(count) is not int or count < 0 or (category not in permitted and count):
                    errors.append(prefix + ".unexpected-optional-activity")
        storage = row.get("optional_storage")
        if not isinstance(storage, list) or not set(storage).issubset(permitted):
            errors.append(prefix + ".optional-storage")
        if row.get("keyboard_passed") is not True or row.get("touch_passed") is not True:
            errors.append(prefix + ".interaction-unverified")
        if not OPAQUE.fullmatch(str(row.get("evidence", ""))):
            errors.append(prefix + ".evidence")
    return errors


def _evaluate_legal_record(
    record: dict,
    *,
    project: str,
    revision: str,
    policy: dict,
    today: str | None = None,
    trusted_evidence: Mapping[str, dict] | None = None,
) -> dict:
    """Evaluate private consistency and exact-revision proof, never certify law.

    trusted_evidence is built outside candidate control by the independent collector.
    Each referenced proof must have project, revision, passed=True, available=True,
    expires and role (browser, server, operator or legal-review). Empty evidence
    fails closed. The integration must not deserialize this map from worker output.
    """
    today = today or dt.date.today().isoformat()
    failures = []
    if not isinstance(record, dict) or not isinstance(policy, dict):
        return {
            "decision": "incomplete",
            "failures": ["record-or-policy-invalid"],
            "public_status": {"schema": "eden.legal-status/v1", "status": "incomplete"},
        }
    if project != policy.get("project") or record.get("project") != project:
        failures.append("project-mismatch")
    if not re.fullmatch(r"[0-9a-f]{40,64}", revision) or record.get("revision") != revision:
        failures.append("revision-mismatch")
    if record.get("locales") != policy.get("locales"):
        failures.append("locale-inventory-mismatch")
    try:
        # Checker diagnostics contain only structural field paths, never field values.
        failures.extend("offline." + str(error) for error in _checker().evaluate(record, revision, today))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        failures.append("offline-checker-unavailable-or-invalid-record")
    approved = policy.get("official_source_hosts")
    hostname = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    valid_hosts = (
        isinstance(approved, list)
        and bool(approved)
        and all(
            isinstance(host, str) and len(host) <= 253 and re.fullmatch(hostname, host) for host in approved
        )
    )
    if not valid_hosts or len(set(approved)) != len(approved):
        failures.append("official-source-host-policy-invalid")
        official_hosts = set()
    else:
        official_hosts = set(approved)
    for source in record.get("sources", []):
        if urlsplit(source.get("url", "")).hostname not in official_hosts:
            failures.append("primary-source-host-unapproved")
    required_surfaces = {(r["id"], r["locale"], r["path"]) for r in policy.get("surfaces", [])}
    actual = {
        (s.get("id"), c.get("locale"), c.get("expected_path"))
        for s in record.get("surfaces", [])
        if isinstance(s, dict) and s.get("kind") == "web"
        for c in s.get("checks", [])
        if isinstance(c, dict)
    }
    if not required_surfaces.issubset(actual):
        failures.append("required-rendered-surfaces-missing")
    # The original six-area review remains visible even when a decision is N/A.
    decisions = record.get("decisions", {})
    for key in SIX_CHECKS:
        if key not in decisions or decisions[key].get("status") not in ("applies", "na"):
            failures.append("six-area-review-incomplete")
            break
    refs = set()
    for section in ("sources", "flows"):
        for row in record.get(section, []):
            if isinstance(row, dict) and isinstance(row.get("evidence"), str):
                refs.add(row["evidence"])
    for decision in decisions.values():
        if isinstance(decision, dict) and isinstance(decision.get("evidence"), str):
            refs.add(decision["evidence"])
    for surface in record.get("surfaces", []):
        for check in surface.get("checks", []) if isinstance(surface, dict) else []:
            if isinstance(check, dict) and isinstance(check.get("evidence"), str):
                refs.add(check["evidence"])
    refs.update(v for v in record.get("review", {}).values() if isinstance(v, str))
    trusted_evidence = trusted_evidence or {}
    if not refs:
        failures.append("collected-evidence-missing")
    roles = set()
    for ref in sorted(refs):
        proof = trusted_evidence.get(ref, {})
        if (
            not OPAQUE.fullmatch(ref)
            or proof.get("project") != project
            or proof.get("revision") != revision
            or proof.get("passed") is not True
            or proof.get("available") is not True
            or not isinstance(proof.get("expires"), str)
            or not _fresh(proof["expires"], today)
        ):
            failures.append("collected-evidence-invalid")
        roles.add(proof.get("role"))
    if not {"browser", "server", "operator", "legal-review"}.issubset(roles):
        failures.append("independent-review-or-runtime-evidence-missing")
    if policy.get("require_consent_trace", True):
        failures.extend(check_consent_transitions(record.get("consent_trace", []), policy))
        for row in record.get("consent_trace", []):
            for role in ("browser", "server"):
                proof = trusted_evidence.get(row.get(role + "_evidence"), {})
                if (
                    proof.get("role") != role
                    or proof.get("project") != project
                    or proof.get("revision") != revision
                    or proof.get("passed") is not True
                    or proof.get("available") is not True
                    or not _fresh(proof.get("expires", ""), today)
                ):
                    failures.append("consent-collector-evidence-invalid")
            proof = trusted_evidence.get(row.get("evidence"), {})
            if (
                proof.get("project") != project
                or proof.get("revision") != revision
                or proof.get("passed") is not True
                or proof.get("available") is not True
                or not _fresh(proof.get("expires", ""), today)
            ):
                failures.append("consent-evidence-invalid")
    failures = sorted(set(failures))
    decision = "incomplete" if failures else "accept"
    return {
        "decision": decision,
        "failures": failures,
        "public_status": {
            "schema": "eden.legal-status/v1",
            "status": decision,
            "human_publication_review": "required",
        },
    }


def evaluate_legal_record(
    record: dict,
    *,
    project: str,
    revision: str,
    policy: dict,
    today: str | None = None,
    trusted_evidence: Mapping[str, dict] | None = None,
) -> dict:
    try:
        return _evaluate_legal_record(
            record,
            project=project,
            revision=revision,
            policy=policy,
            today=today,
            trusted_evidence=trusted_evidence,
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        return {
            "decision": "incomplete",
            "failures": ["malformed-private-record"],
            "public_status": {
                "schema": "eden.legal-status/v1",
                "status": "incomplete",
                "human_publication_review": "required",
            },
        }


def legal_evidence_packet(
    binding: dict,
    record: dict,
    observations: list[dict],
    *,
    legal_policy: dict,
    trusted_evidence: Mapping[str, dict],
    clearance: dict,
    key: bytes,
    collected: int,
) -> dict:
    """Trusted collector only. Keep this key outside candidate and coordinator code.

    This API records an independently authenticated human legal clearance. The
    signer must authenticate that actor before calling it. It is not approval UI.
    """
    from verifier.evidence import authenticate, digest

    body = {
        "schema": "eden.legal-evidence/v1",
        "binding": dict(binding),
        "legal_policy_digest": digest(legal_policy),
        "record_digest": digest(record),
        "observations_digest": digest(observations),
        "trusted_evidence": dict(trusted_evidence),
        "clearance": dict(clearance),
        "collected": collected,
    }
    return {**body, "mac": authenticate(body, key)}


def observe_legal(
    bundle,
    record: dict,
    observations: list[dict],
    *,
    project_policy: dict,
    legal_policy: dict,
    evidence_packet: dict | None,
    evidence_key: bytes,
    runner: str = "legal-observer",
    at: int | None = None,
) -> dict:
    """Derive Bundle.observe('legal') assertions from authenticated exact-head proof.

    Policy and collector inputs belong to the protected observer. The coordinator's
    receipt key must be separate from evidence_key. Neither key enters a worker.
    Public and raw candidate output cannot call this trusted integration.
    """
    import hmac
    import time
    from verifier.evidence import authenticate, digest, encoded

    now = int(time.time()) if at is None else at
    expected_checks = {"offline-review", "rendered-routes", "release-cleared"}
    if (
        digest(project_policy) != bundle.binding.get("policy_digest")
        or bundle.binding.get("project") != project_policy.get("repository")
        or bundle.binding.get("policy") != project_policy.get("version")
        or bundle.binding.get("stage") != "pr-head"
        or set(bundle.checks.get("legal", [])) != expected_checks
        or set(project_policy.get("release_checks", {}).get("legal", [])) != expected_checks
    ):
        raise ValueError("protected legal release policy mismatch")
    assertions = {name: False for name in sorted(expected_checks)}
    authenticated = False
    legal_result = {"decision": "incomplete"}
    rendered = {"decision": "incomplete"}
    try:
        body = {
            key: evidence_packet[key]
            for key in (
                "schema",
                "binding",
                "legal_policy_digest",
                "record_digest",
                "observations_digest",
                "trusted_evidence",
                "clearance",
                "collected",
            )
        }
        if set(evidence_packet) != set(body) | {"mac"}:
            raise ValueError("unknown legal evidence field")
        if not hmac.compare_digest(authenticate(body, evidence_key), evidence_packet["mac"]):
            raise ValueError("unauthenticated legal collector")
        if (
            body["schema"] != "eden.legal-evidence/v1"
            or body["binding"] != bundle.binding
            or body["legal_policy_digest"] != digest(legal_policy)
            or body["record_digest"] != digest(record)
            or body["observations_digest"] != digest(observations)
            or type(body["collected"]) is not int
            or type(now) is not int
            or not bundle.binding["started"] <= body["collected"] <= now
            or now - body["collected"] > 300
        ):
            raise ValueError("stale or foreign legal collector proof")
        authenticated = True
        today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date().isoformat()
        legal_result = evaluate_legal_record(
            record,
            project=bundle.binding["project"],
            revision=bundle.binding["candidate"],
            policy=legal_policy,
            today=today,
            trusted_evidence=body["trusted_evidence"],
        )
        assertions["offline-review"] = legal_result["decision"] == "accept"
        rendered = check_public_notices(observations, legal_policy)
        assertions["rendered-routes"] = rendered["decision"] == "accept"
        reviewed_pages = {
            (surface.get("id"), check.get("locale")): check
            for surface in record.get("surfaces", [])
            if surface.get("kind") == "web"
            for check in surface.get("checks", [])
        }
        for observation in observations:
            reviewed = reviewed_pages.get((observation.get("id"), observation.get("locale")), {})
            if (
                reviewed.get("evidence") != observation.get("evidence")
                or reviewed.get("path") != observation.get("path")
                or reviewed.get("status") != observation.get("status")
            ):
                assertions["rendered-routes"] = False
        # Bind every rendered observation to a retrievable independent browser proof.
        for observation in observations:
            proof = body["trusted_evidence"].get(observation.get("evidence"), {})
            if (
                proof.get("role") != "browser"
                or proof.get("project") != bundle.binding["project"]
                or proof.get("revision") != bundle.binding["candidate"]
                or proof.get("passed") is not True
                or proof.get("available") is not True
                or not _fresh(proof.get("expires", ""), today)
            ):
                assertions["rendered-routes"] = False
        clearance = body["clearance"]
        actors = project_policy.get("legal_reviewers", project_policy.get("reviewers", []))
        assertions["release-cleared"] = (
            isinstance(actors, list)
            and bool(actors)
            and clearance.get("actor") in actors
            and clearance.get("action") == "legal-release"
            and clearance.get("decision") == "approve"
            and clearance.get("project") == bundle.binding["project"]
            and clearance.get("revision") == bundle.binding["candidate"]
            and clearance.get("scope") == bundle.binding["scope"]
            and clearance.get("policy_digest") == bundle.binding["policy_digest"]
            and clearance.get("legal_policy_digest") == body["legal_policy_digest"]
            and clearance.get("record_digest") == body["record_digest"]
            and type(clearance.get("at")) is int
            and bundle.binding["started"] <= clearance["at"] <= body["collected"]
            and clearance.get("revoked") is False
            and assertions["offline-review"]
            and assertions["rendered-routes"]
        )
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        # Recording a failed trusted observation preserves the deliberate refusal.
        assertions = {name: False for name in sorted(expected_checks)}
    summary = {
        "schema": "eden.legal-status/v1",
        "authenticated_collector": authenticated,
        "offline_review": assertions["offline-review"],
        "rendered_routes": assertions["rendered-routes"],
        "release_cleared": assertions["release-cleared"],
        "human_merge_review": "required",
    }
    bundle.observe(
        "legal",
        runner=runner,
        exit_code=0 if all(assertions.values()) else 1,
        assertions=assertions,
        log=encoded(summary),
        at=now,
    )
    return summary
