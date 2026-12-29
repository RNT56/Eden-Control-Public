"""Trusted manual publisher boundary. This module never pushes or executes candidate code."""

import fnmatch
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile


class PatchError(ValueError):
    pass


_LOCKFILES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "uv.lock",
    "poetry.lock",
    "Cargo.lock",
    "Gemfile.lock",
    "composer.lock",
    "bun.lock",
    "bun.lockb",
}
_SECRETS = re.compile(
    r"-----BEGIN (?:[A-Z ]*PRIVATE KEY|OPENSSH PRIVATE KEY)-----|"
    r"\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}|"
    r"\bAKIA[0-9A-Z]{16}\b|\bsk-[A-Za-z0-9_-]{20,}|"
    r"(?i:(?:password|secret|api[_-]?key|access[_-]?token)['\"]?\s*[:=]\s*"
    r"(?:['\"][^'\"\s]{12,}['\"]|[A-Za-z0-9_./+=-]{16,}))"
)


def _path(name, policy):
    if not re.fullmatch(r"[A-Za-z0-9_./-]+", name):
        raise PatchError("Patch paths must use unquoted portable characters")
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or str(path) != name
        or any(part in ("", ".", "..", ".git") for part in path.parts)
    ):
        raise PatchError("Unsafe patch path")
    if not any(fnmatch.fnmatchcase(name, pattern) for pattern in policy.get("allowed_paths", [])):
        raise PatchError("Patch changes a path outside the approved scope")
    protected = policy.get(
        "protected_paths",
        [
            ".github/*",
            "deploy/*",
            ".env",
            ".env.*",
            "**/.env",
            "**/.env.*",
            ".gitmodules",
            ".gitattributes",
        ],
    )
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in protected):
        raise PatchError("Patch changes a protected path")
    if path.name in _LOCKFILES and not policy.get("allow_lockfiles", False):
        raise PatchError("Lockfile changes require explicit policy permission")
    return name


