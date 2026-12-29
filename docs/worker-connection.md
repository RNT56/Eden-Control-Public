# External worker connection

The connector, external Linux supervisor and standalone guest harness are
implemented. A fresh checkout contains no qualified external VM installation.
Provision and qualify a dedicated worker for your environment before use.
The local rehearsal runs a trusted synthetic fixture and emits
an explicitly incomplete qualification record. It cannot authorize candidate
execution.

`worker.connection.capabilities()` reads no configuration and contacts no host.
It reports the installed connector, missing external qualification and disabled
automatic dispatch. The local control plane can display that result while
keeping each architecture, implementation, review and verification action under
its own scope, budget, expiry and operator approval.

## Execution path

The operator supplies a protected connection file and its independently approved
SHA-256. `ConnectionSpec.load(path, expected_digest)` verifies that file, the
dedicated SSH executable and host-key file, the private identity permissions,
the external qualification record and all referenced evidence. Loading and
inspecting configuration do not initiate an SSH connection.

The supported transport connects as the reserved `eden-worker` user on a
sanctioned dedicated external Linux host. It uses a separate exact-host
Ed25519 host-key pin, strict host-key checking, an explicitly selected private
identity, public-key authentication and a fixed remote supervisor command.
SSH configuration inheritance, agent forwarding, interactive authentication,
PTYs, local commands and port forwarding are disabled. The coordinator receives
none of these credentials.

`RemoteVMBackend(spec, binding, source_digest=approved_export_digest)` implements the backend consumed by
`worker.run_isolated`. The binding contains project, task, attempt, run, base,
candidate and policy digest. Attempts and runs use separate 32-character opaque
identifiers. The connector sends the exact protected profile and a deterministic
source archive over standard input as bounded JSON. Source export rejects links,
Git and common credential directories, actual environment files and private-key
markers. The caller must export a clean, exclusive tree at the approved candidate
and confirm synthetic data classification before dispatch.
The approved source digest must come from the trusted export of that exact Git
candidate, independently of the worker. A changed export blocks dispatch.

The external supervisor also pins its configuration, implementation, Python,
libvirt tools, command registry, prepared guest image and guest harness. It
rechecks the requested profile, image, limits and attempt identity. It creates
one qcow2 overlay from the approved image and starts one transient KVM guest in
the dedicated user's `qemu:///session` instance. The generated domain contains
its owned disk and a QEMU guest-agent channel. It has no network interface,
shared filesystem, forwarded credentials, host devices, graphics or console.
Dependencies, browsers, fixtures and the protected test harness must already be
present in the approved guest image.
The channel uses libvirt's documented virtio guest-agent format. [Libvirt domain XML](https://libvirt.org/formatdomain.html#channel)

The guest agent transfers the request into a root-owned directory. A pinned
root-owned Python harness checks the executable digest, safely extracts regular
source files and runs the fixed argument array under UID/GID 10000. It creates
a fresh home, scrubs the environment, limits memory, CPU time, process count,
open files and individual file size, and bounds output and wall time. The
candidate cannot write the guest result file. Test harnesses and assertions
must be installed outside the candidate tree. Guest command success is a
command result and still requires the separate independent verifier.
File transfers and process polling use QEMU's documented guest-agent commands. [QEMU Guest Agent Protocol](https://www.qemu.org/docs/master/interop/qemu-ga-ref.html)

