"""Read-only GitHub intake and reconciliation. No publication credentials live here."""

import hashlib
import json
import argparse
import os
import re
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener


class IntakeError(ValueError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        raise IntakeError("GitHub redirects are disabled")


def canonical_digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise IntakeError("A full lower-case commit SHA is required")
    return value


def _scope(snapshot, policy):
    repository, issue = snapshot.get("repository", {}), snapshot.get("issue", {})
    if repository.get("id") != policy.get("repository_id") or repository.get("full_name") != policy.get(
        "repository"
    ):
        raise IntakeError("Repository is outside the approved policy")
    number = issue.get("number")
    if type(number) is not int or number < 1 or number not in policy.get("issues", []):
        raise IntakeError("Issue has not been selected by the operator")
    if issue.get("pull_request") or issue.get("state") != "open":
        raise IntakeError("Intake requires an open issue")
    if snapshot.get("base_sha") != _sha(policy.get("base_sha")):
        raise IntakeError("Base revision differs from approved policy")
    for key in ("title", "body"):
        if not isinstance(issue.get(key), str) or len(issue[key].encode()) > 65536:
            raise IntakeError("Issue text is missing or exceeds the size limit")
    if not isinstance(policy.get("version"), str) or not policy["version"]:
        raise IntakeError("Policy version is required")
    return {
        "repository_id": repository["id"],
        "repository": repository["full_name"],
        "issue": number,
        "title": issue["title"],
        "body": issue["body"],
        "base_sha": snapshot["base_sha"],
        "policy": policy["version"],
        "policy_digest": canonical_digest(policy),
        "acceptance": policy.get("acceptance", []),
        "allowed_paths": policy.get("allowed_paths", []),
        "test_profiles": policy.get("test_profiles", []),
    }


def scope_digest(snapshot, policy):
    """Display this digest with the PRIVATE snapshot for explicit operator review."""
    return canonical_digest(_scope(snapshot, policy))


def validate_snapshot(snapshot, policy, *, approved_scope_digest, actor):
    """Return metadata only. Approval must arrive from the authenticated operator path."""
    scope = _scope(snapshot, policy)
    digest = canonical_digest(scope)
    if actor not in policy.get("authorized_actors", []):
        raise IntakeError("Actor is not authorized by project policy")
    if approved_scope_digest != digest:
        raise IntakeError("Scope approval is absent or stale")
    return {
        "repository_id": scope["repository_id"],
        "repository": scope["repository"],
        "issue": scope["issue"],
        "base_sha": scope["base_sha"],
        "policy": scope["policy"],
        "scope_digest": digest,
        "approved_actor": actor,
        "policy_digest": scope["policy_digest"],
        "operation_key": canonical_digest(
            {"repository": scope["repository_id"], "issue": scope["issue"], "scope": digest}
        ),
    }


class ReadOnlyGitHubClient:
    """Use only off-VPS with a short-lived, repository-scoped read token.

    Transport deliberately exposes only fixed GET operations. Token permission and
    expiration validation belongs to the credential broker, outside this client.
    """

    def __init__(self, token, repository, repository_id, *, base_branch="main", opener=None):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise IntakeError("Invalid repository name")
        if (
            type(repository_id) is not int
            or repository_id < 1
            or not isinstance(token, str)
            or not token
            or "\n" in token
            or "\r" in token
        ):
            raise IntakeError("Repository ID and scoped read token are required")
        self._token, self.repository, self.repository_id = token, repository, repository_id
        self._opener = opener or build_opener(_NoRedirect()).open
        if not re.fullmatch(r"[A-Za-z0-9_./-]{1,100}", base_branch):
            raise IntakeError("Invalid protected base branch")
        self.base_branch = base_branch

    def _get(self, suffix):
        url = "https://api.github.com/repos/" + self.repository + suffix
        request = Request(
            url,
            method="GET",
            headers={
                "Authorization": "Bearer " + self._token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "Eden-Control-readonly",
            },
        )
        try:
            with self._opener(request, timeout=20) as response:
                # Never forward credentials through a redirect to another origin.
                if response.geturl() != url:
                    raise IntakeError("Unexpected GitHub redirect")
                raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    raise IntakeError("GitHub response exceeds the size limit")
                return json.loads(raw)
        except HTTPError as exc:
            raise IntakeError("GitHub read failed with HTTP " + str(exc.code)) from None

    def snapshot_issue(self, issue, base_sha):
        if type(issue) is not int or issue < 1:
            raise IntakeError("Invalid issue number")
        _sha(base_sha)
        repository = self._get("")
        if repository.get("id") != self.repository_id or repository.get("full_name") != self.repository:
            raise IntakeError("GitHub repository identity changed")
        commit = self._get("/commits/" + base_sha)
        if commit.get("sha") != base_sha:
            raise IntakeError("GitHub base revision mismatch")
        base = self._get("/branches/" + quote(self.base_branch, safe=""))
        if base.get("commit", {}).get("sha") != base_sha:
            raise IntakeError("Protected base advanced. Refresh and reapprove scope")
        snapshot = self._get("/issues/" + str(issue))
        if snapshot.get("number") != issue:
            raise IntakeError("GitHub issue identity mismatch")
        snapshot["body"] = snapshot.get("body") or ""
        return {
            "repository": {"id": self.repository_id, "full_name": self.repository},
            "issue": snapshot,
            "base_sha": base_sha,
        }

    def reconcile(self, branch, expected_sha, operation_key, *, base_sha):
        """Observe an uncertain manual push. Never retry a publication."""
        _sha(expected_sha)
        _sha(base_sha)
        if not re.fullmatch(r"eden/[A-Za-z0-9_-]{1,100}", branch):
            raise IntakeError("Expected an operator-selected Eden branch")
        if not re.fullmatch(r"[0-9a-f]{64}", operation_key):
            raise IntakeError("Invalid operation key")
        current_base = self._get("/branches/" + quote(self.base_branch, safe=""))
        if current_base.get("commit", {}).get("sha") != base_sha:
            return {
                "status": "reconcile-required",
                "reason": "protected-base-advanced",
                "operation_key": operation_key,
            }
        ref = self._get("/git/ref/heads/" + quote(branch, safe=""))
        actual = ref.get("object", {}).get("sha")
        if actual != expected_sha:
            return {
                "status": "reconcile-required",
                "reason": "branch-head-mismatch",
                "operation_key": operation_key,
            }
        owner = self.repository.split("/")[0]
        prs = self._get("/pulls?state=all&head=" + quote(owner + ":" + branch, safe="") + "&per_page=100")
        matching = [
            pr
            for pr in prs
            if pr.get("head", {}).get("sha") == expected_sha
            and pr.get("head", {}).get("ref") == branch
            and pr.get("head", {}).get("repo", {}).get("id") == self.repository_id
            and pr.get("base", {}).get("repo", {}).get("id") == self.repository_id
        ]
        if (
            len(prs) >= 100
            or len(matching) != 1
            or not matching[0].get("draft")
            or matching[0].get("state") != "open"
            or matching[0].get("base", {}).get("ref") != self.base_branch
            or matching[0].get("base", {}).get("sha") != base_sha
        ):
            return {
                "status": "reconcile-required",
                "reason": "draft-pr-ambiguous-or-absent",
                "operation_key": operation_key,
            }
        checks = self._get("/commits/" + expected_sha + "/check-runs?per_page=100")
        runs = checks.get("check_runs", [])
        if checks.get("total_count", 0) > 100 or any(
            run.get("head_sha") != expected_sha
            or type(run.get("id")) is not int
            or not isinstance(run.get("name"), str)
            or not run["name"]
            or type(run.get("app", {}).get("id")) is not int
            for run in runs
        ):
            raise IntakeError("Incomplete or mismatched check identities")
        return {
            "status": "observed",
            "operation_key": operation_key,
            "head_sha": expected_sha,
            "pr": matching[0]["number"],
            "base_sha": base_sha,
            "checks": [
                {
                    "id": run["id"],
                    "name": run["name"],
                    "head_sha": run["head_sha"],
                    "app_id": run.get("app", {}).get("id"),
                    "status": run.get("status"),
                    "conclusion": run.get("conclusion"),
                }
                for run in runs
            ],
            "verification": "required",
        }


def build_draft_packet(metadata, verdict, *, release_owner, rollback_owner):
    """Build only from allowlisted public identifiers. Private issue text is excluded."""
    for value in (metadata.get("base_sha"), metadata.get("candidate")):
        _sha(value)
    if verdict.get("candidate") != metadata["candidate"] or verdict.get("decision") != "accept":
        raise IntakeError("Draft packet requires a candidate-specific accepted verdict")
    if verdict.get("cleanup") != "confirmed":
        raise IntakeError("Cleanup evidence is required")
    for actor in (release_owner, rollback_owner):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", actor):
            raise IntakeError("Use a public actor handle")
    digest = metadata.get("proof_digest", "")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise IntakeError("Proof digest is required")
    return (
        "Candidate verified in a synthetic environment. Human review is required before merge.\n\n"
        f"Base `{metadata['base_sha']}`\n\nCandidate `{metadata['candidate']}`\n\n"
        f"Private proof digest `{digest}`\n\n"
        "Technical verdict accepted. Cleanup confirmed. Private evidence must be inspected by the reviewer.\n\n"
        "Legal review status and release authorization remain operator decisions.\n\n"
        f"Release owner @{release_owner}. Rollback owner @{rollback_owner}.\n"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Operator-only read-only GitHub intake. Run off-VPS.")
    parser.add_argument("--policy", required=True, type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    snapshot_cmd = sub.add_parser("snapshot")
    snapshot_cmd.add_argument("--issue", required=True, type=int)
    snapshot_cmd.add_argument("--output", required=True, type=Path)
    digest_cmd = sub.add_parser("digest")
    digest_cmd.add_argument("--snapshot", required=True, type=Path)
    admit_cmd = sub.add_parser("admit")
    admit_cmd.add_argument("--snapshot", required=True, type=Path)
    admit_cmd.add_argument("--approved-scope-digest", required=True)
    admit_cmd.add_argument("--actor", required=True)
    reconcile_cmd = sub.add_parser("reconcile")
    reconcile_cmd.add_argument("--branch", required=True)
    reconcile_cmd.add_argument("--head", required=True)
    reconcile_cmd.add_argument("--operation-key", required=True)
    args = parser.parse_args(argv)
    try:
        policy = json.loads(args.policy.read_text())
        if args.action in ("digest", "admit"):
            snapshot = json.loads(args.snapshot.read_text())
            result = (
                {"scope_digest": scope_digest(snapshot, policy)}
                if args.action == "digest"
                else validate_snapshot(
                    snapshot, policy, approved_scope_digest=args.approved_scope_digest, actor=args.actor
                )
            )
        else:
            client = ReadOnlyGitHubClient(
                os.environ.get("EDEN_GITHUB_READ_TOKEN"),
                policy["repository"],
                policy["repository_id"],
                base_branch=policy.get("base_branch", "main"),
            )
            if args.action == "snapshot":
                if args.issue not in policy["issues"]:
                    raise IntakeError("Issue has not been selected by the operator")
                snapshot = client.snapshot_issue(args.issue, policy["base_sha"])
                descriptor = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(descriptor, "w") as output:
                    json.dump(snapshot, output, indent=2)
                result = {"snapshot": str(args.output), "scope_digest": scope_digest(snapshot, policy)}
            else:
                result = client.reconcile(
                    args.branch, args.head, args.operation_key, base_sha=policy["base_sha"]
                )
        print(json.dumps(result, sort_keys=True))
        return 0
    except (IntakeError, OSError, ValueError, KeyError):
        parser.exit(2, "Read-only intake failed. Check policy, input and connectivity.\n")


if __name__ == "__main__":
    raise SystemExit(main())
