"""Fixed-argv fixture execution and a fail-closed disposable VM contract.

This module never interprets task text as a command. Local execution is exclusively
for trusted fixtures. A clean archive is file separation, not process isolation.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import selectors
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time
from typing import Protocol
import uuid


class PolicyError(ValueError):
    pass


class IsolationUnavailable(PolicyError):
    pass


def executable_digest(path: str | Path) -> str:
    with Path(path).open("rb") as handle:
        return (
            hashlib.file_digest(handle, "sha256").hexdigest()
            if hasattr(hashlib, "file_digest")
            else _digest_stream(handle)
        )


def _digest_stream(handle) -> str:
    digest = hashlib.sha256()
    for data in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(data)
    return digest.hexdigest()


def _relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if not value or path.is_absolute() or ".." in path.parts or "\\" in value or "\0" in value:
        raise PolicyError("invalid workspace path")
    return path


class CommandRegistry:
    """Registry contents must match a digest obtained from protected policy."""

    def __init__(self, data: dict, digest: str):
        # Snapshot policy so changes to a caller's dictionary cannot alter commands.
        self._data = json.loads(json.dumps(data))
        self.digest = digest
        if self._data.get("schema") != "eden.commands/v1" or not self._data.get("version"):
            raise PolicyError("unsupported command registry")
        profiles = self._data.get("profiles")
        if not isinstance(profiles, dict) or not profiles:
            raise PolicyError("empty command registry")
        for key, profile in profiles.items():
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", key):
                raise PolicyError("invalid profile identifier")
            argv = profile.get("argv")
            if (
                not isinstance(argv, list)
                or not argv
                or not all(isinstance(v, str) and "\0" not in v for v in argv)
            ):
                raise PolicyError("argv must be a fixed string array")
            if not Path(argv[0]).is_absolute() or not re.fullmatch(
                r"[a-f0-9]{64}", profile.get("executable_sha256", "")
            ):
                raise PolicyError("executable must have an absolute path and digest")
            if Path(argv[0]).name in {"sh", "bash", "zsh", "dash", "fish", "csh", "tcsh", "env"}:
                raise PolicyError("shell and environment dispatchers are forbidden")
            _relative(profile.get("cwd", "."))
            if not isinstance(profile.get("tool_version"), str) or not profile["tool_version"]:
                raise PolicyError("tool version is required")
            if (
                type(profile.get("timeout_seconds")) not in (int, float)
                or not 0 < profile["timeout_seconds"] <= 2700
            ):
                raise PolicyError("invalid timeout")
            if (
                type(profile.get("max_output_bytes")) is not int
                or not 1 <= profile["max_output_bytes"] <= 16 * 1024 * 1024
            ):
                raise PolicyError("invalid output budget")
            if profile.get("network") not in ("denied", "allowlisted", "trusted-fixture"):
                raise PolicyError("network policy is required")
            capabilities = profile.get("capabilities", [])
            if not isinstance(capabilities, list) or not all(isinstance(c, str) for c in capabilities):
                raise PolicyError("invalid capabilities")
            env = profile.get("environment", {})
            if not isinstance(env, dict) or any(
                k not in {"LANG", "LC_ALL", "TZ", "PYTHONHASHSEED", "NODE_ENV"} or not isinstance(v, str)
                for k, v in env.items()
            ):
                raise PolicyError("only fixed non-secret environment values are supported")

    @classmethod
    def load(cls, path: str | Path, expected_digest: str) -> "CommandRegistry":
        content = Path(path).read_bytes()
        actual = hashlib.sha256(content).hexdigest()
        if actual != expected_digest:
            raise PolicyError("protected registry digest mismatch")
        return cls(json.loads(content), actual)

    def profile(self, name: str) -> dict:
        try:
            return json.loads(json.dumps(self._data["profiles"][name]))
        except KeyError:
            raise PolicyError("profile is not allowlisted") from None


class DisposableWorkspace:
    def __init__(self, path: Path, base: str):
        self.path, self.base, self.cleanup_confirmed = path, base, False

    @classmethod
    def from_git(
        cls, repository: str | Path, base: str, *, root: str | Path, max_bytes: int = 128 * 1024 * 1024
    ) -> "DisposableWorkspace":
        if not re.fullmatch(r"[a-f0-9]{40}", base):
            raise PolicyError("base must be a complete immutable git revision")
        repository = Path(repository).resolve(strict=True)
        root = Path(root).resolve(strict=True)
        # archive reads repository objects and runs no candidate hooks or scripts.
        result = subprocess.run(
            [
                "/usr/bin/git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(repository),
                "archive",
                "--format=tar",
                base,
            ],
            env={
                "PATH": "/usr/bin:/bin",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "HOME": str(root),
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=True,
        )
        if len(result.stdout) > max_bytes:
            raise PolicyError("workspace archive exceeds budget")
        destination = Path(tempfile.mkdtemp(prefix="eden-attempt-", dir=root))
        workspace = cls(destination, base)
        try:
            with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
                members = archive.getmembers()
                if sum(member.size for member in members) > max_bytes:
                    raise PolicyError("expanded workspace exceeds budget")
                for member in members:
                    relative = _relative(member.name.rstrip("/"))
                    if ".git" in relative.parts or not (member.isfile() or member.isdir()):
                        raise PolicyError("links, git metadata and special files are forbidden")
                    target = destination.joinpath(*relative.parts)
                    if member.isdir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with archive.extractfile(member) as source, target.open("xb") as output:
                            shutil.copyfileobj(source, output)
                        target.chmod(0o755 if member.mode & 0o111 else 0o644)
            return workspace
        except BaseException:
            workspace.cleanup()
            raise

    def cleanup(self) -> dict:
        if self.path.is_symlink():
            self.path.unlink()
        elif self.path.exists():
            shutil.rmtree(self.path)
        self.cleanup_confirmed = not self.path.exists() and not self.path.is_symlink()
        return {
            "workspace_removed": self.cleanup_confirmed,
            "cleanup": "confirmed" if self.cleanup_confirmed else "failed",
        }

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.cleanup()


def _stop_group(process: subprocess.Popen) -> bool:
    # Kill the group even if its parent already exited, to catch leftover listeners.
    for sig, duration in ((signal.SIGTERM, 0.3), (signal.SIGKILL, 1.0)):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            break
        except PermissionError as error:
            # A host sandbox can refuse group signalling. Terminate the direct
            # child if permitted, and retain a failed cleanup verdict.
            try:
                process.kill()
                process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
            process._eden_cleanup_error = "group-signal-denied-" + str(error.errno)
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            process.poll()
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                process.wait(timeout=2)
                process._eden_cleanup_error = None
                return True
            except PermissionError as error:
                process._eden_cleanup_error = "group-observation-denied-" + str(error.errno)
            time.sleep(0.01)
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process._eden_cleanup_error = "direct-child-did-not-exit"
        return False
    try:
        os.killpg(process.pid, 0)
        return False
    except ProcessLookupError:
        process._eden_cleanup_error = None
        return True
    except PermissionError as error:
        process._eden_cleanup_error = "final-group-observation-denied-" + str(error.errno)
        return False


def run_profile(
    registry: CommandRegistry,
    profile_id: str,
    workspace: str | Path,
    *,
    trusted_fixture: bool = False,
    granted_capabilities=(),
    cancel_event=None,
    attempt_budget_seconds: float = 2700,
) -> dict:
    """Run reviewed fixture code locally. This API cannot run untrusted candidates."""
    profile = registry.profile(profile_id)
    if not trusted_fixture:
        raise IsolationUnavailable("untrusted candidates require a qualified disposable VM backend")
    if (
        profile["network"] != "trusted-fixture"
        or profile.get("capabilities")
        or tuple(granted_capabilities)
    ):
        raise IsolationUnavailable(
            "local fixture mode cannot enforce network or external capability isolation"
        )
    root = Path(workspace).resolve(strict=True)
    if root == Path("/") or root == Path.home() or not root.is_dir():
        raise PolicyError("a disposable workspace is required")
    cwd = root.joinpath(*_relative(profile["cwd"]).parts).resolve(strict=True)
    if not cwd.is_relative_to(root) or not cwd.is_dir():
        raise PolicyError("working directory escapes workspace")
    executable = Path(profile["argv"][0]).resolve(strict=True)
    if executable.is_relative_to(root) or executable_digest(executable) != profile["executable_sha256"]:
        raise PolicyError("tool executable does not match protected pin")
    if not 0 < attempt_budget_seconds <= 2700:
        raise PolicyError("attempt budget is invalid")
    timeout = min(profile["timeout_seconds"], attempt_budget_seconds)
    private = Path(tempfile.mkdtemp(prefix="eden-env-"))
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(private),
        "TMPDIR": str(private),
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    env.update(profile.get("environment", {}))
    process = None
    output = bytearray()
    reason = "completed"
    started = time.monotonic()
    cleanup = False
    try:
        process = subprocess.Popen(
            profile["argv"],
            shell=False,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                if cancel_event is not None and cancel_event.is_set():
                    reason = "cancelled"
                    break
                if time.monotonic() - started >= timeout:
                    reason = "timeout"
                    break
                for key, _ in selector.select(0.025):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                    else:
                        remaining = profile["max_output_bytes"] - len(output)
                        output.extend(chunk[:remaining])
                        if len(chunk) > remaining:
                            reason = "output-budget"
                            break
                if reason != "completed":
                    break
            # A process can close stdout while continuing to run.
            while reason == "completed" and process.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    reason = "cancelled"
                elif time.monotonic() - started >= timeout:
                    reason = "timeout"
                else:
                    time.sleep(0.025)
        cleanup = _stop_group(process)
        return {
            "schema": "eden.command-result/v1",
            "run_id": str(uuid.uuid4()),
            "profile": profile_id,
            "registry_digest": registry.digest,
            "tool_version": profile["tool_version"],
            "exit_code": process.returncode,
            "reason": reason,
            "result": "pass" if reason == "completed" and process.returncode == 0 and cleanup else "fail",
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "output": bytes(output).decode("utf-8", errors="replace"),
            "output_sha256": hashlib.sha256(output).hexdigest(),
            "cleanup": "confirmed" if cleanup else "failed",
            "cleanup_error": getattr(process, "_eden_cleanup_error", None),
            "boundary": "trusted-local-fixture",
        }
    finally:
        if process is not None:
            if not cleanup:
                _stop_group(process)
            process.stdout.close()
        shutil.rmtree(private)


class DisposableVMBackend(Protocol):
    """Protected operator implementation owns guest lifecycle and network controls."""

    qualified: bool
    capabilities: frozenset[str]

    def execute(
        self,
        *,
        profile_id: str,
        registry_digest: str,
        profile: dict,
        workspace: Path,
        timeout_seconds: float,
    ) -> dict: ...
    def teardown(self) -> dict: ...


def run_isolated(
    registry: CommandRegistry,
    profile_id: str,
    workspace: str | Path,
    *,
    backend: DisposableVMBackend | None = None,
    granted_capabilities=(),
    attempt_budget_seconds: float = 2700,
) -> dict:
    """No bundled VM adapter is qualified. A missing adapter always blocks execution."""
    profile = registry.profile(profile_id)
    required = frozenset(profile.get("capabilities", [])) | {
        "disposable-vm",
        "no-host-mounts",
        "no-agent",
        "no-production-routes",
        "bounded-resources",
        "network-" + profile["network"],
    }
    if backend is None or backend.qualified is not True or not required <= backend.capabilities:
        raise IsolationUnavailable("disposable VM capability qualification is missing")
    if not set(profile.get("capabilities", [])) <= set(granted_capabilities):
        raise PolicyError("task does not grant required profile capabilities")
    if not 0 < attempt_budget_seconds <= 2700:
        raise PolicyError("attempt budget is invalid")
    result = None
    try:
        result = backend.execute(
            profile_id=profile_id,
            registry_digest=registry.digest,
            profile=profile,
            workspace=Path(workspace).resolve(strict=True),
            timeout_seconds=min(attempt_budget_seconds, profile["timeout_seconds"]),
        )
    finally:
        cleanup = backend.teardown()
    if cleanup.get("cleanup") != "confirmed" or cleanup.get("remaining_resources") != []:
        raise IsolationUnavailable("VM teardown could not be independently confirmed")
    if (
        not isinstance(result, dict)
        or result.get("profile") != profile_id
        or result.get("registry_digest") != registry.digest
    ):
        raise PolicyError("VM result is not bound to the protected profile")
    result["cleanup"] = "confirmed"
    return result
