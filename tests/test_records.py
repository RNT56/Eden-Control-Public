"""Synthetic records exercise consistency, not legal suitability."""

import copy
import json
import unittest

from verifier.records import DECISIONS, PLACEHOLDER, evaluate, normalized

DAY = "2030-01-28"
REV = "a" * 40


def fixture():
    decisions = {
        name: {"status": "na", "reason": "Inventory reviewed", "evidence": "inventory", "sources": ["law"]}
        for name in DECISIONS
    }
    decisions["privacy"].update(status="applies", surfaces=["notice"])
    return {
        "project": "reviewed-product",
        "environment": "staging",
        "revision": REV,
        "reviewed": DAY,
        "locales": ["en", "ja"],
        "blockers": [],
        "review": dict.fromkeys(("coverage", "operator_facts", "law", "runtime", "copy_parity"), "proof"),
        "sources": [
            {
                "id": "law",
                "url": "https://authority.invalid/rule",
                "checked": DAY,
                "provision": "Article 5",
                "effective": "Reviewed commencement",
                "evidence": "proof",
            }
        ],
        "decisions": decisions,
        "surfaces": [
            {
                "id": "notice",
                "kind": "web",
                "checks": [
                    {
                        "locale": locale,
                        "observed_locale": locale,
                        "heading": "Privacy",
                        "expected_heading": "Privacy",
                        "content": "Completed rendered notice with all required disclosures and contact details. "
                        * 3,
                        "path": "/privacy?lang=" + locale,
                        "expected_path": "/privacy?lang=" + locale,
                        "status": 200,
                        "passed": True,
                        "evidence": "browser",
                    }
                    for locale in ("en", "ja")
                ],
            }
        ],
        "flows": [
            {
                "id": "delivery",
                "purpose": "Delivery",
                "basis": "Contract",
                "recipients": "Operator",
                "retention": "One day",
                "transfers": "No external transfers",
                "access": "Support channel",
                "evidence": "proof",
                "surfaces": ["notice"],
            }
        ],
    }