def validate_patch(patch, policy):
    if not isinstance(patch, bytes) or not patch or len(patch) > policy.get("max_bytes", 262144):
        raise PatchError("Patch is empty or exceeds the size limit")
    try:
        text = patch.decode("utf-8")
    except UnicodeDecodeError:
        raise PatchError("Only UTF-8 text patches are permitted") from None
    if "\x00" in text or "\r" in text:
        raise PatchError("Patch contains binary or noncanonical bytes")
    paths, changed = [], 0
    in_hunk = False
    for line in text.splitlines():
        if line.startswith("diff --git "):
            match = re.fullmatch(r"diff --git a/(\S+) b/(\S+)", line)
            if not match or match[1] != match[2]:
                raise PatchError("Renames, copies and quoted paths require manual handling")
            path = _path(match[1], policy)
            if path in paths:
                raise PatchError("Duplicate patch path")
            paths.append(path)
            in_hunk = False
        elif line.startswith(("new file mode ", "deleted file mode ")):
            if line.rsplit(" ", 1)[-1] != "100644":
                raise PatchError("Only ordinary non-executable files are permitted")
        elif line.startswith(
            (
                "old mode ",
                "new mode ",
                "rename ",
                "copy ",
                "similarity ",
                "dissimilarity ",
                "GIT binary patch",
                "Binary files ",
            )
        ):
            raise PatchError("Unsupported file metadata or binary content")
        elif line.startswith("index "):
            if not re.fullmatch(r"index [0-9a-f]+\.\.[0-9a-f]+(?: 100644)?", line):
                raise PatchError("Unsafe index mode")
        elif line.startswith(("--- ", "+++ ")):
            expected = "a/" if line.startswith("--- ") else "b/"
            name = line[4:]
            if name != "/dev/null" and (not paths or name != expected + paths[-1]):
                raise PatchError("Patch header path mismatch")
            in_hunk = False
        elif line.startswith("@@ "):
            if not paths or not re.match(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@", line):
                raise PatchError("Invalid patch hunk")
            in_hunk = True
        elif line.startswith(("+", "-")) and in_hunk:
            changed += 1
            if line.startswith("+") and _SECRETS.search(line[1:]):
                raise PatchError("Potential credential in patch")
        elif line.startswith(" ") and in_hunk:
            pass
        elif line == "\\ No newline at end of file" and in_hunk:
            pass
        elif line:
            raise PatchError("Unexpected patch record")
    if not paths or not changed or len(paths) > policy.get("max_files", 20):
        raise PatchError("Patch has no changes or exceeds the file limit")
    if changed > policy.get("max_changed_lines", 1000):
        raise PatchError("Patch exceeds the changed-line limit")
    return {
        "paths": paths,
        "changed_lines": changed,
        "bytes": len(patch),
        "digest": hashlib.sha256(patch).hexdigest(),
        "publication": "manual-only",
    }


def _git(args, *, cwd, data=None):
    env = {
        "PATH": os.defpath,
        "LANG": "C",
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_CEILING_DIRECTORIES": str(Path(cwd).resolve().parent),
    }
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false", *args],
        cwd=cwd,
        env=env,
        input=data,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        raise PatchError("Trusted git operation failed with exit " + str(result.returncode))
    return result.stdout


def import_patch(source_git, base_sha, patch, destination, policy):
    """Export a pinned tree and apply a validated patch to a new disposable directory.

    No candidate hooks, package installers, test scripts, commits or pushes run.
    Symlinks and special files in the approved tree require manual handling.
    """
    receipt = validate_patch(patch, policy)
    if not re.fullmatch(r"[0-9a-f]{40}", base_sha) or base_sha != policy.get("base_sha"):
        raise PatchError("Base SHA differs from approved policy")
    source = Path(source_git).resolve(strict=True)
    dest = Path(destination)
    if dest.exists() or dest.is_symlink():
        raise PatchError("Import destination must be new")
    # Pin a real commit before asking git to export it. Archive reads objects only.
    actual = _git(["rev-parse", "--verify", base_sha + "^{commit}"], cwd=source).decode().strip()
    if actual != base_sha:
        raise PatchError("Approved base commit is unavailable")
    tree = _git(["archive", "--format=tar", base_sha], cwd=source)
    limit = policy.get("max_tree_bytes", 64 * 1024 * 1024)
    if len(tree) > limit:
        raise PatchError("Approved source tree exceeds import limit")
    dest.mkdir(mode=0o700, parents=False)
    try:
        total, count = 0, 0
        with tarfile.open(fileobj=io.BytesIO(tree), mode="r:") as archive:
            for item in archive:
                path = PurePosixPath(item.name)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or ".git" in path.parts
                    or item.issym()
                    or item.islnk()
                    or not (item.isfile() or item.isdir())
                ):
                    raise PatchError("Unsafe source tree entry")
                count += 1
                total += item.size
                if total > limit or count > 10000:
                    raise PatchError("Approved source tree exceeds import limit")
                target = dest.joinpath(*path.parts)
                if item.isdir():
                    target.mkdir(mode=0o700, parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with archive.extractfile(item) as incoming, target.open("xb") as outgoing:
                        shutil.copyfileobj(incoming, outgoing)
                    target.chmod(0o600)
        _git(["apply", "--check", "--whitespace=error", "-"], cwd=dest, data=patch)
        _git(["apply", "--whitespace=error", "-"], cwd=dest, data=patch)
        for path in receipt["paths"]:
            changed = dest / path
            if changed.is_symlink():
                raise PatchError("Imported patch contains a symlink")
            if changed.is_file() and _SECRETS.search(changed.read_text(encoding="utf-8")):
                raise PatchError("Potential credential in imported file")
        return {
            **receipt,
            "base_sha": base_sha,
            "destination": str(dest.resolve()),
            "status": "imported-for-manual-review",
        }
    except BaseException:
        shutil.rmtree(dest)
        raise
