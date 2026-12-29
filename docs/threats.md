# Threat monitoring

Open [Eden-Control.command](../Eden-Control.command) and select the **shield** above the scene. The shield opens the highest current warning. Select a server to focus its island, or choose **Threats** in the island inspector. Only fresh signals at Watch or higher mark an island in 3D and on the flat map. The shield shows a coverage warning when monitoring loses a source. The bell retains the separate deployment and application findings.

**Monitoring starts off.** Reading the screen cannot start collection. The operator must choose **Start monitoring** for each machine. The monitor observes logs already available on the server. It never searches the network, sends test traffic, grants deployment access, follows an address from a log, blocks a client, changes firewall rules or enables logging.

## Reading the lights

Each warning can open a [suggested response and recovery plan](response.md). Live controls require an independent review and confirmation. Test lights previews example responses without enabling actions.

The optional [Island response](response.md#island-response) supports all seven signals with per-category administrator approval. Monitoring alone grants no changes. On an enrolled island you can review a timed jail adjustment or job hold, follow fresh SSH readbacks and roll it back. Stopping monitoring, clearing the history or losing required coverage cancels pending automation and requests early restoration of any change managed by this console. An isolated server has its own watchdog and timer. Confirm recovery independently if Eden says **Unconfirmed**.

Select **Shield → Test lights** on an island with monitoring off. Choose **Watch**, **High** or **Critical** to preview a level for 20 seconds. The preview stays local. It never requests log collection, changes the live shield or adds samples to history. Switch between 3D and flat mode to check both views. Choose **End light test** or close the inspector to stop sooner.

The [roof lights](model-alarms.md) repeat the same warning on each model on the affected island. One amber lens means Watch, two orange lenses mean High and three crimson lenses mean Critical. The slow sweep stops with **Pause animations**, reduced motion or software 3D rendering. The shape and number of lenses still identify severity. The island base also stays visible at a distance.

Hover any component to see its host's current status. Select a workload and choose **Host threats** to inspect the reason and time of the last reading. The log summary identifies the host. A roof signal does not identify a specific workload as a target. Use the separate service indicators to check workload health. With no warning, consult the shield to distinguish quiet readings from missing coverage.

## Optional coordinator log reader

An optional [secured coordinator deployment](coordinator-setup.md) can run an always-on observer that uses the private reader while the operator computer is asleep. The console uses a separately configured restricted SSH key. **Pause local view** disconnects this view and clears local counts. Clearing or pausing records a local cut-off for chart imports. An installed server observer continues independently. This integration is provider-independent and requires an independently reviewed deployment. The generic host ID is `coordinator`, with deployment settings and receipts under `.local/coordinator/`.

If the SSH account cannot read protected logs, review the following permissions. An administrator can install the optional reader independently of the read-only coordinator. This works over the existing SSH connection even when [one-command enrollment](receiver.md) stays off.

1. Open [Eden-Threats.command](../Eden-Threats.command) on macOS. Pressing Return exits without contacting the server. Type `INSTALL` only after reviewing the change. It requires the existing SSH account to have administrator access via sudo. Complete any password prompt directly in the trusted Terminal session.
2. Open **Shield → your configured coordinator → Start monitoring**. The first reading can take several seconds. Check **Coverage & thresholds** to see which sources are available. If you started monitoring before installation, the direct probe checks for the reader again automatically.
3. **Clear history** forgets this island’s counts and ignores pre-clear buckets on the next reading. **Stop monitoring** ends sampling and clears the history. To remove the installed reader as well, stop monitoring, then use `REMOVE` in the same launcher. Original server logs are untouched in every case.

The launcher verifies the configured coordinator installation receipt, stages a temporary local-to-server package through trusted SSH, verifies its SHA-256 inside the administrator step and runs a protected copy. It refuses to overwrite an existing reader. The package installs only the following components.

| Component | Purpose |
| --- | --- |
| `/etc/systemd/system/eden-log-reader.socket` | Systemd listens on `/run/eden-log-reader.sock` with mode 0600 for the designated SSH account. No network listener. |
| `/etc/systemd/system/eden-log-reader@.service` | A single on-demand reader with a dynamic service user, available log groups, private network namespace, zero capabilities, read-only system files, 96 MiB memory and 15% of one CPU |
| `/usr/local/lib/eden-log-reader/guard_probe.py` | Fixed Linux source reader. It accepts no commands from the socket. |

The service has read access to potentially sensitive logs through the existing `systemd-journal` and/or `adm` groups. The SSH login's memberships remain unchanged. The service sends only numeric records to its private socket. It runs while the console or the VPS watcher is connected and has a fixed runtime limit. The socket remains installed across restarts until removed. For implementation details see [systemd socket activation](https://www.freedesktop.org/software/systemd/man/latest/systemd.socket.html) and [systemd service isolation](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html).

If an administrator manages the server separately, use `python3 -m deploy.threat_install --package` on the operator computer to write a private archive under `.local/threats/`. Transfer it using the administrator’s trusted channel and verify its printed SHA-256 in a protected directory before executing it. On Linux, an administrator can use `/usr/bin/python3 -I /path/to/eden-log-reader.pyz install deploy`. For removal substitute `remove` for `install`. On another Linux SSH host, substitute its existing non-root account. The installer needs Python 3.8+, systemd, systemd-analyze, at least one supported log group and an existing administrator-owned `/usr/local/lib`. No need to install this reader when the account can already read the required logs.

## Other servers and timing

- **Linux over SSH** uses the existing trusted profile. A temporary Python process runs for up to 15 minutes per SSH connection and renews while enabled. It reads supported sources directly, or uses the optional local socket if installed. With a readable source, the usual cadence is five seconds. A connection with no readable sources retries more slowly.
- **Visible console** checks about every 2.5 seconds when enabled or inspecting threats. With every host off and the inspector closed, the interval increases to 15 seconds. Only the selected host's timeline is requested. A failed or timed-out request retires live warnings. Hiding the tab drops its chart, stops its requests and clears its lights until a fresh response arrives. Any enabled collection in the local console process continues while the operator computer stays awake.
- **Paired Linux machines** require **Allow anonymous threat counts** during manual pairing, followed by **Start monitoring** on the island. Permission defaults off, including automated cloud provisioning. The observer polls about every ten seconds and Eden requests the latest summary about every six seconds. The private request expires after 20 seconds without renewal. The receiver keeps only one numeric summary in memory per active device, expires stale frames and never adds them to its persisted health history. After stopping, a previous request can remain active until its short lease expires.
- **While the operator computer sleeps**, an independently installed coordinator observer can continue collecting up to three hours of numeric readings. The console displays fresh readings and can recover older complete minutes after reconnecting. Other direct SSH monitors, interactive approvals and alert display pause. Existing paired health observations have their own schedule. There is no external paging service.
- **Off-device imports and local workstation profiles** have no live log monitor. The collector targets Linux machines. This feature does not use a hosting vendor's firewall API or application container logs.

These are near-real-time observations. Actual delay depends on logging, time synchronization, transport and system load. A sample older than 25 seconds is stale. No log access, an unconfirmed journal, a disconnected host and an idle observed source have different states. A zero in a readable source cannot establish that the host is secure.

## Interpret warnings

Each live reading covers the last twelve completed five-second buckets. Thresholds are local review heuristics. They are independent of workload and release gates.

| Observed events per 60 seconds | Watch | High |
| --- | ---: | ---: |
| SSH authentication failures | 5 | 15 |
| Firewall blocks or rejections | 30 | 150 |
| Fail2ban bans | 1 | 3 |
| Logged sudo denials | 3 | 8 |
| HTTP 401 or 403 responses | 15 | 60 |
| HTTP 429 responses | 5 | 20 |

**Critical** flags an accepted SSH login following at least five failures from the same source address in a minute. Correlation happens only on the source machine. Shared networks and normal retries can produce this pattern. Verify the login with the owner and review the original logs locally. A warning indicates activity for review. It does not establish a successful attack. Firewall denies count blocked packets, not distinct people or successful connections.

The 5-minute, 30-minute and 3-hour views group observed events into one- or three-minute bars. Scrub or use the arrow keys to inspect an interval. Gaps are marked **No sample**. Multiple observations can relate to one incident, so bar height measures event volume.

## Source coverage and privacy

The reader filters the [system journal](https://www.freedesktop.org/software/systemd/man/latest/journalctl.html) for kernel, OpenSSH, sudo, Fail2ban and Caddy service records. It also checks fixed conventional files for auth/secure, UFW/kernel, Fail2ban and Nginx or Apache common-format access logs. Caddy support expects access JSON in the host journal. A cloud firewall that drops traffic upstream, container-only logs, custom formats, rotated files, unreadable sources and rate-limited loggers can hide activity. The reader chooses one stream per source family to avoid adding duplicate file and journal records. More than 2,048 lines or the bounded byte limit can lead to partial counts.

The probe examines up to two minutes of recent records locally to correlate the last minute. The console receives timestamps, fixed integer counters, coverage codes and a partial-reading flag. It receives no raw messages, client addresses, account names, request paths, headers or authentication material. See [OWASP logging guidance](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html#data-to-exclude).

The console retains up to **three hours** of five-second counts in process memory with automatic expiry. It writes only the enabled server identities and their registration generations to `.local/threats/settings.json`. A replacement SSH profile must opt in again. Restarting the console process clears its memory and restores those preferences. Configured coordinator history is imported again subject to the local cut-off. Existing system logs and Eden’s separate health history keep their own retention policies.

Set `EDEN_THREATS_ENABLED=0` before launching a fresh console process to suppress monitoring while keeping other observations available. `EDEN_SYNC_ENABLED=0` also suppresses it. These flags do not uninstall the optional socket.

## Local verification

`python3 -m deploy.threat_install --prepare` validates the reader archive without connecting. The tests in `tests/test_threats.py`, `tests/test_threat_reader.py` and `tests/test_receiver.py` exercise synthetic records, bounded history, Unix relay, private TLS, source scope and monitored device revocation. `node console/threats-check.cjs` uses fictional alerts and intercepts all monitoring actions.

Run `node console/signals-check.mjs` for clock, preview and network failure checks, `node console/racks-check.mjs` for model isolation and buffer updates, and `python3 -m console.threat_benchmark` for a local stress comparison using synthetic counts. The benchmark includes response generation, redaction and JSON encoding. It excludes data collection, transport, graphics and disk access.
