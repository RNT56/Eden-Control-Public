"""Run local checks on a private copy. This command never dispatches, publishes or qualifies a host."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator

Record = dict[str, Any]

ROOT = Path(__file__).resolve().parent
TOOLS = {
    "mypy": "--version",
    "age-keygen": "--version",
    "git": "--version",
    "docker": "--version",
    "ruff": "--version",
    "go": "version",
    "node": "--version",
    "python3.10": "--version",
    "python3.12": "--version",
    "python3.13": "--version",
    "age": "--version",
    "restic": "version",
    "swiftc": "--version",
    "shellcheck": "--version",
}
EXTERNAL = (
    "external-vm",
    "hardware-approval",
    "restore-and-rollback",
    "alert-delivery",
    "passive-window",
    "hosted-observer",
    "human-release-review",
    "real-supervised-trials",
)


def inventory() -> dict[str, str | None]:
    versions: dict[str, str | None] = {}
    for tool, flag in TOOLS.items():
        try:
            output = subprocess.check_output([tool, flag], stderr=subprocess.STDOUT, text=True, timeout=15)
            versions[tool] = next(
                (line for line in output.splitlines() if re.search(r"\d+\.\d+", line)),
                output.splitlines()[0],
            )
        except (OSError, subprocess.SubprocessError, IndexError):
            versions[tool] = None
    return versions


def snapshot(folder: Path) -> Record:
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", *args], cwd=ROOT)

    if Path(git("rev-parse", "--show-toplevel").decode().strip()) != ROOT:
        raise ValueError("use a dedicated Git checkout")
    files = sorted(set(git("ls-files", "-co", "--exclude-standard", "-z").split(b"\0")) - {b""})
    manifest = hashlib.sha256()
    for raw in files:
        relative = Path(os.fsdecode(raw))
        if set(relative.parts) & {".local", ".git", "node_modules", ".env"}:
            raise ValueError("private or generated path in source manifest")
        source = ROOT / relative
        if not source.exists() and not source.is_symlink():
            continue
        if not source.is_file() or source.resolve() != source:
            raise ValueError("expected regular source file")
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, path)
        manifest.update(
            raw
            + bytes([int(bool(path.stat().st_mode & 0o111))])
            + b"\0"
            + hashlib.sha256(path.read_bytes()).digest()
        )
    return dict(
        revision=git("rev-parse", "HEAD").decode().strip(),
        dirty=bool(git("status", "--porcelain")),
        manifest_sha256=manifest.hexdigest(),
    )


def checks(
    mode: str, folder: Path, playwright: Path, image: str | None, js_tools: Path
) -> Iterator[tuple[str, list[str]]]:
    py = sys.executable
    yield (
        "types",
        [
            "mypy",
            "--strict",
            "--follow-imports=silent",
            "quality.py",
            "orchestration/storage.py",
            "benchmarks/release_report.py",
            "console/diagnostics.py",
            "console/collectors.py",
            "console/routes.py",
            "deploy/approval.py",
            "verifier/hosted.py",
            "coordinator/promotion.py",
            "console/evidence.py",
        ],
    )
    yield "browser-lint", ["node", "quality-tools/check.cjs", str(js_tools)]
    yield "lint", ["ruff", "check", "."]
    yield "format", ["ruff", "format", "--check", "."]
    yield (
        "contracts",
        [
            py,
            "-m",
            "unittest",
            "tests.test_quality",
            "tests.test_runtime",
            "tests.test_site_control",
            "tests.test_orchestration",
            "tests.test_diagnostics",
            "tests.test_catalog",
            "tests.test_promotion",
            "tests.test_hosted",
        ],
    )
    for script in sorted(folder.glob("Eden-*.command")) + [folder / "console/python.zsh"]:
        yield script.name, ["zsh", "-n", str(script)]
    yield "shellcheck", ["shellcheck", "benchmarks/check.sh"]
    yield "go-vet", ["go", "-C", "receiver", "vet", "./..."]
    yield "go-format", ["gofmt", "-l", "receiver"]
    for file in sorted(folder.rglob("*")):
        if file.suffix in (".js", ".cjs", ".mjs"):
            yield str(file.relative_to(folder)), ["node", "--check", str(file)]
    for suite in ("racks", "response", "signals", "topology", "projects"):
        yield suite, ["node", "console/" + suite + "-check.mjs"]
    if mode == "fast":
        return
    yield "native-bridge", ["swiftc", "-typecheck", "console/TouchID.swift"]
    yield "receiver-race", ["go", "-C", "receiver", "test", "-race", "-cover", "./..."]
    if image:
        yield (
            "image-upgrade",
            [
                "docker",
                "run",
                "--rm",
                "--pull=never",
                "--network=none",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=32m",
                "--entrypoint",
                "python3",
                image,
                "-c",
                IMAGE_SMOKE,
            ],
        )
    yield "example-pilot", [py, "-m", "pilot.run"]
    trials = list((folder / ".local/trials").glob("*/summary.json"))
    if len(trials) == 1:
        yield "review", [py, "-m", "pilot.review", str(trials[0].parent)]
        yield "four-role-demo", [py, "-m", "orchestration.rehearsal", "--demo"]
    for runtime in ("python3.10", "python3.12", "python3.13"):
        yield runtime, [runtime, "-m", "unittest", "discover", "-s", "tests", "-v"]
    yield "browser", [py, "benchmarks/ui_checks.py", "--playwright", str(playwright)]
    yield (
        "empty-browser",
        [
            py,
            "benchmarks/ui_checks.py",
            "--playwright",
            str(playwright),
            "--suite",
            "browser",
            "--empty-evidence",
        ],
    )
    yield "performance", ["sh", "benchmarks/check.sh", str(playwright)]


IMAGE_SMOKE = """
from coordinator.runtime import Coordinator
c = Coordinator("/tmp/eden.db")
c.db.executescript("DROP TABLE release_history; DROP TABLE cleanup_obligations; PRAGMA user_version=2;")
c.close()
c = Coordinator("/tmp/eden.db")
assert c.schema_version == 3 and c.obligations() == []
assert c.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
c.close()
c = Coordinator("/tmp/eden.db", read_only=True)
assert c.status()["admission"] == c.status()["publication"] == "disabled"
c.close()
"""


def run(name: str, command: list[str], cwd: Path) -> Record:
    start = time.monotonic()
    record: Record = {"name": name}
    print("Checking", name, file=sys.stderr, flush=True)
    try:
        job = subprocess.run(
            command, cwd=cwd, timeout=1200, capture_output=True, text=True, errors="replace"
        )
        output = job.stdout + job.stderr
        record["status"] = (
            "failed" if job.returncode or (name == "go-format" and output.strip()) else "passed"
        )
        if match := re.search(r"Ran (\d+) tests?", output):
            skips = re.search(r"skipped=(\d+)", output)
            record.update(tests=int(match[1]), skipped=int(skips[1]) if skips else 0)
            if record["skipped"]:
                record["skip_reasons"] = [
                    s.split("... skipped ", 1)[1] for s in output.splitlines() if "... skipped " in s
                ]
        if name in {"browser", "empty-browser"}:
            record["suites"] = re.findall(
                r"^Running ([a-z-]+) with synthetic records", output, re.MULTILINE
            )
            for label, key in (("FLAT", "cold_start"), ("RENDER", "graphics_resources")):
                if sample := re.search(r"^EDEN_" + label + r" (\{.*\})$", output, re.MULTILINE):
                    record[key] = json.loads(sample[1])
        if name == "receiver-race" and (match := re.search(r"coverage: ([0-9.]+)%", output)):
            record["statement_coverage_percent"] = float(match[1])
        if name == "performance":
            # Keep only timing distributions for synthetic controls. Omit runtime paths and logs.
            for match in re.finditer(r'\{\s*"lessons": 10000,\s*"settings":', job.stdout):
                record["controls"] = json.JSONDecoder().raw_decode(job.stdout, match.start())[0]
        if record["status"] == "failed":
            print(name, output[-1600:], file=sys.stderr)
    except FileNotFoundError:
        record.update(status="unavailable", tool=command[0])
    except subprocess.TimeoutExpired:
        record["status"] = "timeout"
    return dict(record, seconds=round(time.monotonic() - start, 3))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("doctor", "fast", "integration", "qualification"))
    parser.add_argument("--playwright", type=Path, default=ROOT / "pilot/node_modules/playwright")
    parser.add_argument("--require-clean", action="store_true")
    parser.add_argument(
        "--js-tools",
        type=Path,
        default=ROOT / "quality-tools",
        help="directory containing installed ESLint dependencies",
    )
    parser.add_argument("--image", help="already-built local coordinator image ID (sha256:...)")
    args = parser.parse_args()
    if args.image and not re.fullmatch("sha256:[0-9a-f]{64}", args.image):
        parser.error("--image requires a full immutable local image ID")
    report: Record = dict(
        schema="eden.quality/v1",
        mode=args.mode,
        at=int(time.time()),
        tools=inventory(),
        platform=platform.platform(),
        python=platform.python_version(),
        authority_changes=[],
        image=args.image,
        results=[],
    )
    try:
        report["tools"]["eslint"] = json.loads(
            (args.js_tools / "node_modules/eslint/package.json").read_bytes()
        )["version"]
    except (OSError, ValueError, TypeError, KeyError):
        report["tools"]["eslint"] = None
    package = args.playwright / "package.json"
    try:
        report["tools"]["playwright"] = json.loads(package.read_bytes())["version"]
    except (OSError, ValueError, TypeError, KeyError):
        report["tools"]["playwright"] = None
    if args.mode == "doctor":
        print(json.dumps(report, indent=2))
        return 0
    with tempfile.TemporaryDirectory(prefix="eden-checks-") as work:
        root = Path(work).resolve() / "source"
        root.mkdir()
        report.update(snapshot(root))
        for name, command in checks(
            args.mode, root, args.playwright.resolve(), args.image, args.js_tools.resolve()
        ):
            record = run(name, command, root)
            report["results"].append(record)
            if record["status"] != "passed":
                print(name, record["status"], file=sys.stderr)
    if args.mode in ("integration", "qualification"):
        ran = {row["name"] for row in report["results"]}
        report["not_run"] = sorted({"example-pilot", "review", "four-role-demo", "image-upgrade"} - ran)
    if args.mode == "qualification":
        report["external_review"] = {name: "unverified" for name in EXTERNAL}
        report["release_authorized"] = False
    failed = any(r["status"] != "passed" for r in report["results"])
    incomplete = args.mode == "qualification" and (
        report["not_run"] or any(row.get("skipped") for row in report["results"]) or report["dirty"]
    )
    report["passed"] = not (failed or incomplete or (args.require_clean and report["dirty"]))
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
