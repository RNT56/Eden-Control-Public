# Response and recovery

For an optional [secured coordinator deployment](coordinator-setup.md), protected confirmation and arming require Touch ID on a paired macOS operator computer and a fresh signed receipt verified by the coordinator. Configure and review this deployment separately. Recovery and emergency stop remain available if the signer is offline. An independently installed server observer can collect while the operator computer sleeps. The automation decision loop runs in the local console.

Open Eden’s shield and select an island. With monitoring off, choose Test lights and a level, then expand Example response. These scenarios use the selected island’s inventory and fictional events. They never authorize a change.

## When a warning appears

1. Expand Suggested response. Check the event category, the time and the coverage. Eden has counts for a whole server. It cannot identify a guilty person, service or address.
2. Start with the highest priority suggestion. A login following repeated failures takes priority over tightening retry policy. Verify the login with the owner using an independent channel. If suspicious, follow your incident process and preserve relevant evidence on the machine. Eden’s short history cannot replace the original logs.
3. Review any proposed adjustment where the service runs. Verify access from a trusted path, monitor legitimate clients and compare at least one complete minute after each change. A lower count alone cannot establish recovery. Restore the previous policy if legitimate traffic is affected.
4. Lost or stale readings remove the suggestions. A partial reading offers checks only. Earlier controls can still be reversed. If the console becomes unavailable, use your independent administrator channel.

The local rules cover SSH failures, accepted logins after failures, firewall drops, Fail2ban bans, sudo denials, web access denials and HTTP 429 responses. They use the registered provider, observation age, operating system, container engine and optional service labels. Names are clues to verify. Eden cannot determine the live firewall configuration from a label or a packet count. Unknown or outdated inventory falls back to general guidance. No recommendation is sent to an external service.

## Temporary controls in the shield

Each change requires a fresh review and Confirm change in the same authenticated session within 60 seconds. Confirmations are single use. The operator checks registration, current monitoring state and eligibility again. A light test cannot authorize an action. Either control expires after 15 minutes, can end sooner and is forgotten when the local console process stops. The default observer and optional coordinator remain read-only.

- Raise sensitivity changes the Watch thresholds for just the selected live island. Per minute, SSH failures go from 5 to 3, firewall drops from 30 to 15, sudo denials from 3 to 2, web access denials from 15 to 8, and HTTP 429s from 5 to 3. One Fail2ban ban still triggers Watch. High and Critical are unchanged. This may raise false positives. History bars keep the original thresholds. Choose Restore sensitivity to end early. Stopping monitoring ends the temporary profile. Clearing history keeps the selected sensitivity.
- Pause new server setup is available after high SSH failures, high sudo denials or a correlated SSH acceptance. Use it if operator access is in doubt. It stops this local console from accepting new SSH additions, issuing new invitations and starting new hosted server setup in any browser session. Old setup reviews expire. Existing invitations, previously started operations, monitoring, other machines, external provider consoles, direct CLI use and running workloads continue. Cancel pending invitations separately. Revocation and provider disconnect remain available. Choose Review release, then Confirm change to resume early.
- Neither control edits a server or blocks traffic. No server login or privileged command can be sent through the response endpoint.

## Island response

Open an island or workload, then choose **Threats → Island response**. Each registered Linux SSH server has its own policy. **Check safeguards** reads its approved targets. No change happens until you approve it. Upload-only devices keep local controls and recommendations because their receiver cannot send commands.

### What each response does

Eden uses the most recent complete minute of [monitored counts](threats.md). Each row below has an independent administrator opt-in. The order also breaks ties for one-shot automation.

| Signal and enrollment name | Minimum per minute | Approved response |
| --- | ---: | --- |
| SSH login after failures `login` | 1 correlated acceptance | Hold new runs of a sensitive deployment job |
| Sudo denials `sudo` | 8 | Hold new runs of a nonessential privileged job |
| SSH failures `ssh` | 15 | Double the sshd jail’s base ban duration |
| Web 401 or 403 `web` | 60 | Increase the web authentication jail duration by 50% |
| HTTP 429 `rate` | 20 | Increase the rate-limit jail duration by 25% |
| Firewall drops `firewall` | 150 | Increase the existing firewall jail duration by 25% |
| Fail2ban surges `bans` | 3 | Double the selected repeat-offender or service jail duration |

