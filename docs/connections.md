# Private connections

Start with an empty workspace. The console and coordinator use private files under `.local/`. A project list is optional. Do not put credentials in the list or in tracked source files.

## Repository inventory

In a fresh checkout, create an owner-only file. The commands below refuse to overwrite an existing settings file.

```sh
umask 077
mkdir -p .local
chmod 700 .local
( set -C; printf '%s\n' '{"projects":{}}' > .local/connections.json )
```

Edit that file locally. Replace the illustrative repository with one you are authorized to inspect. Use a short lowercase project key with letters, digits or hyphens.

```json
{
  "projects": {
    "demo": {
      "repository": "example/demo"
    }
  }
}
```

If you add a `folder` field, Eden may inspect the named sibling checkout's root package manifest and selected Markdown files. Use a single folder name. Leave it out to avoid reading neighboring checkouts. The console reads settings at process startup. Stop any previous instance before changing them.

```sh
EDEN_CONNECTIONS=1 python3 -m console.server --open
```

Choose **Projects → Refresh GitHub** only after reviewing the list. This runs the authenticated GitHub CLI in read-only mode and stores a local catalog. After the first refresh, the console can refresh existing inventory hourly. The same setting enables `python3 -m adapters.catalog refresh` in a terminal. Set `EDEN_CATALOG_SYNC_ENABLED=0` to turn off console inventory refresh.

## Optional site checks

Attach a `site` object to a project only for a public HTTPS origin you have reviewed.

```json
{
  "repository": "example/demo",
  "site": {
    "provider": "Other",
    "host": "demo.invalid",
    "title": "Sample site"
  }
}
```

Use a lowercase DNS name without scheme, path, port or login. The provider can be `Other`, `Netlify` or `Hostinger VPS`. Opening Projects may send direct HTTPS reads to configured sites in the inventory every five minutes. Checks compare the title and response code. They do not prove application health. Set `EDEN_HOSTING_ENABLED=0` to disable these reads.

## Live controls

Leave `site.control` absent for read-only observation. Live changes require a matching GitHub repository ID, current observed status, provider verification, a reviewed plan, confirmation and a paired approval device. They can interrupt service or make content public.

- For Netlify, `control` has a numeric `repository_id` and the selected site's `site_id` in UUID format. The binding requires the standard Netlify hostname, the expected GitHub repository and a production deployment on main. The client uses the active macOS Netlify profile, with Keychain fallback. Set `EDEN_NETLIFY_AUTH=keychain` to select the dedicated `eden-control.netlify` service and `operator` account.
- For the Hostinger VPS adapter, `control` has a numeric `repository_id` and `services`, a list of one to eight pairs of Compose project and service names in start order. Use only dedicated public entry points. The top-level `coordinator_ip` must be the reviewed IPv4 address of your installation. See [installation prerequisites](coordinator-setup.md).

## Optional coordinator SSH account

Configure the reviewed coordinator address and dedicated non-root SSH account explicitly. Eden does not choose an account or infer its home directory. Direct dashboard reads also need an explicit absolute remote file path.

```json
{
  "coordinator_ip": "192.0.2.1",
  "coordinator_user": "observer",
  "coordinator_dashboard": "/srv/observer/state/dashboard.json",
  "projects": {}
}
```

Replace these example values with your own installation. Settings remain disabled until `EDEN_CONNECTIONS=1` is set. Without an address and account, SSH operations fail before launching a process. Without a dashboard path, direct dashboard reads and observer installation fail. Existing SSH authentication and known-host entries must already be configured for that account. The address must be IPv4. Account names use lowercase letters, digits, underscores or hyphens and cannot be `root`. Dashboard paths must be absolute printable ASCII with no empty, `.` or `..` path components. The remote path is shell-quoted as one argument.

The restricted observer installer verifies the requested account against the remote password database and checks its actual home directory. It requires a dedicated primary group with the same name and no other account members. It runs as that non-root account and verifies that user services can linger. The remote home path must have letters, digits, dots, underscores or hyphens in its components for the fixed SSH command. Installation records the selected dashboard path in an owner-only file under that account's `.local/eden-watch/`. Reads fail if that file is absent or invalid. Review an existing installation before changing the path. Installation refuses to replace a different saved path silently. See [installation prerequisites](coordinator-setup.md).

## Other connections and storage

SSH profiles, cloud setup sessions and paired devices use [separate setup controls](servers.md). Turning off `EDEN_CONNECTIONS` disables the project and coordinator bindings only. To suppress console background sync and setup, start a new process with `EDEN_SYNC_ENABLED=0`. This setting does not restrict standalone administrative commands.

The coordinator CLI defaults to read-only. Real tasks require an independently reviewed policy, permissions and explicit writable mode. The local Docker Desktop self-test requires an explicitly selected immutable Linux amd64 image ID in `EDEN_DESKTOP_IMAGE` (the `sha256:` prefix and 64 lowercase hex characters). It cannot qualify untrusted execution.

## Notice coverage and sources

Choose the project and every required notice and language before you collect evidence. Keep the scope in `.local/legal/notice-scope.json`. Use an owner-only file (mode `0600`) in a private directory. The scope accepts 1–32 unique pairs. The following example illustrates the format.

```json
{
  "schema": "eden.notice-scope/v1",
  "project": "demo",
  "checks": [
    {"surface": "privacy", "locale": "en"},
    {"surface": "terms", "locale": "en"}
  ]
}
```

The local snapshot at `.local/legal/public-baseline.json` uses `eden.public-notice-baseline/v1`. Supply the same `project`, a timezone-aware ISO 8601 `observed` timestamp and one entry in `outcomes` per pair. Each entry contains `surface`, `locale`, integer `http_status` and a `failures` list. Without a valid scope and matching coverage, sync reports the review as unverified. Review the scope independently whenever the project changes.

Separately, set `official_source_hosts` in the protected legal policy to a nonempty list of approved lowercase DNS hostnames. Each source must use HTTPS and match a listed host exactly. Select the authorities relevant to your project. The [record validator](../verifier/records.py) checks consistency. A passing record alone cannot clear a release or establish legal compliance.
