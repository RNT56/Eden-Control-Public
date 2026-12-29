# Evidence retention

`verifier.retention` gives the private operator a dry-run inventory and an explicit
physical removal operation. Run it on the machine that stores verifier bundles.
The coordinator retains metadata and receives no raw browser artifacts.

Each invocation handles one stage root. That directory must contain immediate
attempt directories for `offline` or `pr-head`. Pass the matching stage explicitly.
The tool reads the coordinator SQLite database with `mode=ro` and
`PRAGMA query_only=ON`. It never updates evidence rows, task state, approvals,
events or deployment records.

## Review the dry run

```sh
python3 -m verifier.retention \
  --db .local/state/eden.sqlite3 \
  --stage-root .local/evidence/offline \
  --stage offline
```

Dry run is the default. It creates no audit files and removes no files. The JSON
result lists eligible attempts, retained entries with reasons, and metadata that
needs review.

An attempt becomes eligible only when all of the following hold.

- Exactly one coordinator evidence row matches the attempt and stage.
- The row's immutable proof digest matches the sealed `index.json` bytes.
- The URI is exactly `private://STAGE/ATTEMPT` and the candidate, run, task,
  verifier, timestamps, visibility, redaction and decision match the index.
- The existing seven-day expiry has passed. The verifier defines expiry as the
  attempt's start time plus seven days.
- Historical verification at the recorded creation time reproduces the verdict
  and validates every artifact digest.
- The directory contains exactly the index and its named observation files.
  Every entry is a private, operator-owned regular file with one hard link.

Fresh proofs, unknown entries, duplicate evidence rows, unsealed attempts,
unexpected files, nested directories, missing artifacts, changed bytes, symbolic
links and hard links remain in place. Unsafe roots or database paths stop the
operation. The tool rejects symbolic links in any supplied directory ancestor.
Use the actual filesystem path when a convenience path contains a symlink.

## Apply a reviewed removal

Create an independent operator-owned audit directory with mode `0700`. Keep it
outside the stage root, and keep both evidence and audit directories unavailable
to candidate code. Apply is an operator maintenance operation. Complete observer
writes before invoking it.

```sh
python3 -m verifier.retention \
  --db .local/state/eden.sqlite3 \
  --stage-root .local/evidence/offline \
  --stage offline \
  --apply \
  --actor operator \
  --audit-root .local/retention-audit
```

The database must be a private operator-owned regular file. It remains read-only
throughout the operation. For each eligible attempt, the tool first creates and
flushes an exclusive read-only audit intent. That record includes the operator,
operation ID, proof digest and artifact inventory. It then rereads coordinator
metadata and all file digests before removal. Directory descriptors and
`O_NOFOLLOW` confine each removal to the opened attempt directory. Artifact files
are removed before the index. The final read-only audit record reports the result.

Unknown entries are never removed. Expired rejected attempts can be removed while
their coordinator refusal remains recorded. A subsequent evidence recheck fails
because its physical artifacts have expired and are unavailable.

Filesystem removal is not a transaction. An interruption can leave part of an
attempt directory after its durable intent. An ordinary failure records
`blocked-or-partial` and stops further removals. A process or host crash can leave
an intent without an outcome. Preserve these audit records and reconcile the
directory manually. Subsequent runs retain incomplete directories for review.
The tool does not automatically erase audit records or repair partial attempts.

## Thirty-day metadata review

Tasks whose `updated` timestamp is at least thirty days old generate a review
signal. Terminal tasks produce `archive-due`. Active tasks produce `review-active`.
Both explicitly set `automatic_deletion` to false. No task, event, approval,
deployment record or audit record is deleted or archived automatically.
The operator can decide archival and privacy retention using the recorded state.

## Verification

```sh
python3 -m unittest tests.test_retention -v
ruff format --check verifier/retention.py tests/test_retention.py
ruff check verifier/retention.py tests/test_retention.py
```

The regression suite performs removal only inside temporary synthetic fixtures.
It covers expiry, private access, changed proofs, unknown entries, links, stage
separation, readonly database preservation, durable failure audit and metadata
review. Development of this module performed no real evidence removal.