class RecordTests(unittest.TestCase):
    def test_complete_record(self):
        self.assertEqual(evaluate(fixture(), REV, DAY), [])

    def test_normalization_and_placeholders(self):
        self.assertEqual(normalized("  Ａ\u00a0  B\nC "), "A B C")
        for value in (
            "[Name]",
            "{{ operator }}",
            "TODO",
            "example.com",
            "Your address",
            "lorem ipsum",
            "Platzhalter",
            "à compléter",
            "da tradurre",
            "待填写",
            "未翻訳",
            "번역 예정",
            "translation missing",
            "address pending",
            "unknown",
            "unverified",
            "n/a",
            "None",
            "inconnu",
            "未知",
            "example.example",
            "postal address is not yet available",
            "translation is coming soon",
            "Interim notice",
            "Postal address currently unavailable",
            "These details are pending confirmation",
            "Anschrift folgt",
            "John Doe",
        ):
            with self.subTest(value=value):
                self.assertIsNotNone(PLACEHOLDER.search(value))
        self.assertIsNone(PLACEHOLDER.search("The operator retains records for one day."))

    def test_missing_fields_fail(self):
        for name in fixture():
            data = fixture()
            del data[name]
            with self.subTest(name=name):
                self.assertTrue(evaluate(data, REV, DAY))

    def test_sources(self):
        for patch in (
            {"id": ""},
            {"url": "http://authority.invalid"},
            {"url": "https://reader@host.invalid"},
            {"url": "https://host.invalid:invalid"},
            {"url": "https://host.invalid:0"},
            {"url": "https://host.invalid/\nroute"},
            {"url": []},
            {"checked": "2029-01-28"},
            {"checked": "2030-02-30"},
            {"effective": ""},
            {"provision": "[article]"},
            {"evidence": None},
        ):
            data = fixture()
            data["sources"][0].update(patch)
            with self.subTest(patch=patch):
                self.assertTrue(evaluate(data, REV, DAY))
        data = fixture()
        data["sources"] *= 2
        self.assertTrue(evaluate(data, REV, DAY))

    def test_rendered_checks(self):
        for patch in (
            {"status": True},
            {"status": "200"},
            {"status": 503},
            {"passed": 1},
            {"observed_locale": "en"},
            {"locale": []},
            {"heading": "Home"},
            {"heading": "Privacy "},
            {"expected_heading": ""},
            {"content": "Too short"},
            {"content": "[Name]" * 90},
            {"expected_path": "//host.invalid/privacy"},
            {"path": "/"},
            {"expected_path": "https://host.invalid/privacy"},
            {"evidence": []},
        ):
            data = fixture()
            data["surfaces"][0]["checks"][1].update(patch)
            with self.subTest(patch=patch):
                self.assertTrue(evaluate(data, REV, DAY))
        for checks in ([], [fixture()["surfaces"][0]["checks"][0]] * 2, [None]):
            data = fixture()
            data["surfaces"][0]["checks"] = checks
            self.assertTrue(evaluate(data, REV, DAY))

    def test_native_and_control(self):
        data = fixture()
        data["surfaces"][0]["kind"] = "native"
        for check in data["surfaces"][0]["checks"]:
            del check["status"], check["path"], check["expected_path"]
        self.assertEqual(evaluate(data, REV, DAY), [])
        data["surfaces"].append(
            {"id": "button", "kind": "control", "checks": [{"passed": True, "evidence": "proof"}]}
        )
        data["decisions"]["device"].update(status="applies", surfaces=["button"])
        self.assertEqual(evaluate(data, REV, DAY), [])
        data["decisions"]["privacy"]["surfaces"] = ["button"]
        self.assertTrue(evaluate(data, REV, DAY))
        data["surfaces"][1]["checks"] *= 2
        self.assertIn("surface.1.control-count", evaluate(data, REV, DAY))

    def test_decisions_and_references(self):
        for patch in (
            {"status": "unknown"},
            {"reason": ""},
            {"evidence": "TODO"},
            {"sources": []},
            {"sources": ["missing"]},
            {"sources": ["law", "law"]},
            {"sources": [{}]},
            {"surfaces": []},
            {"surfaces": ["missing"]},
            {"surfaces": ["notice", "notice"]},
        ):
            data = fixture()
            data["decisions"]["privacy"].update(patch)
            with self.subTest(patch=patch):
                self.assertTrue(evaluate(data, REV, DAY))
        data = fixture()
        data["decisions"]["identity"]["surfaces"] = ["notice"]
        self.assertTrue(evaluate(data, REV, DAY))
        data = fixture()
        data["surfaces"].append(
            {"id": "orphan", "kind": "control", "checks": [{"passed": True, "evidence": "proof"}]}
        )
        self.assertIn("record.orphaned-surfaces", evaluate(data, REV, DAY))

    def test_flows_and_empty_inventory(self):
        for name in fixture()["flows"][0]:
            data = fixture()
            del data["flows"][0][name]
            with self.subTest(name=name):
                self.assertTrue(evaluate(data, REV, DAY))
        data = fixture()
        data["flows"] = []
        self.assertTrue(evaluate(data, REV, DAY))
        data["no_flows_reason"] = "No processing occurs"
        data["surfaces"] = []
        data["no_surfaces_reason"] = "No public interface"
        data["decisions"]["privacy"].update(status="na", surfaces=[])
        self.assertEqual(evaluate(data, REV, DAY), [])
        del data["no_surfaces_reason"]
        self.assertTrue(evaluate(data, REV, DAY))

    def test_malformed_nested_types_never_raise(self):
        values = (None, True, 23, "wrong", [], {}, [None], [["nested"]])
        for name in fixture():
            for value in values:
                data = fixture()
                data[name] = copy.deepcopy(value)
                with self.subTest(name=name, value=value):
                    self.assertIsInstance(evaluate(data, REV, DAY), list)
        for section in ("sources", "surfaces", "flows"):
            for value in values:
                data = fixture()
                data[section] = [copy.deepcopy(value)]
                self.assertTrue(evaluate(data, REV, DAY))
        for parent in ("sources", "surfaces", "flows"):
            for name in fixture()[parent][0]:
                for value in values:
                    data = fixture()
                    data[parent][0][name] = copy.deepcopy(value)
                    self.assertIsInstance(evaluate(data, REV, DAY), list)

    def test_private_data_never_echoed(self):
        data = fixture()
        data["decisions"]["PRIVATE EMAIL ADDRESS"] = {"status": "unknown"}
        data["blockers"] = ["PRIVATE EMAIL ADDRESS"]
        data["sources"][0]["url"] = "PRIVATE EMAIL ADDRESS"
        self.assertNotIn("PRIVATE", json.dumps(evaluate(data, REV, DAY)))
        self.assertTrue(evaluate(None, REV, DAY))
        for revision, day in ((None, DAY), (REV, None), ([], []), (REV, "20300128")):
            self.assertTrue(evaluate(fixture(), revision, day))


if __name__ == "__main__":
    unittest.main()
