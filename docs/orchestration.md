# Supervised local missions

The `orchestration` package turns an operator's objective into four proposed stages
in a fixed order. The architect proposes the design and acceptance criteria. The
implementer prepares the candidate. The reviewer records an independent review.
The verifier collects evidence using protected test profiles.

Each stage requires an individual operator approval tied to its exact scope,
budget, mission expiry and accepted repository lessons. A mission creates no
GitHub task, worker job, model request, branch, PR or deployment. Its records live
in the project's private `.local/orchestration.sqlite3` database. The existing
coordinator admission policy and technical acceptance gates remain authoritative.

## Local storage upgrade

Stop old console processes and take a consistent SQLite backup first. The first
successful write converts the single legacy state document to SQLite user version
2 inside the same writer transaction. The header holds controls and dependencies.
Ordered rows hold lessons and missions with their stages. The migration compares
canonical state before committing. Event digests continue to cover the full
logical document. Pause and resume hash the ordered records without decoding
and rewriting every lesson. Other commands still construct the full write view.

Within a writer transaction the first pause or resume installs three history
invalidation triggers on the v2 records table. Insert, update and delete clear
the history token in that transaction, even for another process. A process
retains at most one immutable history of up to 8 MiB. Reuse requires the exact
database token. Reuse of the previous digest additionally requires an identical
canonical header. Each new digest covers the entire document. Cold starts,
changed history and oversized histories require a fresh ordered read. Reverse
conversion removes the triggers and token. No journal or durability setting
changes.

Read-only views understand both versions. Never open the upgraded file with an
old writer. To test a reverse conversion, use an isolated copy with writers
stopped. Run `BEGIN IMMEDIATE`, call `orchestration.storage.migrate(db, legacy=True)`
and commit only after comparing the snapshots. Keep the upgraded original until
event hashes, approvals and external effects have been reconciled. This procedure
applies only to local missions. The coordinator uses a separate schema.

## Python API

```python
from orchestration import snapshot, act

view = snapshot(project_root)
result = act(project_root, {
    "action": "create-mission",
    "actor": authenticated_operator,
    "repository": "example/sample-web",
    "objective": "Prove the sample message matches",
})
```

`snapshot(root)` reads state without creating a database or modifying files. It
returns missions, stage scopes and budgets, effective statuses, controls,
repository lessons, the latest hundred audit events and capability information.

`act(root, payload)` returns `ok`, `status`, `result` and a refreshed `snapshot`
when successful. A blocked request returns `ok` false, `status` blocked and an
`error`. The caller should inject its authenticated operator identity as `actor`.
An actor field supplied by issue content or an unauthenticated browser is not an
identity check. The package is intended for the trusted private operator process.

The required payload key is `action`. All mutations require `actor`. Read-only
`dry-run` requests need no actor. The following actions are supported.

| Action | Required fields in addition to action and actor |
| --- | --- |
| `create-mission` | `repository`, `objective` |
| `approve-stage` | `mission_id`, `role`, `expected_version`, `approval_digest` |
| `set-budget` | `mission_id`, `role`, `expected_version`, `budget` |
| `set-scope` | `mission_id`, `role`, `expected_version`, `scope` |
| `start-stage` | `mission_id`, `role`, `expected_version` |
| `record-stage` | `mission_id`, `role`, `expected_version`, `outcome`, `summary`, `usage` |
| `pause` | `repository`, `role` |
| `resume` | `repository`, `role`, `controls_version` |
| `emergency-stop` | `reason` |
| `reset-emergency-stop` | `reason`, `controls_version` |
| `dry-run` | `mission_id`, `role` |
| `propose-lesson` | `repository`, `kind`, `text` |
| `review-lesson` | `lesson_id`, `decision` |