These increments are conservative starting choices in Eden. They round up to the nearest second and never exceed 900 seconds. A permanent, disabled, unknown or already longer duration is ineligible. Only the runtime base duration changes. Existing bans can last longer. Check shared clients, administrator paths, proxies, trusted client address handling and the actual jail filter before enrolling a service. A dropped packet or a 429 can reflect normal enforcement. Eden does not edit firewall rules, restart a proxy, choose individual addresses to ban or change login permissions.

**Jail evidence.** Every network response requires a confirmed authentication source, the category’s own source, Fail2ban coverage, a ban event in the minute and a still-active ban that began within 60 seconds in the specific enrolled jail. The helper checks this locally with [Fail2ban’s timed ban list](https://manpages.debian.org/bookworm/fail2ban/fail2ban-client.1.en.html) before a write. Addresses and individual ban times stay on the host. This corroborates activity in the jail without establishing which person or request caused it. Older servers without timed ban support cannot enroll these jail controls.

**Job holds.** A correlated login means one acceptance after at least five failures from the same origin. Check that session immediately through independent access. Eden can pause future runs of the enrolled deployment job while you investigate. It cannot remove someone already logged in or prevent direct sudo use. The sudo response similarly skips new starts of a specific privileged job. Verify the job is relevant before enrollment. The two jobs must be distinct. Neither action interrupts running work, grants privileges, locks an account or replays missed runs.

### Enroll one island

1. Verify the island and SSH host key independently. Use a trusted non-root SSH account and test a separate administrator console or physical access. Keep it open. Require a dedicated stable management address. For every jail the address must already be ignored as an exact IP, /32 or /128 and absent from its active bans. Eden never creates an exception.
2. Use Linux with Python 3.8+, systemd, systemctl, systemd-analyze and systemd-run. Jail responses also need /usr/bin/fail2ban-client with the checks above. Job holds can be used without Fail2ban. Run `./Eden-Defense.command --prepare` on the operator computer for local validation without connecting. Open **Eden-Defense.command** and choose a registered island ID. Press Return to exit or type `ENABLE` followed by the exact ID, for example `ENABLE coordinator`. Complete the existing administrator prompt in Terminal. The launcher verifies the helper and refuses to replace a different installed version.
3. Enter the protected client address as seen by this machine on its normal SSH route. Choose the space-separated categories to enroll, for example `ssh web rate`. Return selects only `ssh`. For each category, enter the exact corresponding jail or job when prompted. Select only targets you independently verified. Review the names and changes shown before continuing.
4. Choose which enrolled categories may be automated, for example `web rate`, or leave this blank for manual changes only. Confirm the tested recovery route as prompted. Setup alone never arms automation or changes a jail duration. Cancelled setup can leave an inert administrator program on disk.
5. Enable [monitoring](threats.md) on the island. On a Linux host with restricted logs, collection can require **Eden-Threats.command**. Choose **Check safeguards**. One unavailable route need not block the rest. Eden requires fresh, healthy Linux inventory with complete fleet data and fresh, non-partial readings before approval. A higher-priority correlated login excludes other responses. High sudo activity excludes network responses. No public receiver or coordinator change is required.

**Job prerequisites.** Enroll only nonessential local systemd `Type=oneshot` services under /etc/systemd/system. The service must be inactive with `RemainAfterExit=no` and no other overrides. Never enroll an access, network, backup, recovery or safety task. Setup adds a root-owned `90-eden-CATEGORY.conf` with a negated [systemd path condition](https://man7.org/linux/man-pages/man5/systemd.unit.5.html) to the selected service and reloads the systemd manager. While held, a matching marker under /run/eden-ssh-cooldown prevents new starts. Eden checks the original unit digest, installed condition, systemd’s loaded drop-in path, service state and marker ownership. Restoration removes only the marker matching this operation. An edit or changed guard requires independent review. An unchanged guard remains inert between holds.

**Trust boundary.** Enrollment creates a root-owned policy in /etc/eden-ssh-cooldown.json and a private systemd socket with a corresponding service template. Only the selected Unix account and administrators can access /run/eden-ssh-cooldown.sock. The service checks kernel peer credentials, island ID and enrollment identity. Every process running as the enrolled user can request these bounded controls directly. The SSH source check helps prevent accidental lockout. It cannot authenticate an already compromised local account. Do not enroll an account shared with untrusted applications. The browser receives the approved jail or job name, the proposed value and status. It never receives the protected address, raw logs or lease identifiers.

### Approve and verify

Select **Check safeguards**, choose a category and select **Review change**. The first suggestion follows the live signals and checked targets. A check lasts two minutes. Review the island, target and before/after values or job scope. Confirm independent recovery and **Approve & apply** in the same private session within 60 seconds. A new review supersedes the old one. The operator rechecks identity, evidence, coverage and current policy and consumes a one-time challenge bound to the exact category and target.

Only one change per server can be active. A local recovery service and timer must both be active before a change. **Verified** requires a new SSH connection to confirm the setting or hold, management path and both recovery units. Checks repeat about every ten seconds. The lights continue to show observed activity. The inspector compares the minute before activation with the current rolling minute. Wait at least a full minute before comparing separate windows. Confirmation of a setting or a drop in counts cannot establish incident resolution.

**Roll back now** remains available even if readings go stale. Lost monitoring, changed evidence coverage or failed verification triggers an early restore attempt. A server watchdog checks every five seconds and attempts recovery after 45 seconds without verification. An independent host timer also attempts restoration after 15 minutes. A different administrator setting is preserved. If the island registration changes Eden never sends cleanup to the replacement. Check the original server through your independent console. No timer can guarantee recovery when required services or tools fail.

For **Unconfirmed**, use the recovery commands below immediately. **Check rollback** can reconcile an uncertain result. With monitoring still enabled Eden attempts up to three read-only checks about 55 seconds apart. Restarting Eden does not adopt an old lease. Choose **Check safeguards** to find it. **Restored** confirms the original duration was read back or the temporary hold was removed. It does not confirm that a job subsequently ran.

### One-shot automation

Automation starts off for every island. Choose one permitted category or **All eligible · One response**, then **Review automation**. Check the exact list of targets, confirm recovery and select **Arm once · 1h**. Each signal needs a new event after arming and three consecutive five-second readings at or above its threshold. SSH failures, firewall drops and web signals require a new event in every interval. A burst of bans or sudo denials, or a correlated login, requires a new event in the first interval and two advancing confirmations. Duplicate readings do not advance progress. Gaps reset the counter. Only the first qualifying response can run, using the priority order above for ties.

The permission covers one attempt on that island, expires in one hour and never renews automatically. Use **Disarm** before activation and **Roll back now** afterwards. Reapprove after expiry, cancellation, lost coverage, restart or a changed monitoring profile. Other islands have independent approvals and timers.

Arming lives only in this operator process. Closing a tab does not stop it. Keep the operator computer awake and connected for automatic action and verification. The server can restore a pending change independently. To disable the HTTP capability at startup, set `EDEN_MITIGATIONS_ENABLED=0`. To revoke the host capability, first verify restoration, then use **Eden-Defense.command** and type `DISABLE` followed by the island ID. This removes the private socket, units, unchanged job conditions and policy. The protected administrator copy remains. No sudoers file is installed or changed.

**Earlier SSH-only helpers.** These keep their original sshd-only checks, which confirm an active ban without its age. They cannot expose new categories. To upgrade, use the independent administrator session. Verify restoration, run the installed helper’s `disable ISLAND_ID` command below and preserve the original helper outside its install path. Enroll again with the new launcher. Re-enrollment is also required to change the approved targets.

### Administrator-only alternative

Use a trusted Linux administrator session on the intended machine. The standalone review and apply commands below cover the sshd jail only. The restore command covers every kind of pending change. No package is installed automatically.

Review deploy/ssh_cooldown.py in the local project. Transfer that exact file through the normal administrator channel to a protected directory on the intended host. Verify its SHA-256 against the reviewed copy. Install a root-owned, non-writable-by-others copy at /usr/local/sbin/eden-ssh-cooldown only if the destination is free. Use administrator-owned parent directories. Do not grant the observer account sudo or broad Fail2ban access.

For manual installation use mode 0644. To opt in to island controls from the independent administrator session instead of using the macOS launcher, use `/usr/bin/python3 -I -B /usr/local/sbin/eden-ssh-cooldown enable ISLAND_ID SSH_ACCOUNT`. To revoke that opt-in after recovery use the same command with `disable ISLAND_ID`. For on-host use only, skip enrollment entirely and run the read-only review.

/usr/bin/python3 -I -B /usr/local/sbin/eden-ssh-cooldown review

The tool reads the actual runtime base duration. A positive duration below 900 seconds can be doubled up to 900 seconds. Permanent, longer, disabled and unknown durations are refused. The existing retry count, detection interval, jail rules and persistent files are unchanged.

### Apply only after review

/usr/bin/python3 -I -B /usr/local/sbin/eden-ssh-cooldown apply

The tool displays the server name and exact before and after values. Type the displayed confirmation including the hostname within 60 seconds only if you have verified recovery access. The tool rechecks the previous value, schedules a local 15-minute restore timer and verifies that the timer is active before changing the jail. It checks the resulting value. A failed verification triggers an immediate restore attempt. A second overlapping change is refused.

### Verify or end early

/usr/bin/fail2ban-client get sshd bantime

/usr/bin/python3 -I -B /usr/local/sbin/eden-ssh-cooldown restore

For another jail replace `sshd` in the readback command with its enrolled name. For job holds, verify the corresponding `sudo.hold` or `login.hold` file under /run/eden-ssh-cooldown is absent after restoration. Check the original unit and condition through your independent console. Do not start a job to test release.

Confirm the base duration or hold status again after 15 minutes. Restore checks the value before reverting and leaves a different administrator value alone. Avoid simultaneous edits. Keep the tool installed until the rollback is verified. Timer failure, a stopped service, a missing tool, sleep or a server reboot can interrupt restoration. Use the independent console to compare the runtime state with the original approval and retry restore while the record remains. If the record is gone, have the administrator reconcile the runtime setting with the approved policy. Existing bans can outlast the temporary window. Restore does not unban anyone.

The temporary records under /run/eden-ssh-cooldown contain the original duration, a one-time challenge, timing information and timer identifiers. The tool reads no raw logs and writes no permanent jail configuration.

## References

[Incident response recommendations, NIST SP 800-61r3](https://www.nist.gov/publications/incident-response-recommendations-and-considerations-cybersecurity-risk-management-csf)

[Fail2ban client and runtime settings](https://manpages.debian.org/bookworm/fail2ban/fail2ban-client.1.en.html)

[Fail2ban jail settings](https://manpages.debian.org/bookworm/fail2ban/jail.conf.5.en.html)

[Transient timers with systemd-run](https://man7.org/linux/man-pages/man1/systemd-run.1.html)

[Systemd socket activation and access permissions](https://man7.org/linux/man-pages/man5/systemd.socket.5.html)

[OpenSSH connection metadata](https://man.openbsd.org/ssh)

[Docker packet filtering and published ports](https://docs.docker.com/engine/network/packet-filtering-firewalls/)

[NGINX request limiting and dry run](https://nginx.org/en/docs/http/ngx_http_limit_req_module.html)

[HTTP 429 and Retry-After, RFC 6585](https://www.rfc-editor.org/rfc/rfc6585#section-4)

## Local verification

Run `python3 -m unittest tests.test_response tests.test_mitigation tests.test_categories tests.test_console`, `node console/response-check.mjs` and `node console/signals-check.mjs`. The simulated server tests replace all external commands. The Playwright check in console/threats-check.cjs uses fictional data and intercepts all response changes.
