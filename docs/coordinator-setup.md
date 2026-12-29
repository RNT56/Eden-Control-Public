# Optional observer integration

The local console and offline demo run independently of a remote coordinator. The observer is an optional Linux integration for operators who have reviewed the supplied [Compose recipe](../deploy/compose.yaml) and established their own recovery procedure.

Observation requires an explicit `state/observer-profile.json` file beside the observer state. The file must belong to the account running the observer and have mode `0600`. No profile is supplied. Missing or invalid configuration prevents baseline capture, service inspection and observation before any external command runs.

The profile contains exactly four fields.

| Field | Required contents |
|---|---|
| `compose_project` | The explicitly selected Compose project name. The coordinator container and state volume names derive from this project and the shipped service and volume keys. |
| `label` | An operator-selected display name containing up to 80 characters. |
| `configuration_files` | A nonempty map of check identifiers to objects containing `path` and `label`. |
| `service_checks` | A map of at least two check identifiers to objects containing distinct `unit` values and a `label`. Include backup and independent restore verification. |

Use your reviewed backup and independent restore verification service units as project checks. The observer queries each configured unit with `systemctl show`. A successful exit with a recorded completion timestamp passes. Failed executions fail. Missing units, unavailable commands and absent completion timestamps remain unknown. The observer never starts these units or assumes that a particular database or backup product is installed.

Configuration checks accept absolute local paths to regular files, up to 1 MiB each. Files must belong to the observer account or root and cannot be writable by other users. Symbolic links and relative paths are rejected. The observer records file digests and the profile digest in the host baseline. Review every selected path and unit before freezing that baseline. A profile change produces a different fingerprint and requires renewed review.

The observer inspects the selected coordinator and peer health metadata. The public reference recipe limits the service to half a CPU, 256 MiB of memory without additional swap and 64 processes. Preflight reserves 512 MiB for the service and host overhead before checking available memory. The observation window still requires 577 five-minute samples across 48 hours. Missing evidence, failed checks and interrupted observation cannot establish readiness. A complete window requires human review and does not authorize live workloads or publication.

Configure remote account and dashboard access separately using [connection settings](connections.md). Docker daemon access carries host privileges. Restrict observer and administrator access according to the permissions required in your installation. Keep credentials and state files outside the source checkout. Verify an independent recovery route before running an observer.

## Measuring concurrent workloads

Before sampling, review the actual jobs that must run together on your installation. Keep your measurements and both JSON inputs outside source control, readable only by the operator.

1. Prepare a definition with `schema` set to `eden.capacity-workloads/v1`, your authenticated `actor`, the Unix review time in seconds in `reviewed_at` and a `workloads` list. Use 3–32 distinct lowercase names beginning with a letter, up to 63 letters, digits or hyphens each.
2. Run `python3 -m deploy.measure sample --help` for collection options. Sample the target filesystem throughout the overlap. Keep the original samples.
3. Record the observed intervals in an `eden.workload-windows/v1` object. Use the same `actor` and a `recorded_at` time following collection. Map every reviewed name under `workloads` to its `start` and `end` times in Unix seconds and the `evidence_sha256` of the supporting evidence. The common overlap must span at least two intervals and contain at least three observations.
4. Run `python3 -m deploy.measure summarize --definition "$DEFINITION" --samples "$SAMPLES" --windows "$WINDOWS" --operator "$OPERATOR"` with the paths and actor you reviewed. Compare the returned names, digests and `peak_disk_increment_bytes` with your evidence before using `peak_overlap` in preflight. Existing installations must repeat this step with a reviewed definition.

## Updating an existing installation

This version uses the provider-independent ID `coordinator` and stores its private receipts under `.local/coordinator/`. An upgrade does not automatically adopt an older provider directory, SSH login, resource profile or observation history. Stop existing writers and back up your deployment and state first. Verify the destination, account, resource limits and monitoring checks independently before enrollment. Establish a fresh baseline and collect the full observation window. Keep earlier records private.
