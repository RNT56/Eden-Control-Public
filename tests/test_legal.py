"""Synthetic consistency fixtures, never a project review or legal approval."""

import copy
import json
import unittest
from verifier.legal import (
    CONSENT_STATES,
    _checker,
    check_consent_transitions,
    check_public_notices,
    evaluate_legal_record,
)

DAY = "2030-01-28"
REV = "a" * 40


def fixture():
    checker = _checker()
    decisions = {
        key: {
            "status": "na",
            "evidence": "inventory",
            "reason": "Synthetic structural fixture",
            "sources": ["source1"],
        }
        for key in checker.DECISIONS
    }
    decisions["privacy"].update(status="applies", surfaces=["privacy"])
    policy = {
        "project": "fixture",
        "locales": ["qaa", "qab"],
        "official_source_hosts": ["authority.fixture.invalid"],
        "surfaces": [],
        "optional_categories": ["analytics"],
        "partial_categories": [],
        "require_consent_trace": True,
    }
    checks = []
    for language in policy["locales"]:
        path = "/privacy?lang=" + language
        title = "Notice A" if language == "qaa" else "Notice B"
        policy["surfaces"].append({"id": "privacy", "locale": language, "path": path, "heading": title})
        checks.append(
            {
                "locale": language,
                "observed_locale": language,
                "status": 200,
                "expected_path": path,
                "path": path,
                "heading": title,
                "expected_heading": title,
                "content": "Synthetic rendered content for a fixture only. " * 3,
                "passed": True,
                "evidence": "browser",
            }
        )
    trace = [
        {
            "state": state,
            "browser": {"analytics": 1 if state == "accepted" else 0},
            "server": {"analytics": 0},
            "optional_storage": ["analytics"] if state == "accepted" else [],
            "keyboard_passed": True,
            "touch_passed": True,
            "evidence": "browser",
            "browser_evidence": "browser",
            "server_evidence": "server",
        }
        for state in CONSENT_STATES
    ]
    record = {
        "project": "fixture",
        "environment": "fixture",
        "revision": REV,
        "reviewed": DAY,
        "locales": policy["locales"],
        "blockers": [],
        "decisions": decisions,
        "sources": [
            {
                "id": "source1",
                "url": "https://authority.fixture.invalid/rules/sample",
                "checked": DAY,
                "provision": "Synthetic review reference",
                "effective": "Fixture only",
                "evidence": "law",
            }
        ],
        "flows": [
            {
                "id": "delivery",
                "purpose": "fixture",
                "basis": "ledger",
                "access": "ledger",
                "recipients": "ledger",
                "retention": "ledger",
                "transfers": "ledger",
                "evidence": "server",
                "surfaces": ["privacy"],
            }
        ],
        "surfaces": [{"id": "privacy", "kind": "web", "checks": checks}],
        "review": {
            "coverage": "inventory",
            "operator_facts": "operator",
            "law": "law",
            "runtime": "server",
            "copy_parity": "browser",
        },
        "consent_trace": trace,
    }

    def proof(role):
        return {
            "project": "fixture",
            "revision": REV,
            "passed": True,
            "available": True,
            "expires": "2030-01-29",
            "role": role,
        }

    evidence = {
        key: proof(role)
        for key, role in [
            ("inventory", "operator"),
            ("operator", "operator"),
            ("law", "legal-review"),
            ("server", "server"),
            ("browser", "browser"),
        ]
    }
    return record, policy, evidence