The supervisor destroys the entire VM and removes its owned overlay in a
`finally` path, then queries libvirt again to confirm absence. The connector
performs a second idempotent cleanup operation before `run_isolated` returns.
A missing or stale response, wrong nonce, revision, profile, image or output
digest, a nonzero exit represented as a pass, and an orphan all prevent success.
The driver uses transient `virsh create` with XML validation and bounded
`qemu-agent-command` calls. [Virsh reference](https://www.libvirt.org/manpages/virsh.html#create)

## Limits and failure handling

The initial connector supports network-denied profiles with no external
capabilities. A source archive is limited to 16 MiB, a command output to 2 MiB,
and the complete wire message to 24 MiB. An attempt lasts at most 45 minutes,
including boot and transfers. Guest memory can be 512–8192 MiB, CPU count 1–4,
and approved guest virtual disk size 1–32 GiB. Defaults should be chosen for
the external worker, independently of any optional coordinator limits. A
fresh overlay starts only with twice its configured disk capacity free on the
external host. The supervisor checks that the base is qcow2 with no backing
chain and that its virtual size fits the configured budget.

Each external attempt creates an exclusive durable `started.json`. An uncertain
or duplicate run never launches another guest. `RemoteVMBackend.cancel()` sends
only an idempotent cleanup request for that attempt. Lifecycle locking and a
persistent cancellation marker prevent a racing provision from recreating a
guest after confirmed cleanup.

`worker.supervisor.reap_expired` reads only owned attempt directories and removes
expired guests using the stored deadline. Run it from a 30-second independent
external timer and at host startup. The supervisor publishes a complete, exclusive
start record before provisioning and retains a terminal marker after successful
cleanup. The reaper skips completed attempts and reports malformed records and
failed jobs independently. Inspect those jobs manually. A nonzero exit also
indicates deferred work. Each sweep checks a 25-second budget between jobs and
resumes from its cursor. An in-flight libvirt call can extend a sweep. Include
backlog, timer delay and shutdown time when measuring orphan lifetime on the
external host. Keep work blocked until cleanup is confirmed. Rebuild and pin the
new supervisor digest and repeat VM qualification before using it.

## Prepare the external host

Provision a separate Linux x86-64 worker with `/dev/kvm`, an unprivileged
`eden-worker` account and a private state directory. This implementation requires
actual KVM capability and QEMU guest-agent support. It does not install a VM
platform or purchase capacity. Give this account access to its dedicated
session, without production keys, production mounts or production network
routes. Never install this supervisor on the coordinator host or a host shared with production services.

Prepare a clean minimal BIOS-bootable x86-64 qcow2 guest for q35 with a virtio
disk, the QEMU guest agent enabled, Python
3.10 or later, all approved dependencies and tools, the protected test harness,
and the exact `worker/guest_runner.py` installed root-owned at
`/opt/eden/guest_runner.py`. Create the unprivileged UID/GID 10000 with no login,
sudo permission or supplemental groups. Create `/work` root-owned mode 0755.
Use the guest's boot configuration to create `/run/eden` root-owned mode 0700
on every boot. Keep that guest-agent channel inaccessible to the candidate
account. The guest needs no SSH server or network interface. Shut it down and
record the image, harness and tool digests from the trusted preparation process.

Install the reviewed `worker` package at root-owned `/opt/eden-control/worker`
on the external supervisor. Put the protected configuration at
`/etc/eden-worker/config.json`. It uses schema `eden.worker-supervisor/v1` and
the following fields.

| Field | Protected value |
| --- | --- |
| `connection_id` | Opaque dedicated connection name |
| `supervisor_digest` | `worker.supervisor.code_digest()` for the installed implementation |
| `python_sha256` | SHA-256 of the supervisor's actual Python executable |
| `uri` | `qemu:///session` |
| `state_root` | Private directory owned by `eden-worker` |
| `image`, `image_sha256` | Approved qcow2 image path and digest |
| `registry_file`, `registry_file_sha256` | Protected external command registry and digest |
| `virsh`, `virsh_sha256` | Fixed reviewed libvirt client and digest |
| `qemu_img`, `qemu_img_sha256` | Fixed reviewed qemu-img executable and digest |
| `qemu_system`, `qemu_system_sha256` | Fixed reviewed x86-64 QEMU emulator and digest |
| `guest_runner_digest` | SHA-256 of the exact standalone guest harness |
| `limits` | `memory_mib`, `vcpus` and `disk_mib` |

`worker.provisioning.render_launchers(config_digest)` renders the fixed
supervisor entry point and user reaper service/timer. It writes and installs
nothing. Install the entry point at `/usr/local/libexec/eden-worker-supervisor`
with root ownership and executable permissions. Enable the reaper timer in the
dedicated user's persistent service manager. Restrict its SSH public key to the
fixed entry point using an OpenSSH forced command and disabled forwarding.
Keep the host's public key in a separate operator-side known-hosts file with
one exact hostname entry. Preserve a cleanup/recovery access path owned by the
operator and independent of the candidate.

The operator-side connection file uses schema `eden.worker-connection/v1` and
requires `enabled=true`, `synthetic_only=true`, driver
`libvirt-qemu-guest-agent-v1`, the host, reserved user `eden-worker`, numeric port,
absolute `ssh`, `identity`, `known_hosts`, and `qualification_file` paths, plus
their corresponding `ssh_sha256`, `known_hosts_sha256` and
`qualification_sha256` pins. It also contains `connection_id`,
`supervisor_digest`, `supervisor_config_digest`, `image_digest`,
`guest_runner_digest` and matching `limits`. The private SSH identity must have
mode 0600 or stricter. The external command registry pins guest executable
digests, which can differ from the operator computer's tools.

## Qualification and supervised operation

First run the local fixture path with a reviewed local registry whose network
value is `trusted-fixture`.

```sh
python3 -m worker.connection capabilities
python3 -m worker.connection rehearse-offline \
  --registry /absolute/protected/fixture-registry.json \
  --registry-digest APPROVED_SHA256 \
  --profile fixture \
  --workspace /absolute/disposable/fixture \
  --output /absolute/private/new-offline-report.json
```

The output uses `mode=offline-fixture`, `qualified=false` and
`decision=incomplete`. It is never accepted as external qualification.

After provisioning, an independently reviewed external qualification record
uses schema `eden.worker-qualification/v1`, `mode=external-vm`,
`decision=accept`, an identified operator, creation/expiry within 30 days,
and matching connection, supervisor, configuration, image and guest-runner
digests. Its checks must include actual positive and negative controls, wrong
revision, timeout, cancellation, denied network, absent host mounts and agents,
dedicated external host, unprivileged supervisor, teardown and lost-connection
recovery. Reference protected evidence files by absolute path and SHA-256.
All checks must be true. The operator's independent observations supply these
facts. A candidate or supervisor summary cannot authorize its own isolation.

The private control plane can inspect the completed configuration without
connecting, then approve a single invocation with its own deadline and budget.

```sh
python3 -m worker.connection inspect \
  --config /absolute/protected/connection.json --digest APPROVED_SHA256
python3 -m worker.connection run \
  --config /absolute/protected/connection.json --digest APPROVED_SHA256 \
  --registry /absolute/protected/guest-registry.json \
  --registry-digest APPROVED_REGISTRY_SHA256 \
  --profile approved-test-profile \
  --binding /absolute/protected/attempt-binding.json \
  --source-digest APPROVED_CANDIDATE_EXPORT_SHA256 \
  --workspace /absolute/disposable/approved-source \
  --budget-seconds 1800 \
  --output /absolute/private/new-command-result.json
```

The connector has no coordinator lease, GitHub token, publication key, verifier
signing key or deployment access. Keep lease heartbeats and approval checks in
the protected caller. The result is a private command record. The independent
verifier must still validate assertions, artifacts, freshness and cleanup before
any candidate can proceed.

The focused suite in `tests/test_worker_connection.py` uses fixed fictional
protocol responses, fake lifecycle drivers and one real existing trusted local
fixture. It tests profile and identity pinning, duplicate protection, expiry,
cleanup on failure, lost-connection reconciliation, source traversal and literal
SSH arguments. It provides no live KVM, guest-agent, storage-quota or external
route evidence. Those remain the explicit external qualification requirements.
