# Read-only server profiles

## Connect a VPS or physical server

For a machine that can reach a configured optional receiver but has no reachable SSH address, see [one-command pairing](receiver.md). This optional receiver starts off. The steps below use SSH directly and remain available while pairing is disabled.

Open [Eden-Control.command](../Eden-Control.command) and select **+** next to the server picker. The ordinary launcher requires no hosting account token or virtualization software.

1. Choose **Existing VPS** for a machine with any provider, or **Home server** for a Raspberry Pi, NAS or bare-metal server.
2. Enter an island name and a trusted SSH alias or address. An example for a server is `deploy@server.example`. Use the actual login and hostname or LAN address of the device. For custom ports, use an existing SSH alias.
3. Enable **Show real workload names** only if you want to see service and project names. Review the target and choose **Connect server**. Eden reads the first observation over SSH and saves the profile locally only after validation. If the check fails, verify the host and retry.

The server needs Python 3.8 or newer available as `python3`, an SSH account able to sign in without prompts and an existing trusted host key. Check the fingerprint through the provider or device console before accepting it in your SSH client. For a Pi, enable SSH and use a reachable address on your LAN or private VPN. [Raspberry Pi remote access guide](https://www.raspberrypi.com/documentation/computers/remote-access.html#ssh). No public port or remote agent is needed for Eden itself. The observer never grants deployment access or changes the server configuration.

## New hosted VPS

Choose **+ → New hosted VPS**. The four provider choices and their pricing links are available without signing in. To access an account from Eden, open [Eden-Cloud.command](../Eden-Cloud.command), choose one provider in Terminal and enter its short-lived API token at the hidden prompt. Press Return to cancel. The command-line equivalent is `python3 -m console.server --launch --open --cloud`. The console keeps the grant in memory for up to 15 minutes for this private session. Disconnect on the provider panel to end Eden access early. Revoke the original API token separately at the provider.

| Provider | Available in Eden | Billing |
| --- | --- | --- |
| [Hostinger](https://docs.hostinger.com/api-reference/endpoints/vps/virtual-machine/setup-purchased-virtual-machine) | Activate an unused subscription | Purchase separately through hPanel |
| [Hetzner Cloud](https://docs.hetzner.cloud/reference/cloud) | Choose an available server type, location and matching x86 or ARM image | Estimate includes the listed primary IPv4 cost |
| [DigitalOcean](https://docs.digitalocean.com/reference/api/reference/droplets/) | Choose a standard Droplet size, region and distribution image | Monthly size estimate in USD |
| [Vultr](https://www.vultr.com/api/#tag/instances) | Choose a standard VC2 plan, region and Linux image | Monthly plan estimate in USD |

### Paid VPS setup

1. Prepare a public SSH key in the selected provider account. Select **Browse server plans**. Eden reads the region, size, compatible Linux images, account public key choices and price data on demand. A short digest of the stored key text helps distinguish keys. No private key goes to Eden.
2. Enter a lowercase hostname, select the region, server plan, operating system and saved public key. Options depend on the account and current provider availability. The API token needs permission to read these details and to create the requested server. Use the narrowest available permissions.
3. Optional **Pair this server on first boot** appears only after receiver opt-in. It sends a ten-minute invitation via provider-visible cloud-init user data and asks the instance to install the read-only observer as a system service. User data can remain in provider metadata and initialization logs after expiry. For more privacy, leave it unchecked and run the [one-time command](receiver.md) yourself. See [DigitalOcean user data](https://docs.digitalocean.com/products/droplets/how-to/provide-user-data/) and [Vultr cloud-init](https://docs.vultr.com/how-to-deploy-a-vultr-server-with-cloudinit-userdata/).
4. **Creating a VPS starts billing.** Review the estimate and selections, type the exact hostname, then choose **Create paid VPS**. Each review is valid once for three minutes. The console rechecks the price, plan, region, image and key before submitting. Account-specific rates, taxes, traffic and other usage can affect the final bill. Eden cannot delete a VPS or cancel its billing.
5. If the result is uncertain, [check the provider outcome](#interrupted-provider-requests). Eden does not automatically retry creation. If first boot runs too late, lacks Python or systemd, or cannot reach the receiver, the billed server can still be running. Use a fresh invitation or verify its SSH host key and choose **Connect via SSH**. A failed pairing never requires a second purchase.

### Hostinger initial setup

1. For direct Hostinger setup, prepare a purchased plan awaiting its first setup and an SSH public key saved in hPanel. Open [Eden-Hostinger.command](../Eden-Hostinger.command) on a macOS operator computer. The equivalent terminal command is `python3 -m console.server --launch --open --hostinger`.
2. Enter a short-lived Hostinger API token only at the hidden Terminal prompt. An empty answer cancels. Eden passes the token through its owner-only Unix socket and keeps it in memory for up to 15 minutes for this browser session. **Disconnect Hostinger API** ends access sooner. This clears access in Eden. Manage the original token and its expiry separately in hPanel.
3. Choose **Set up a purchased VPS**, then select the plan, location, operating system and saved public key. Review the details before selecting **Start VPS on Hostinger**. This changes the hosted plan. Eden checks the provider details again and only submits [initial setup for an unused VPS](https://docs.hostinger.com/api-reference/endpoints/vps/virtual-machine/setup-purchased-virtual-machine). It has no purchase, reset or reinstall operation.
4. Check the result in hPanel, verify SSH access, then connect the new host. If a request times out, [check the provider outcome](#interrupted-provider-requests). [Hostinger VPS setup guide](https://docs.hostinger.com/vps/setup).

### Interrupted provider requests

An unconfirmed request blocks further orders with that provider, including after a console restart. Open **+ → Provider requests to check → Review outcome**. Check the exact name and time in the provider console. If the result is unclear, leave the entry open. Once verified, choose **Provider confirmed setup** and supply the provider reference, or choose **Provider confirmed no setup**. Type the reviewed server name and select **Record outcome**. This records a local decision and sends no order. A new request still requires its own review.

Before dispatch, Eden writes an operation ID, provider, name, plan digest, timestamps, outcome and any known reference to the private `.local/servers/operations.json`. It keeps up to 64 records, preserving every unresolved request. It stores no API token, credentials or invitation command. Keep this history with the [profile backup](validation.md#storage-and-rollback).

## Connection visibility

A visible scene requests a passive sample roughly every 20 seconds. The browser checks the latest result every five seconds. Eden expires observations after 45 seconds. Set `EDEN_LINKS_ENABLED=0` before starting the console to disable connection sampling independently. `EDEN_SYNC_ENABLED=0` disables sync, sampling and setup.

Each round has a 15-second budget including up to five seconds for the paired receiver. Four workers share the remaining time. Eden rotates the first target, publishes available matches and discards late results. Skipped and timed-out machines have unavailable coverage. Only observed machines can report zero matches. Expiry runs from the original sample time.

The sampler uses only registered online machines and the installed coordinator. It reads established TCP entries and accessible container network metadata with the existing account. It skips its own SSH transport. Each sampling round uses a fresh random key to match opposite ends without sending raw socket addresses or port numbers to the operator. The browser receives aggregate peer counts, workload membership and coverage. Connection samples are held in memory.

A blue link requires exactly two unambiguous endpoints observed from opposite directions in the same round. Gold indicates shared network membership alone. Partial coverage is common with restricted Linux network namespaces, shared namespaces, unavailable operating system tools, NAT or short connections. An empty view cannot establish that a server had no traffic. Offline snapshots never participate. There is no network scan or packet capture.

## Command-line profiles

On macOS, double-click [Eden-Connect.command](../Eden-Connect.command) for guided setup. In a terminal, run `python3 -m deploy.servers connect`. Enter a trusted SSH alias or `.` for this computer, choose a display name and decide whether to include service names. The wizard saves the profile and fetches the first observation. If the machine is unavailable, the profile remains registered for retries. The Mac launcher then opens the console on success. Select the new machine from the server picker. The environment and both views update together.

The probe lists up to 64 containers per available engine or up to 64 system services when no containers are observed. Larger inventories are marked partial. Access to an engine depends on the selected account's permissions and a supported local socket. The console never elevates privileges.

Run the CLI as the owner of the local project. Profiles and observations live under `.local/servers/` in owner-only directories with mode-0600 records. For a new connection, the authenticated console accepts one validated SSH target. A CSRF-protected review produces a one-use confirmation that expires in three minutes. The browser cannot supply a remote command, credentials or private keys. Saved targets stay out of the scene inventory.

Add one machine through an SSH alias already configured and trusted by your existing SSH client. The target needs a working `python3` command (Python 3.8 or newer). The probe is sent over standard input, so it requires no remote installation or uploaded file.

```sh
python3 -m deploy.servers add home --label "Home server" --ssh home-vps --labels
python3 -m deploy.servers refresh home
```

A profile can use `user@host`, a hostname, an explicit IP address or one existing SSH alias. Lists, address ranges, shell expressions and command options are rejected. SSH uses strict existing host-key checks, batch mode, one connection attempt, an eight-second connection timeout, disabled key updates, disabled agent forwarding, disabled configured port forwarding and disabled local SSH commands. An untrusted host key or unavailable authentication fails the refresh. Configure and verify the host through your normal SSH workflow before using the profile. No password, private key, token or custom command is stored in the profile.

The optional CLI-only local profile reads this computer through the same discovery schema. It does not create or start virtual machines.

```sh
python3 -m deploy.servers add laptop --label "This computer" --local --labels
python3 -m deploy.servers refresh laptop
```

`--labels` opts into bounded application, project and service names. Without it, the probe supplies stable generic labels. Configuration values, environment variables, logs, mounted files and customer records are excluded. Imported snapshots also respect the profile's label choice. Linux, macOS, Windows and BSD observations retain the probe's operating-system identity and measurement source. An unavailable metric stays null. Some memory observations are explicitly identified by the probe as estimates derived from operating-system counters.

To inspect a machine without connecting it, run the standalone probe there through an existing trusted operator session and keep its JSON output private. Transfer that snapshot through your normal file-sharing process.

```sh
umask 077
mkdir -p .local
python3 deploy/probe.py > .local/server-snapshot.json
```

Import the selected private file into an offline profile. This operation makes no SSH connection.

```sh
python3 -m deploy.servers add archive --label "Imported server snapshot" --snapshot /absolute/path/server-snapshot.json --labels
```

Import a later observation into the same profile with an explicit file path.

```sh
python3 -m deploy.servers refresh archive --snapshot /absolute/path/later-snapshot.json
```

Online observations older than 15 minutes or more than 30 seconds in the future are rejected. Offline snapshots can be historical, and the console labels them stale once older than 15 minutes. A backwards timestamp or conflicting record at the same timestamp cannot replace a saved observation. Reimporting an identical timestamp and payload does not add a duplicate history point. The last good observation remains available after a connection, validation or permission failure, with the refresh failure shown separately.

The first successful refresh of an existing profile commits the observation, previous counters, chart history and success time together in `snapshot.json`. Failures are recorded separately. See [storage and rollback](validation.md#storage-and-rollback) before switching versions.

Inspect or remove profiles through the local CLI.

```sh
python3 -m deploy.servers list
python3 -m deploy.servers refresh
python3 -m deploy.servers remove home
```

Refresh without an ID polls only the configured online profiles, using at most four concurrent workers. A slow or failed machine does not prevent other workers from collecting their observations. The console retains profile order regardless of completion order. This operation never searches the network and skips offline profiles. Each SSH probe has a 40-second total deadline, a 2 MiB response limit and an 8 KiB diagnostic limit. Up to 16 profiles can be configured. Removal stops future polling and removes the active profile. It preserves private historical records. Reusing the same profile ID allocates a fresh generation so another machine cannot inherit the removed machine's observations. A read already in progress may finish in its original private generation.

`deploy.servers.snapshots(project)` performs local reads for the console and never connects to a machine. `refresh_all(project)` is the trusted background refresh entry point. Its bounded thread pool refreshes independent machines concurrently and isolates individual failures. Keep it outside HTTP request handling and run complete refresh cycles serially to avoid duplicate polling. Each profile still has its own bounded connection deadline. A full cycle waits for its configured workers to finish, so schedule it independently of unrelated host telemetry when their cadence must be maintained. The optional coordinator integration in `deploy.sync` remains separate and is not initialized by server profiles. Its generic host ID is `coordinator`; deployment settings and receipts live under `.local/coordinator/`. No provider account or coordinator deployment is required to use SSH profiles.

Normalized console hosts have an ID prefixed with `server-`, an operator-selected `hostname`, `mode` set to `read-only`, an observation timestamp and a `system` object containing the operating-system facts. A never-observed profile has timestamp zero, unavailable health and no history. Capacity totals remain nullable. Each host retains up to 577 observed history points, and no synthetic samples are inserted for failed or skipped polls.

Observed containers appear in `fleet.containers` with their engine, actual measured usage, configured limits, availability and health status. A first cumulative CPU counter has no percentage. Matching subsequent counters can establish a percentage, with resets and unavailable counters left unknown. Host-wide CPU percentage uses separate aggregate operating-system total and idle tick counters. It requires two observations from the same operating-system family and CPU count, with advancing monotonic time and consistent uptime. The percentage is the aggregate busy-tick delta divided by the total-tick delta. A first observation, absent counters, counter resets, CPU-count changes, a reboot, sleep or an inconsistent clock interval leaves the value unknown. Container CPU counters never substitute for this host-wide measure.

Machines without a local container engine can expose actual operating-system services. These rows have `kind` set to `service`, engine `system`, and unknown memory, CPU, limits, restarts and functional health. BSD enabled services retain their observed enabled state. The same rows appear in `services` for clients that prefer a separate view. No coordinator or application service is fabricated for an empty machine, and discovery grants no action on a service.

`tests/test_servers.py` exercises owner-only storage, safe target parsing, offline import, stale and conflicting observations, history bounds, label choice, real-counter calculations, bounded parallel refreshes, failure isolation, clean installation and fixed SSH command construction. All remote tests use local pipe subprocesses or mocks and contact no server.

The setup and connection tests in `tests/test_setup.py`, `tests/test_console.py`, `tests/test_cloud.py` and `tests/test_links.py` exercise isolated credentials, expiry, confirmation, profile validation and reciprocal matching with fictional data. The [receiver checks](receiver.md#local-verification) run the actual one-liner against a disposable loopback endpoint.