class LegalTests(unittest.TestCase):
    def evaluate(self, record, policy, evidence):
        return evaluate_legal_record(
            record, project="fixture", revision=REV, policy=policy, today=DAY, trusted_evidence=evidence
        )

    def test_synthetic_complete_record_is_consistent(self):
        record, policy, evidence = fixture()
        self.assertEqual(self.evaluate(record, policy, evidence)["decision"], "accept")

    def test_fail_closed_missing_stale_fake_or_wrong_revision_evidence(self):
        for change in (
            lambda d, p, e: e.clear(),
            lambda d, p, e: e["browser"].update(revision="b" * 40),
            lambda d, p, e: e["browser"].update(expires=DAY),
            lambda d, p, e: e["browser"].update(expires="zzzz"),
            lambda d, p, e: e["law"].update(role="worker"),
            lambda d, p, e: e["operator"].update(available=False),
            lambda d, p, e: d["sources"][0].update(url="https://unapproved.invalid/law"),
            lambda d, p, e: d["consent_trace"][0].update(server_evidence="browser"),
            lambda d, p, e: d.update(revision="b" * 40),
            lambda d, p, e: d.update(project="other"),
            lambda d, p, e: d["surfaces"][0]["checks"].pop(),
            lambda d, p, e: d["surfaces"][0]["checks"][0].update(content="Publisher [Name]"),
            lambda d, p, e: d.update(decisions=[]),
            lambda d, p, e: d.update(surfaces=None),
        ):
            record, policy, evidence = fixture()
            change(record, policy, evidence)
            self.assertEqual(self.evaluate(record, policy, evidence)["decision"], "incomplete")

    def test_source_authorities_require_an_explicit_valid_policy(self):
        cases = (
            None,
            [],
            "authority.fixture.invalid",
            {"authority.fixture.invalid": True},
            [""],
            [None],
            [["authority.fixture.invalid"]],
            ["authority.fixture.invalid", "authority.fixture.invalid"],
            ["https://authority.fixture.invalid"],
            ["authority.fixture.invalid:443"],
            ["*.fixture.invalid"],
            ["user@authority.fixture.invalid"],
            ["authority.fixture.invalid/path"],
            [" authority.fixture.invalid"],
            ["authority.fixture.invalid."],
            ["Authority.fixture.invalid"],
            ["localhost"],
        )
        for value in cases:
            record, policy, evidence = fixture()
            policy["official_source_hosts"] = value
            with self.subTest(value=value):
                verdict = self.evaluate(record, policy, evidence)
                self.assertEqual(verdict["decision"], "incomplete")
                self.assertIn("official-source-host-policy-invalid", verdict["failures"])
        record, policy, evidence = fixture()
        del policy["official_source_hosts"]
        verdict = self.evaluate(record, policy, evidence)
        self.assertEqual(verdict["decision"], "incomplete")
        self.assertIn("official-source-host-policy-invalid", verdict["failures"])

    def test_source_authority_match_is_exact_and_keeps_other_checks(self):
        for source in (
            "https://sub.authority.fixture.invalid/rules/sample",
            "https://authority.fixture.invalid.unapproved.invalid/rules/sample",
            "https://unapproved.invalid/rules/sample",
        ):
            record, policy, evidence = fixture()
            record["sources"][0]["url"] = source
            with self.subTest(source=source):
                verdict = self.evaluate(record, policy, evidence)
                self.assertEqual(verdict["decision"], "incomplete")
                self.assertIn("primary-source-host-unapproved", verdict["failures"])
        record, policy, evidence = fixture()
        policy["official_source_hosts"].append("additional.fixture.invalid")
        self.assertEqual(self.evaluate(record, policy, evidence)["decision"], "accept")
        record["sources"][0]["url"] = "https://additional.fixture.invalid/rules/sample"
        self.assertEqual(self.evaluate(record, policy, evidence)["decision"], "accept")
        evidence["law"]["available"] = False
        self.assertEqual(self.evaluate(record, policy, evidence)["decision"], "incomplete")

    def test_public_status_never_contains_private_information(self):
        record, policy, evidence = fixture()
        record["blockers"].append("PRIVATE ADDRESS AND EMAIL")
        record["surfaces"][0]["checks"][0]["content"] = "PRIVATE ADDRESS AND EMAIL [name missing]"
        record["decisions"]["PRIVATE ADDRESS AND EMAIL"] = {"status": "unknown"}
        verdict = self.evaluate(record, policy, evidence)
        self.assertNotIn("PRIVATE", json.dumps(verdict))
        self.assertNotIn("evidence", json.dumps(verdict["public_status"]))

    def test_notice_503_placeholder_200_wrong_locale_home_and_missing(self):
        _, policy, _ = fixture()
        rows = [
            {
                "id": item["id"],
                "locale": item["locale"],
                "path": item["path"],
                "status": 200,
                "content_language": item["locale"],
                "evidence": "notice-" + item["locale"],
                "html": '<html lang="'
                + item["locale"]
                + '"><h1>'
                + item["heading"]
                + "</h1><p>"
                + ("Complete fictional content. " * 8)
                + "</p></html>",
            }
            for item in policy["surfaces"]
        ]
        self.assertEqual(check_public_notices(rows, policy)["decision"], "accept")
        for delta in (
            {"status": 503},
            {"html": '<html lang="qaa"><h1>Notice A</h1><p>Publisher [Name]</p></html>'},
            {"path": "/"},
            {"content_language": "qab"},
            {"html": '<html lang="qaa"><h1>Home</h1></html>'},
        ):
            changed = copy.deepcopy(rows)
            changed[0].update(delta)
            self.assertEqual(check_public_notices(changed, policy)["decision"], "reject")
        self.assertEqual(check_public_notices(rows[:1], policy)["decision"], "reject")
        self.assertEqual(check_public_notices(rows + rows[:1], policy)["decision"], "reject")

    def test_optional_activity_requires_valid_choice_and_withdrawal(self):
        record, policy, _ = fixture()
        self.assertEqual(check_consent_transitions(record["consent_trace"], policy), [])
        for state in ("initial", "refused", "withdrawn", "revisit"):
            trace = copy.deepcopy(record["consent_trace"])
            next(r for r in trace if r["state"] == state)["server"]["analytics"] = 1
            self.assertTrue(check_consent_transitions(trace, policy))
        trace = copy.deepcopy(record["consent_trace"])
        trace[0]["keyboard_passed"] = False
        self.assertTrue(check_consent_transitions(trace, policy))
        self.assertTrue(check_consent_transitions(trace[:-1], policy))


