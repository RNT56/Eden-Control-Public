# Worker execution

`worker.runner` provides the protected command registry, a disposable source
archive, bounded trusted fixture execution and the contract for a disposable VM
adapter. The [external connector](worker-connection.md) is implemented. A fresh checkout includes no independently approved VM qualification record. Untrusted candidate
execution therefore raises `IsolationUnavailable` before starting a process.

A registry uses `eden.commands/v1`, a reviewed version, and symbolic profile IDs.
Each profile fixes the complete argument array, absolute executable path, SHA256
of that executable, declared tool version, working directory, environment, timeout,
output budget, network policy and capabilities. `CommandRegistry.load(path,
expected_digest)` verifies the entire registry against an externally approved
digest. Obtain that digest from protected operator configuration. Task text may
select an already authorized profile but cannot provide arguments, environment
values or a new registry digest. Shell executables and environment dispatchers are
rejected. All subprocesses use `shell=False`.

The operator can use `run_profile(registry, profile_id, workspace,
trusted_fixture=True)` for reviewed synthetic fixtures. This explicitly permits
local execution and requires the profile network value `trusted-fixture` with no
external capabilities. Local mode does not enforce network isolation or isolate
the host filesystem. It must never execute candidate scripts, install candidate
dependencies, or be described as a sandbox. Profiles requesting denied or
allowlisted networking need a VM implementation. Environment inheritance is
disabled. The child receives a fresh temporary home and temporary directory,
fixed system path and a narrow allowlist of reviewed locale/runtime values.

The fixture executor captures a bounded combined output stream, records its
digest and exit status, and enforces the smaller of profile timeout and remaining
attempt budget. Cancellation is a `threading.Event`. Every command starts in its
own process group. Exit, timeout, cancellation and output exhaustion all trigger
termination of that group, including descendants left after the parent exits.
A denied signal or an unconfirmed remaining group produces failed cleanup and
prevents a passing result. Host sandboxes can deny signalling, so run cancellation
rehearsals where process-group control is actually available.

`DisposableWorkspace.from_git(repository, base, root=...)` requires a complete
40-character approved Git revision. It uses `git archive` with hooks and fsmonitor
disabled, copies files without Git metadata, and refuses links, special files and
archive traversal. Its context manager removes the temporary tree and retains a
cleanup confirmation. This is a deterministic file snapshot. A qualified VM must
provide the process boundary for untrusted code.

`run_isolated` requires a protected operator-provided `DisposableVMBackend` with
qualification evidence, disposable guest ownership, enforced resource limits,
network policy, no shared host mounts, no forwarded agents and no production
routes. The backend receives the fixed profile and protected registry digest. Its
teardown runs even after execution raises. A missing adapter, an unsupported
capability, mismatched result identity or any remaining resource blocks success.
The backend must independently implement the guest timeout, cancellation,
credential isolation, restricted egress, artifact collection and teardown checks.
These requirements apply to any backend, including the implemented external
connector. Installing the connector does not qualify its host or guest image.

Run the focused checks with `python3 -m unittest discover -s tests -p
test_worker.py -v`. The suite checks environment scrubbing, literal arguments,
registry tampering, network and capability denial, working directory escape,
nonzero exit, bounded output, actual timeout and cancellation, unique run IDs,
archive cleanup and VM teardown on an execution error. The fixture credentials and
repositories are synthetic.
