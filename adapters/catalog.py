"""Off-VPS GET-only project inventory using the operator's existing gh session."""

import argparse
import base64
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from adapters.github import IntakeError, ReadOnlyGitHubClient, scope_digest


from adapters.settings import PROJECTS

ROOT = Path(__file__).resolve().parent.parent
MAX_RESPONSE = 2 << 20
EVENTS = {
    "push",
    "pull_request",
    "pull_request_target",
    "workflow_dispatch",
    "schedule",
    "workflow_call",
    "repository_dispatch",
    "merge_group",
    "release",
    "issues",
    "issue_comment",
}


class CatalogError(ValueError):
    pass


def _project(project):
    if project not in PROJECTS:
        raise CatalogError("Project is outside the operator's repository allowlist")
    return PROJECTS[project][0]


class GhTransport:
    """Fixed-origin GET requests only. No raw stderr or issue bodies enter the catalog."""

    def __init__(self, executor=subprocess.run, *, deadline=None):
        self.executor = executor
        self.deadline = deadline

    def get(self, project, suffix="", *, jq=None):
        repository = _project(project)
        endpoint = "repos/" + repository + suffix
        if (
            not isinstance(suffix, str)
            or "\n" in suffix
            or "\r" in suffix
            or not re.fullmatch(
                r"(?:|/branches/[A-Za-z0-9_%.-]+|/commits/[a-f0-9]{40}|"
                r"/issues/[1-9][0-9]*|/issues\?state=open&per_page=100|"
                r"/actions/workflows\?per_page=100|"
                r"/contents/\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml\?ref=[a-f0-9]{40})",
                suffix,
            )
        ):
            raise CatalogError("Endpoint is outside the fixed read-only inventory surface")
        command = ["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint]
        if jq is not None:
            command.extend(["--jq", jq])
        environment = dict(os.environ)
        for key in ("GH_DEBUG", "GH_FORCE_TTY"):
            environment.pop(key, None)
        environment["GH_PROMPT_DISABLED"] = "1"
        environment["GH_PAGER"] = "cat"
        timeout = 30 if self.deadline is None else min(30, self.deadline - time.monotonic())
        if timeout <= 0:
            raise CatalogError("Inventory refresh exceeded its time budget")
        try:
            result = self.executor(
                command, capture_output=True, timeout=timeout, check=False, env=environment, shell=False
            )
        except (OSError, subprocess.TimeoutExpired):
            raise CatalogError("GitHub read is unavailable or timed out") from None
        if result.returncode:
            raise CatalogError("GitHub read failed. Repository access or connectivity requires review")
        raw = result.stdout
        if not isinstance(raw, bytes) or len(raw) > MAX_RESPONSE:
            raise CatalogError("GitHub metadata exceeds the bounded response limit")
        try:
            return json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise CatalogError("GitHub returned invalid inventory metadata") from None


def _event_name(token: str) -> str:
    token = token.strip()
    if len(token) > 1 and token[0] in ("'", '"') and token[-1] == token[0]:
        token = token[1:-1]
    return token if token in EVENTS else ""


def _events(lines: list[str]) -> set[str]:
    """Only direct event keys or scalar/list names. Unsupported YAML remains unknown."""
    matches = [
        (i, m.group(1).partition("#")[0].strip())
        for i, line in enumerate(lines)
        if (m := re.fullmatch(r"""(?:on|'on'|"on") *: *(.*)""", line))
    ]
    if len(matches) != 1:
        return set()
    index, inline = matches[0]
    if inline:
        tokens = inline[1:-1].split(",") if inline.startswith("[") and inline.endswith("]") else [inline]
    else:
        tokens = []
        level = None
        sequence = None
        for line in lines[index + 1 :]:
            text = line.partition("#")[0].rstrip()
            if not text:
                continue
            if not text.startswith(" "):
                break
            indent = len(text) - len(text.lstrip(" "))
            level = level or indent
            if indent < level or "\t" in text:
                return set()
            if indent > level:
                continue
            text = text.strip()
            is_item = text.startswith("- ")
            if sequence is not None and sequence != is_item:
                return set()
            sequence = is_item
            if not is_item and ":" not in text:
                return set()
            tokens.append(text[2:] if is_item else text.partition(":")[0])
    names = {_event_name(token) for token in tokens}
    return names if "" not in names and len(names) == len(tokens) else set()


def _workflow_summary(raw):
    """Conservative event inventory, never workflow qualification or YAML evaluation."""
    if not isinstance(raw, bytes) or len(raw) > 65536:
        raise CatalogError("Workflow is unavailable or exceeds the inventory limit")
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise CatalogError("Workflow source is not UTF-8") from None
    triggers, findings = _events(lines), []
    for index, line in enumerate(lines, start=1):
        if re.search(r"\bif\s*:\s*(?:false\b|\$\{\{\s*false\s*\}\})", line, re.I):
            findings.append({"line": index, "category": "disabled-condition"})
    if triggers == {"workflow_dispatch"}:
        findings.append({"line": 1, "category": "manual-trigger-only"})
    # Keep only catalog identities from explicit cross-repository uses directives.
    uses = {
        match[1].casefold()
        for line in lines
        if (match := re.match(r"""^\s*(?:-\s*)?uses:\s*["']?([\w.-]+/[\w.-]+)(?:/[\w./-]+)?@""", line))
    }
    return {
        "dependencies": [k for k, (repo, _) in PROJECTS.items() if repo.casefold() in uses],
        "triggers": sorted(triggers),
        "trigger_inventory": "parsed" if triggers else "unknown",
        "pause_findings": findings,
    }


def local_pause_findings(project, *, siblings=None):
    local = PROJECTS[project][1]
    if local is None:
        return []
    source = (siblings or ROOT.parent) / local
    if source.is_symlink():
        return []
    candidates = [source / "AGENTS.md", source / "README.md", source / "docs/OPERATIONS.md"]
    findings = []
    expressions = {
        "documented-ci-pause": r"(?i)\b(?:CI|workflows?|checks?|iOS|builds?)\b.{0,45}\b(?:paused|disabled|suspended)\b|\b(?:paused|disabled|suspended)\s+(?:CI|workflows?|checks?|iOS|builds?)\b",
        "documented-local-only": r"(?i)local.only.{0,80}(?:checks?|builds?|runner|tests?)|(?:checks?|builds?|tests?).{0,80}local.only",
    }
    for path in candidates:
        if (
            path.parent.is_symlink()
            or path.is_symlink()
            or not path.is_file()
            or path.stat().st_size > 65536
        ):
            continue
        for number, line in enumerate(path.read_text(errors="replace").splitlines(), start=1):
            for category, expression in expressions.items():
                if category == "documented-ci-pause" and re.search(
                    r"(?i)\b(?:no|never|avoid|do not|don't|must not|without)\b.{0,100}\b(?:paused|disabled|suspended)\b",
                    line,
                ):
                    continue
                if re.search(expression, line):
                    findings.append(
                        {"path": str(path.relative_to(source)), "line": number, "category": category}
                    )
    return findings[:100]


def inventory_project(project, transport, *, siblings=None):
    repository = _project(project)
    record = {
        "repository": repository,
        "qualified": False,
        "readiness": "blocked",
        "inventory_complete": False,
        "blockers": ["project-qualification-required", "operator-scope-required"],
        "workflows": [],
        "open_issues": [],
        "pause_findings": local_pause_findings(project, siblings=siblings),
    }
    try:
        metadata = transport.get(project, jq="{id,full_name,visibility,default_branch,archived,disabled}")
        if (
            not isinstance(metadata, dict)
            or type(metadata.get("id")) is not int
            or metadata.get("full_name", "").casefold() != repository.casefold()
            or metadata.get("visibility") not in ("public", "private", "internal")
            or not isinstance(metadata.get("default_branch"), str)
            or not re.fullmatch(r"[A-Za-z0-9_./-]{1,100}", metadata["default_branch"])
        ):
            raise CatalogError("Repository identity is unavailable or changed")
        record.update(
            repository=metadata["full_name"],
            repository_id=metadata["id"],
            visibility=metadata["visibility"],
            default_branch=metadata["default_branch"],
            archived=metadata.get("archived") is True,
            disabled=metadata.get("disabled") is True,
        )
        from urllib.parse import quote

        branch = transport.get(
            project,
            "/branches/" + quote(metadata["default_branch"], safe=""),
            jq="{name,protected,commit:{sha:.commit.sha}}",
        )
        sha = branch.get("commit", {}).get("sha")
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha):
            raise CatalogError("Default branch revision is unavailable")
        record.update(head_sha=sha, branch_protected=branch.get("protected") is True)
        if not record["branch_protected"]:
            record["blockers"].append("branch-protection-unconfirmed")
        workflows = transport.get(
            project,
            "/actions/workflows?per_page=100",
            jq="{total_count,workflows:[.workflows[]|{id,name,path,state}]}",
        )
        if (
            not isinstance(workflows, dict)
            or type(workflows.get("total_count")) is not int
            or workflows["total_count"] > 100
            or not isinstance(workflows.get("workflows"), list)
            or len(workflows["workflows"]) != workflows["total_count"]
        ):
            raise CatalogError("Workflow inventory is incomplete")
        for workflow in workflows["workflows"]:
            path = workflow.get("path")
            if (
                type(workflow.get("id")) is not int
                or not isinstance(workflow.get("name"), str)
                or not isinstance(path, str)
                or not isinstance(workflow.get("state"), str)
            ):
                record["blockers"].append("workflow-metadata-requires-review")
                continue
            item = {key: workflow[key] for key in ("id", "name", "path", "state")}
            if not re.fullmatch(r"\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml", path):
                item.update(triggers=[], trigger_inventory="unknown")
                record["workflows"].append(item)
                record["blockers"].append("workflow-metadata-requires-review")
                continue
            if workflow["state"] != "active":
                record["pause_findings"].append(
                    {"path": path, "line": 1, "category": "provider-workflow-disabled"}
                )
            try:
                content = transport.get(
                    project, "/contents/" + path + "?ref=" + sha, jq="{encoding,content,size}"
                )
                if content.get("encoding") != "base64" or not 1 <= content.get("size", 0) <= 65536:
                    raise CatalogError("Workflow source is unavailable")
                raw = base64.b64decode(content["content"], validate=False)
                summary = _workflow_summary(raw)
                item.update(triggers=summary["triggers"], trigger_inventory=summary["trigger_inventory"])
                item["dependencies"] = [key for key in summary["dependencies"] if key != project]
                record["pause_findings"].extend(
                    {"path": path, **finding} for finding in summary["pause_findings"]
                )
                if summary["trigger_inventory"] == "unknown":
                    record["blockers"].append("workflow-trigger-review-required")
            except (CatalogError, ValueError, TypeError, KeyError):
                item.update(triggers=[], trigger_inventory="unavailable")
                record["blockers"].append("workflow-source-unavailable")
            record["workflows"].append(item)
        issues = transport.get(
            project,
            "/issues?state=open&per_page=100",
            jq='[.[]|{number,labels:[.labels[].name],is_pull:has("pull_request") }]',
        )
        if not isinstance(issues, list) or len(issues) >= 100:
            raise CatalogError("Open issue inventory is incomplete")
        for issue in issues:
            if (
                not isinstance(issue, dict)
                or type(issue.get("number")) is not int
                or not isinstance(issue.get("labels"), list)
                or any(not isinstance(label, str) for label in issue["labels"])
            ):
                raise CatalogError("Open issue identity is malformed")
            if issue.get("is_pull") is False:
                record["open_issues"].append({"number": issue["number"], "labels": issue["labels"]})
        record["inventory_complete"] = True
        if record["archived"] or record["disabled"]:
            record["blockers"].append("repository-disabled-or-archived")
        if not record["workflows"]:
            record["blockers"].append("hosted-checks-unavailable")
    except (CatalogError, ValueError, KeyError, TypeError, AttributeError):
        record["blockers"].append("github-metadata-unavailable-or-incomplete")
    if record["pause_findings"]:
        record["blockers"].append("recorded-pauses-require-project-review")
    record["blockers"] = sorted(set(record["blockers"]))
    return record


