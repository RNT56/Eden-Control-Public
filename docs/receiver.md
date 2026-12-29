# Pair a Raspberry Pi or VPS with one command

**The receiver is off by default.** Opening the console, choosing **+ → One command** or opening the launcher and pressing Return leaves it off. Existing [SSH connections](servers.md) work independently.

This optional integration assumes an independently provisioned coordinator, matching local receipt and [private settings](connections.md). Neither the example nor a fresh checkout can enable it.

## Where Eden runs

| Component | Location | While the operator computer sleeps |
| --- | --- | --- |
| Optional read-only coordinator and separate host sampler | Independently configured Linux host | Continue on that host if installed |
| Local 3D and flat console, evidence, controls, SSH profile polling and provider access | Operator computer | Pause until the computer returns |
| Optional HTTPS receiver and observation history | Separate container on the configured deployment host | Accepts device reports if enabled |
| Optional observer | Each paired device | Sends health data over outbound HTTPS while running |

The console catches up with receiver history when it syncs. Connection lines require a recent live sample with the scene open. The optional deployment can use a Linux host from any provider that meets the deployment requirements. If the coordinator and receiver share a host, losing that host interrupts both. The console listens on operator-computer loopback. Hosting the console remotely would move its sensitive operator duties and requires a separate access design. The generic coordinator host ID is `coordinator`; configure deployment settings and receipts under `.local/coordinator/`.

## Turn it on later

1. On macOS, open [Eden-Receiver.command](../Eden-Receiver.command). The launcher targets the optional coordinator deployment selected in private configuration through its verified SSH route. Complete and review that deployment before using the launcher. It needs the local deployment receipt, Python 3.10+ and Go 1.24+ for the first build. The VPS needs the existing Docker access. No local VM is used.
2. Review the network change. **Typing `ENABLE` publishes TCP 9443 on all IPv4 interfaces of the VPS.** Devices need an outbound route to that port. Docker publishes ports at the host network level. Treat the listener as publicly reachable unless a provider firewall restricts it. Consider limiting sources to the intended networks where feasible. The launcher leaves the provider firewall, SSH settings, reverse proxy and coordinator configuration alone. See [Docker port publishing](https://docs.docker.com/engine/network/port-publishing/).
3. After the launcher verifies the running receiver over SSH, open [Eden-Control.command](../Eden-Control.command). Select **+ → One command**, choose the server type, give the island an optional name and choose how to run the observer. Real workload names are off by default.
4. Choose **Create command** and **Copy command**. Inspect the command if desired. Paste it once into the target machine’s terminal within ten minutes. Use a trusted shell and a private clipboard. The command contains a one-use invitation that may remain in shell history or clipboard sync. Cancel an unused invitation if it might have been exposed.
5. The first accepted observation creates an island. Keep the dialog open to focus it automatically. If you close the dialog, the environment still picks it up on refresh. Reopen **+** in the same session to resume waiting or cancel a lost invitation. The original command is never returned a second time.

The device needs `python3` 3.8+ with TLS 1.3, a reasonably accurate clock and internet access to the receiver. The observer uses Python’s standard library. It can run on ARM, including Raspberry Pi OS, and x86 Linux. Choose **Only while Terminal is open** for a temporary foreground connection, including systems without systemd. Press Control-C to stop it. A later foreground run needs a fresh invitation.

**Install a Linux systemd service** installs `eden-observer.service` with the permissions of the account running the command. An ordinary account uses a user unit and needs its systemd user manager running after logout. An existing root session installs a system unit. The installer does not use sudo, enable lingering, grant Docker access or replace an existing installation. Docker and Podman inventory depends on the account’s existing access. Missing observations remain unknown. Docker access is powerful even when the observer only reads metadata. Prefer the least privileged account suitable for the readings you need.

## Privacy and limits

**Allow anonymous threat counts** is an additional, optional pairing permission. It defaults off. [Threat monitoring](threats.md) requires this permission and a separate operator switch on the island. A temporary request then lets the device send numeric log summaries. The receiver never adds these counts to its health files.

- The operator obtains the receiver’s certificate and the observer package digest through SSH. The one-liner verifies the TLS identity, exact certificate and package SHA-256 before running the downloaded program with isolated Python. No public CA, local trust-store change, open inbound device port or remote shell is needed. The observer accepts observation round identifiers only. It has no remote control or self-update operation.
- Invitations expire after ten minutes, on cancellation, on first successful enrollment or on receiver restart. The device generates a separate random credential and stores it in its own private directory in service mode. The receiver stores the credential digest. Protect the device, the VPS and backups. Someone with access to the device credential can submit that device’s readings until revocation.
- Every five minutes, the observer reports operating system, CPU, memory, disk, availability and bounded workload metadata. It omits application logs, configurations, environment values and customer content. When a viewer requests connection samples, both ends compute short-lived matches locally. The receiver can see connecting source addresses at the network layer. It does not keep an HTTP access log. Hosting infrastructure can have its own records.
- Up to 16 devices and outstanding invitations share the receiver. The private volume holds registrations, the two most recent inventories and up to 577 health points per device, roughly two days at the normal cadence. The count cap is not a deletion timer. An offline device’s last records remain until replaced or revoked. Local receiver observations are cached in memory. An observation older than 15 minutes is stale.
- The receiver runs as UID 10001 in a separate container with a read-only root filesystem, a private data volume, no added capabilities or Docker socket, and limits of 0.35 CPU and 192 MiB memory. Its administration socket is available through the existing authenticated SSH route. The public endpoint accepts only fixed enrollment and telemetry requests. Any public endpoint adds exposure and traffic risk.
- A new certificate is valid for three years and bound to the receiver address. An address or certificate change requires planned device re-pairing. A changed observer package blocks new invitations until the installed version is reviewed. Preserve the private receipt in `.local/receiver/` and volume `eden-receiver-private`. There is no automatic trust reset.

## Disconnect or pause

- To disconnect one device, open its island and expand **Paired device → Revoke device**. Confirm the named island. Revocation deletes that registration and its receiver history. The observer stops after the next refused request. It cannot remove its own systemd unit remotely. Cloud billing continues until managed with the provider.
- To remove an installed observer, run the matching command on that device from the same account used for installation. The installer also prints the exact path. Remove the service and revoke its island to clean up both sides.

```sh
# User installation
python3 -I ~/.local/share/eden-observer/observer.pyz remove

# System installation, from the original root account
python3 -I /var/lib/eden-observer/observer.pyz remove
```

- To pause all pairing and reporting, open [Eden-Receiver.command](../Eden-Receiver.command) and type `DISABLE`. It stops only the receiver identified by the local receipt and preserves registrations and history. Running observers back off and retry. Enabling again resumes them. Setting `EDEN_SYNC_ENABLED=0` on the operator computer affects the console alone. It cannot stop a deployed receiver.
- If the launcher cannot verify a change, check the exact `eden-receiver` container in the VPS operator console before retrying. It refuses to adopt unknown containers and pre-existing storage. Do not remove the receipt to bypass the identity check.

## Local verification

`python3 -m deploy.receiver_install --prepare` cross-builds the Linux/amd64 image archive in memory without transfer. `go test -C receiver ./...` runs the Go checks. `python3 -m unittest tests.test_receiver tests.test_receiver_install tests.test_cloud` exercises a disposable loopback TLS receiver with fictional device readings, simulated service management and provider fixtures. These checks do not install a service, change the VPS or place an order.