Roles are exactly `architect`, `implementer`, `reviewer` and `verifier`.
Pause and resume accept `*` for the repository or role. Each pause entry affects
only its named scope. A scoped resume removes the matching pause entry. Global
pauses continue to apply until resumed explicitly. Emergency stop revokes all
outstanding stage approvals. Resetting that stop leaves those stages proposed,
so each needs a new approval before starting.

`expected_version` is the current mission version from a snapshot. An approval
must also present the current stage `approval_digest`. Scope, budget or accepted
lesson changes invalidate outstanding approvals. Stale versions are rejected
within a transaction. The state transition and append-only audit event commit
together. Approval audit events retain the approved scope, budget and digest.

## Budgets, expiry and stage reports

Every role has an explicit budget with these defaults.

```json
{
  "max_cost_cents": 0,
  "max_seconds": 900,
  "max_actions": 1,
  "max_tokens": 0
}
```

An optional `budgets` object on `create-mission` maps individual roles to complete
budget objects. `set-budget` requires all four fields. Paid work has a zero default
budget. The local package performs no paid work and cannot enforce limits in an
external provider. A future executor must enforce the approved limits at its own
resource boundary before receiving any authority.

Mission expiry defaults to twenty-four hours. `expires_at` can set an absolute
Unix timestamp within the next seven days. Stage approval expires at the earlier
of mission expiry and approval time plus the stage's `max_seconds`. Approval of a
future stage is allowed, and its effective status remains `waiting` until all
earlier stages have completed. An expired stage cannot start or record a completed
outcome. Pauses and emergency stop also prevent starting and completion.

`start-stage` records operator bookkeeping only. It launches no process.
`record-stage` accepts `completed` or `failed`, a summary, optional `evidence`
containing up to sixteen SHA-256 references, and a complete usage object.

```json
{
  "cost_cents": 0,
  "seconds": 120,
  "actions": 1,
  "tokens": 0
}
```

Completed reports must stay within all approved limits. A failed report can
preserve an overrun. Reports are labelled `operator-reported`. Evidence references
are metadata and are not independently validated by this package. Completing all
four stages grants no technical acceptance, merge or deployment authority. Those
decisions still require the coordinator's independently checked receipts and
human release decision.

## Action previews and workers

`dry-run` reports scope, effective status, local data impact, permissions, a zero
local execution cost, the approved role cost ceiling, recovery controls and
external worker prerequisites. It writes no files and grants no permissions.

The worker capability record identifies an offline-capable integration with
unqualified external execution. Candidate work requires a separately reviewed
command profile, trusted evidence collector and independently qualified disposable
VM supervisor. The local planner has no SSH, provider, production or repository
write credentials, and does not dispatch the worker connector. This keeps local
mission approval distinct from permission to execute candidate code.

## Reviewed repository memory

When all four stages of a mission finish successfully, Eden records one pending memory proposal in the same transaction as the final stage. It includes excerpts of the objective, reviewer and verifier reports, the mission ID and any recorded evidence references. Review the underlying mission before accepting the proposal. Operator reports and evidence references alone cannot establish that a check passed independently. Existing completed missions are left unchanged.

Lessons are proposed separately for each repository. `kind` is `memory` or
`policy`, and proposals begin `pending`. A human review accepts or rejects a
proposal exactly once. Only accepted lessons appear in a mission's
`reviewed_lessons` and approval digest. Acceptance invalidates outstanding stage
approvals for that repository.

A policy lesson is reviewed planning guidance. It does not edit protected policy
files, grant capabilities, expand a task scope or change coordinator admission.
The operator must review and implement any executable policy change through the
existing policy workflow.

## Verification

```sh
python3 -m unittest tests.test_orchestration -v
ruff format --check orchestration tests/test_orchestration.py
ruff check orchestration tests/test_orchestration.py
```

The tests use temporary local fixtures and a controlled clock. They cover separate
approvals, sequencing, stale versions, expiry, budget violations, scoped pauses,
emergency-stop revocation, reviewed repository lessons, append-only approval audit
and non-executing action previews. No external actions or live worker runs occur.