class LegalObserverTests(unittest.TestCase):
    def setup_bundle(self):
        import datetime as dt
        import tempfile
        from verifier.evidence import Bundle, context

        record, policy, evidence = fixture()
        protected = {
            "repository": "fixture",
            "version": "fixture-policy-v1",
            "base_sha": "b" * 40,
            "reviewers": ["human-legal"],
            "required_checks": {"browser": ["pass"]},
            "release_checks": {
                "pr-head": ["head-matched"],
                "legal": ["offline-review", "rendered-routes", "release-cleared"],
            },
        }
        timestamp = int(dt.datetime.fromisoformat(DAY).replace(tzinfo=dt.timezone.utc).timestamp())
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        binding = context(protected, "legal-test", REV, "d" * 64, stage="pr-head", started=timestamp)
        bundle = Bundle(folder.name, binding, protected)
        for check in ("browser", "pr-head"):
            bundle.observe(
                check,
                runner="trusted",
                exit_code=0,
                assertions={name: True for name in bundle.checks[check]},
                log=b"Synthetic protected observation",
                at=timestamp + 1,
            )
        observations = []
        for surface in record["surfaces"]:
            for check in surface["checks"]:
                observations.append(
                    {
                        "id": surface["id"],
                        "locale": check["locale"],
                        "path": check["path"],
                        "status": check["status"],
                        "content_language": check["locale"],
                        "html": '<html lang="'
                        + check["locale"]
                        + '"><h1>'
                        + check["heading"]
                        + "</h1><p>"
                        + check["content"]
                        + "</p></html>",
                        "evidence": check["evidence"],
                    }
                )
        from verifier.evidence import digest

        clearance = {
            "actor": "human-legal",
            "action": "legal-release",
            "decision": "approve",
            "project": "fixture",
            "revision": REV,
            "scope": binding["scope"],
            "policy_digest": binding["policy_digest"],
            "legal_policy_digest": digest(policy),
            "record_digest": digest(record),
            "at": timestamp + 1,
            "revoked": False,
        }
        return bundle, record, observations, protected, policy, evidence, clearance, timestamp

    def packet(self, data, **changes):
        from verifier.legal import legal_evidence_packet

        bundle, record, observations, protected, policy, evidence, clearance, timestamp = data
        return legal_evidence_packet(
            bundle.binding,
            record,
            observations,
            legal_policy=policy,
            trusted_evidence=evidence,
            clearance=clearance,
            key=b"l" * 32,
            collected=timestamp + 2,
            **changes,
        )

    def observe(self, data, packet, **changes):
        from verifier.legal import observe_legal

        bundle, record, observations, protected, policy, evidence, clearance, timestamp = data
        return observe_legal(
            bundle,
            record,
            observations,
            project_policy=protected,
            legal_policy=policy,
            evidence_packet=packet,
            evidence_key=b"l" * 32,
            at=timestamp + 3,
            **changes,
        )

    def test_authenticated_exact_revision_legal_observer_seals_accepted_bundle(self):
        data = self.setup_bundle()
        summary = self.observe(data, self.packet(data))
        self.assertTrue(summary["release_cleared"])
        self.assertEqual(
            set(data[0].records[-1]["assertions"]), {"offline-review", "rendered-routes", "release-cleared"}
        )
        verdict, _ = data[0].seal("confirmed", now=data[-1] + 4)
        self.assertEqual(verdict["decision"], "accept")
        self.assertEqual(data[0].records[-1]["id"], "legal")

    def test_fake_unsigned_tampered_or_stale_collector_cannot_clear(self):
        from verifier.evidence import authenticate

        for mutation in (
            "missing",
            "unsigned",
            "tampered",
            "stale",
            "foreign-binding",
            "foreign-legal-policy",
            "foreign-record",
            "foreign-observations",
        ):
            data = self.setup_bundle()
            packet = self.packet(data)
            if mutation == "missing":
                packet = None
            elif mutation == "unsigned":
                packet["mac"] = "0" * 64
            elif mutation == "tampered":
                packet["trusted_evidence"]["law"]["passed"] = False
            else:
                if mutation == "stale":
                    packet["collected"] = data[-1] - 400
                elif mutation == "foreign-binding":
                    packet["binding"] = {**packet["binding"], "candidate": "c" * 40}
                elif mutation == "foreign-legal-policy":
                    packet["legal_policy_digest"] = "c" * 64
                elif mutation == "foreign-record":
                    packet["record_digest"] = "c" * 64
                else:
                    packet["observations_digest"] = "c" * 64
                packet["mac"] = authenticate({k: v for k, v in packet.items() if k != "mac"}, b"l" * 32)
            with self.subTest(mutation=mutation):
                summary = self.observe(data, packet)
                self.assertFalse(summary["release_cleared"])
                verdict, _ = data[0].seal("confirmed", now=data[-1] + 4)
                self.assertEqual(verdict["decision"], "reject")

    def test_public_page_baseline_cannot_substitute_for_candidate_proof(self):
        data = self.setup_bundle()
        # Authenticated collector accurately reports a wrong revision and actual 503.
        data[5]["browser"]["revision"] = "f" * 40
        data[2][0]["status"] = 503
        summary = self.observe(data, self.packet(data))
        self.assertFalse(summary["offline_review"])
        self.assertFalse(summary["rendered_routes"])
        self.assertFalse(summary["release_cleared"])

    def test_revoked_wrong_scope_or_unauthorized_human_cannot_clear(self):
        for patch in (
            {"revoked": True},
            {"actor": "coding-agent"},
            {"scope": "e" * 64},
            {"revision": "e" * 40},
            {"decision": "reject"},
            {"action": "merge"},
        ):
            data = self.setup_bundle()
            data[6].update(patch)
            with self.subTest(patch=patch):
                result = self.observe(data, self.packet(data))
                self.assertTrue(result["offline_review"])
                self.assertTrue(result["rendered_routes"])
                self.assertFalse(result["release_cleared"])

    def test_receipt_from_another_attempt_cannot_be_replayed(self):
        first = self.setup_bundle()
        second = self.setup_bundle()
        self.assertNotEqual(first[0].binding["attempt"], second[0].binding["attempt"])
        summary = self.observe(second, self.packet(first))
        self.assertFalse(summary["release_cleared"])
        self.assertFalse(summary["authenticated_collector"])

    def test_rendered_evidence_must_match_private_review(self):
        data = self.setup_bundle()
        data[2][0]["evidence"] = "other-browser"
        data[5]["other-browser"] = dict(data[5]["browser"])
        result = self.observe(data, self.packet(data))
        self.assertTrue(result["offline_review"])
        self.assertFalse(result["rendered_routes"])
        self.assertFalse(result["release_cleared"])

    def test_changed_protected_policy_raises_without_forging_observation(self):
        data = self.setup_bundle()
        packet = self.packet(data)
        data[3]["reviewers"].append("new-reviewer")
        with self.assertRaises(ValueError):
            self.observe(data, packet)
        self.assertEqual(len(data[0].records), 2)


if __name__ == "__main__":
    unittest.main()
