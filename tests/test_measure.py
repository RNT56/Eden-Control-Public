"""Synthetic observations exercise gates without claiming production measurements."""

import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy import measure


class PeakOverlapTests(unittest.TestCase):
    def fixtures(self):
        samples = [
            {
                "schema": "eden.capacity-sample/v1",
                "system": "Linux",
                "session": "fictional-capacity-session",
                "sequence": sequence,
                "interval_seconds": 5,
                "at": 1000 + sequence * 5,
                "monotonic_ns": (100 + sequence * 5) * 1000000000,
                "filesystem_device": 1,
                "disk_total": 100000,
                "disk_available": free,
                "mem_total": 10000,
                "mem_available": 9000 - sequence * 100,
            }
            for sequence, free in enumerate((80000, 80500, 79000, 78000, 79500, 77000, 79500))
        ]
        windows = {
            "schema": "eden.workload-windows/v1",
            "actor": "fixture-operator",
            "recorded_at": 1040,
            "workloads": {
                "build": {"start": 1000, "end": 1030, "evidence_sha256": "a" * 64},
                "application": {"start": 1005, "end": 1025, "evidence_sha256": "b" * 64},
                "backup": {"start": 1010, "end": 1020, "evidence_sha256": "c" * 64},
            },
        }
        return samples, windows

    def definition(self):
        return {
            "schema": "eden.capacity-workloads/v1",
            "actor": "fixture-operator",
            "reviewed_at": 999,
            "workloads": ["application", "backup", "build"],
        }

    def verdict(self, samples, windows):
        return measure.summarize(samples, windows, "fixture-operator", self.definition(), current_time=1050)

    def test_fragment_requires_common_measured_overlap_and_uses_conservative_capacity(self):
        samples, windows = self.fixtures()
        fragment = self.verdict(samples, windows)["peak_overlap"]
        self.assertTrue(fragment["observed"])
        self.assertEqual(3500, fragment["peak_disk_increment_bytes"])
        self.assertEqual(8400, fragment["min_available_memory_bytes"])
        self.assertEqual(3, fragment["overlap_samples"])
        self.assertEqual(1010, fragment["overlap_start"])
        self.assertEqual(1020, fragment["overlap_end"])

    def test_missing_or_unknown_workload_blocks(self):
        for change in ("missing", "extra"):
            samples, windows = self.fixtures()
            if change == "missing":
                windows["workloads"].pop("application")
            else:
                windows["workloads"]["model"] = windows["workloads"]["build"]
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.verdict(samples, windows)

    def test_definition_is_explicit_reviewed_and_bounded(self):
        samples, windows = self.fixtures()
        for value in (
            None,
            {},
            dict(self.definition(), actor="other"),
            dict(self.definition(), reviewed_at=1001),
            dict(self.definition(), workloads=["build", "backup"]),
            dict(self.definition(), workloads=["build", "backup", "build"]),
            dict(self.definition(), workloads=["build", "backup", "-option"]),
            dict(self.definition(), workloads=["job" + str(i) for i in range(33)]),
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                measure.summarize(samples, windows, "fixture-operator", value, current_time=1050)
        renamed = {
            "alpha": windows["workloads"]["application"],
            "beta": windows["workloads"]["backup"],
            "gamma": windows["workloads"]["build"],
        }
        windows["workloads"] = renamed
        result = measure.summarize(
            samples,
            windows,
            "fixture-operator",
            dict(self.definition(), workloads=list(renamed)),
            current_time=1050,
        )
        self.assertEqual(result["peak_overlap"]["required_workloads"], sorted(renamed))
        self.assertEqual(len(result["peak_overlap"]["definition_sha256"]), 64)

    def test_disjoint_or_unmeasured_overlap_blocks(self):
        samples, windows = self.fixtures()
        windows["workloads"]["backup"].update(start=1020, end=1030)
        with self.assertRaises(ValueError):
            self.verdict(samples, windows)
        windows["workloads"]["backup"].update(start=1011, end=1021)
        with self.assertRaises(ValueError):
            self.verdict(samples, windows)

    def test_operator_identity_evidence_and_record_time_required(self):
        samples, baseline = self.fixtures()
        changes = [
            lambda value: value.update(actor="untrusted-worker"),
            lambda value: value.update(recorded_at=1060),
            lambda value: value.update(recorded_at=1005),
            lambda value: value["workloads"]["build"].pop("evidence_sha256"),
            lambda value: value["workloads"]["build"].update(start=999),
            lambda value: value["workloads"]["build"].update(end=1031),
        ]
        for change in changes:
            windows = copy.deepcopy(baseline)
            change(windows)
            with self.subTest(windows=windows), self.assertRaises(ValueError):
                self.verdict(samples, windows)

    def test_future_gapped_reordered_duplicate_and_changed_filesystem_samples_block(self):
        baseline, windows = self.fixtures()
        changes = [
            lambda records: records[-1].update(at=1060),
            lambda records: records[3].update(at=1024),
            lambda records: records[3].update(at=1009),
            lambda records: records[3].update(sequence=2),
            lambda records: records[3].update(session="different-session"),
            lambda records: records[3].update(filesystem_device=2),
            lambda records: records[3].update(monotonic_ns=1),
            lambda records: records[3].update(mem_available=None),
            lambda records: records[3].update(disk_available=float("nan")),
            lambda records: records[3].update(interval_seconds=300),
            lambda records: records[3].update(system="Darwin"),
        ]
        for change in changes:
            samples = copy.deepcopy(baseline)
            change(samples)
            with self.subTest(sample=samples[3]), self.assertRaises(ValueError):
                self.verdict(samples, windows)
        with self.assertRaises(ValueError):
            self.verdict(baseline[:2], windows)
        with self.assertRaises(ValueError):
            self.verdict([None] * 3, windows)


class ProtectedRecordTests(unittest.TestCase):
    def write_private(self, path, value):
        path.write_text(value)
        path.chmod(0o600)

    def test_private_regular_operator_records_required_and_output_bound_to_digests(self):
        samples, windows = PeakOverlapTests().fixtures()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sample_path, windows_path = root / "samples.jsonl", root / "windows.json"
            self.write_private(sample_path, "".join(json.dumps(value) + "\n" for value in samples))
            self.write_private(windows_path, json.dumps(windows))
            definition_path = root / "definition.json"
            self.write_private(definition_path, json.dumps(PeakOverlapTests().definition()))
            with patch("deploy.measure.time.time", return_value=1050):
                result = measure.summarize_files(
                    sample_path, windows_path, "fixture-operator", definition_path
                )
            self.assertEqual(64, len(result["peak_overlap"]["sample_sha256"]))
            self.assertEqual(64, len(result["peak_overlap"]["windows_sha256"]))
            definition_path.chmod(0o640)
            with self.assertRaises(ValueError):
                measure.summarize_files(sample_path, windows_path, "fixture-operator", definition_path)
            definition_path.chmod(0o600)
            windows_path.chmod(0o640)
            with self.assertRaises(ValueError):
                measure.summarize_files(sample_path, windows_path, "fixture-operator", definition_path)
            windows_path.chmod(0o600)
            linked = root / "linked.json"
            linked.symlink_to(windows_path)
            with self.assertRaises((OSError, ValueError)):
                measure.protected_bytes(linked)

    def test_truncated_samples_and_oversized_files_fail(self):
        with tempfile.TemporaryDirectory() as temporary:
            record = Path(temporary) / "record"
            self.write_private(record, "{}")
            with self.assertRaises(ValueError):
                measure.summarize_files(record, record, "fixture-operator", record)
            with record.open("wb") as stream:
                stream.truncate(measure.MAX_RECORD_BYTES + 1)
            with self.assertRaises(ValueError):
                measure.protected_bytes(record)


class SamplerBoundsTests(unittest.TestCase):
    def test_interval_duration_and_count_are_bounded(self):
        self.assertEqual(13, measure.parameters(5, duration=60))
        self.assertEqual(3, measure.parameters(5, count=3))
        self.assertLessEqual((measure.parameters(299, duration=86400) - 1) * 299, 86400)
        for values in (
            (1, 3, None),
            (301, 3, None),
            (float("nan"), 3, None),
            (5, 2, None),
            (5, 20000, None),
            (300, 1000, None),
            (5, None, 86401),
            (5, None, 1),
            (5, 3, 10),
            (5, None, None),
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                measure.parameters(*values)

    def test_sampler_only_creates_requested_private_file_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "measurements.jsonl"
            with (
                patch("deploy.measure.platform.system", return_value="Linux"),
                patch("deploy.measure.capacity_sample", side_effect=lambda *args: {"sequence": args[-1]}),
                patch("deploy.measure.time.sleep"),
            ):
                result = measure.collect(temporary, output, 5, count=3)
                self.assertEqual(3, result["samples"])
                self.assertEqual(3, len(output.read_text().splitlines()))
                self.assertEqual(0o600, output.stat().st_mode & 0o777)
                before = output.read_bytes()
                with self.assertRaises(FileExistsError):
                    measure.collect(temporary, output, 5, count=3)
                self.assertEqual(before, output.read_bytes())
            self.assertEqual([output], list(Path(temporary).iterdir()))

    def test_non_linux_sampling_refuses_before_creating_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "samples"
            with (
                patch("deploy.measure.platform.system", return_value="Darwin"),
                self.assertRaises(ValueError),
            ):
                measure.collect(temporary, output, 5, count=3)
            self.assertFalse(output.exists())
