from pathlib import Path
import subprocess
import tempfile
import unittest

from adapters.publisher import PatchError, import_patch, validate_patch


PATCH = b"diff --git a/src/file.txt b/src/file.txt\nindex 1111111..2222222 100644\n--- a/src/file.txt\n+++ b/src/file.txt\n@@ -1 +1 @@\n-old\n+new\n"
POLICY = {"allowed_paths": ["src/*"], "max_changed_lines": 10}


class PublisherTests(unittest.TestCase):
    def test_portable_text_patch(self):
        record = validate_patch(PATCH, POLICY)
        self.assertEqual(record["paths"], ["src/file.txt"])
        self.assertEqual(record["changed_lines"], 2)
        self.assertEqual(record["publication"], "manual-only")

    def test_reject_escape_modes_lockfiles_and_credentials(self):
        for patch in (
            PATCH.replace(b"src/file.txt", b"../escape"),
            PATCH.replace(b"100644", b"120000"),
            PATCH.replace(b"100644", b"160000"),
            PATCH.replace(b"100644", b"100755"),
            PATCH.replace(b"src/file.txt", b"src/package-lock.json"),
            PATCH.replace(b"+new", b'+api_key = "a-super-secret-value"'),
            PATCH.replace(b"+new", b'+"api_key": "a-super-secret-value"'),
            PATCH.replace(b"+new", b"+secret: a-super-secret-value"),
            PATCH + b"GIT binary patch\n",
            PATCH + PATCH,
        ):
            with self.subTest(patch=patch[:60]), self.assertRaises(PatchError):
                validate_patch(patch, POLICY)
        with self.assertRaises(PatchError):
            validate_patch(PATCH, {"allowed_paths": ["docs/*"]})

    def test_apply_in_new_tree_without_hooks_or_source_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            subprocess.run(["git", "init", "-q", str(source)], check=True)
            (source / "src").mkdir()
            (source / "src/file.txt").write_text("old\n")
            subprocess.run(["git", "-C", str(source), "add", "src/file.txt"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(source),
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "commit",
                    "-qm",
                    "fixture",
                ],
                check=True,
            )
            sha = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"]).decode().strip()
            marker = root / "hook-ran"
            hook = source / ".git/hooks/post-checkout"
            hook.write_text("#!/bin/sh\ntouch " + str(marker) + "\n")
            hook.chmod(0o700)
            destination = root / "import"
            record = import_patch(source, sha, PATCH, destination, {**POLICY, "base_sha": sha})
            self.assertEqual((destination / "src/file.txt").read_text(), "new\n")
            self.assertEqual((source / "src/file.txt").read_text(), "old\n")
            self.assertFalse(marker.exists())
            self.assertFalse((destination / ".git").exists())
            self.assertEqual(record["status"], "imported-for-manual-review")
            with self.assertRaises(PatchError):
                import_patch(source, sha, PATCH, destination, {**POLICY, "base_sha": sha})
            invalid = PATCH.replace(b"-old", b"-unrelated")
            failed = root / "failed"
            with self.assertRaises(PatchError):
                import_patch(source, sha, invalid, failed, {**POLICY, "base_sha": sha})
            self.assertFalse(failed.exists())


if __name__ == "__main__":
    unittest.main()