def collect_catalog(transport=None, *, projects=None, siblings=None, now=None):
    transport = transport or GhTransport()
    selected = list(PROJECTS if projects is None else projects)
    if len(selected) != len(set(selected)) or not selected:
        raise CatalogError("Select distinct allowlisted projects")
    for project in selected:
        _project(project)
    return {
        "schema": "eden.catalog/v1",
        "generated_at": int(time.time()) if now is None else now,
        "provider": "github-readonly-gh",
        "qualified": False,
        "projects": {
            project: inventory_project(project, transport, siblings=siblings) for project in selected
        },
    }


def write_catalog(catalog, output=None, *, root=ROOT, unchanged=None):
    local = root / ".local"
    if local.is_symlink():
        raise CatalogError("Private catalog directory must not be a symlink")
    local.mkdir(mode=0o700, exist_ok=True)
    output = Path(output) if output is not None else local / "catalog.json"
    if not output.is_absolute():
        output = root / output
    if output.parent.resolve() != local.resolve() or output.is_symlink():
        raise CatalogError("Catalog cache must be a direct private .local file")
    raw = json.dumps(catalog, indent=2, sort_keys=True).encode()
    if len(raw) > MAX_RESPONSE:
        raise CatalogError("Catalog exceeds the private cache size limit")
    descriptor, temporary = tempfile.mkstemp(prefix=".catalog-", dir=local)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, 0o600)
        # Coordinate the CLI and the background updater. Never overwrite a
        # newer operator-selected set with the result of an older refresh.
        with os.fdopen(
            os.open(local / ".catalog.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+"
        ) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if unchanged is not None and not unchanged():
                raise CatalogError("Catalog changed during collection")
            os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return output


class GhIssueClient(ReadOnlyGitHubClient):
    def __init__(self, project, repository_id, transport):
        self.project, self.repository = project, _project(project)
        self.repository_id, self.base_branch, self.transport = repository_id, "main", transport

    def _get(self, suffix):
        # Snapshot issue bodies stay in memory and the private operator file.
        filters = {
            "": "{id,full_name}",
            "issue": "{number,title,body,state,pull_request,updated_at,html_url}",
        }
        jq = filters[""] if suffix == "" else filters["issue"] if suffix.startswith("/issues/") else None
        return self.transport.get(self.project, suffix, jq=jq)


def prepare_issue(project, number, policy, output, transport=None):
    repository = _project(project)
    if (
        repository != policy.get("repository")
        or number not in policy.get("issues", [])
        or type(policy.get("repository_id")) is not int
    ):
        raise CatalogError("Operator policy must select the exact project, repository ID and issue")
    client = GhIssueClient(project, policy["repository_id"], transport or GhTransport())
    client.base_branch = policy.get("base_branch", policy.get("base", "main"))
    snapshot = client.snapshot_issue(number, policy["base_sha"])
    reviewed_digest = scope_digest(snapshot, policy)
    output = Path(output)
    descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w") as file:
        json.dump(snapshot, file, indent=2)
    return {
        "snapshot": str(output),
        "scope_digest": reviewed_digest,
        "status": "operator-review-required",
        "admitted": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Operator-only GET-only GitHub project inventory")
    commands = parser.add_subparsers(dest="action", required=True)
    refresh = commands.add_parser("refresh")
    refresh.add_argument("--projects", nargs="+", choices=sorted(PROJECTS))
    refresh.add_argument("--output", type=Path, default=ROOT / ".local/catalog.json")
    issue = commands.add_parser("issue")
    issue.add_argument("--project", required=True, choices=sorted(PROJECTS))
    issue.add_argument("--issue", required=True, type=int)
    issue.add_argument("--policy", required=True, type=Path)
    issue.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "refresh":
            catalog = collect_catalog(projects=args.projects)
            output = write_catalog(catalog, args.output)
            print(
                json.dumps(
                    {
                        "catalog": str(output),
                        "projects": len(catalog["projects"]),
                        "inventory_complete": sum(
                            item["inventory_complete"] for item in catalog["projects"].values()
                        ),
                        "qualified": False,
                    }
                )
            )
        else:
            policy = json.loads(args.policy.read_text())
            print(json.dumps(prepare_issue(args.project, args.issue, policy, args.output)))
        return 0
    except (CatalogError, IntakeError, OSError, ValueError, KeyError):
        parser.exit(
            2, "Read-only catalog operation failed. Review access, policy and the private cache path.\n"
        )


if __name__ == "__main__":
    raise SystemExit(main())
