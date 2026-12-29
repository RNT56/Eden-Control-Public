# Security and privacy

Use Eden-Control in a trusted, private workspace. The console binds to loopback and issues one-use launch URLs. Do not proxy it to the internet or share launch links, cookies or session fragments. Install from source you have reviewed. The operator process may use permissions available to your local account.

## What stays private

Keep `.local/`, `state/`, SSH and signing keys, provider profiles, browser captures, deployment receipts, server snapshots, database copies, issue bodies and real-world evidence outside version control. Logs, command arguments, screenshots, service names, opaque identifiers, commit metadata and monitoring reports can associate a person with infrastructure. Inspect files even when their names look generic.

Local console settings and downloaded observations can persist across restarts. Disabling checks does not erase stored records, revoke credentials or stop remote services. Follow the relevant service's removal procedure and the [retention guide](docs/retention.md). Use separate workspaces for experiments and live operations.

## External effects

The offline quick start needs no provider. With operator configuration, Eden can read GitHub and public sites, use SSH, request provider access, make paid orders, expose a pairing receiver or change service availability. Review each destination, account, permission and recovery route before use. Never run untrusted code or accept arbitrary registries in the operator process. Do not use the test fixtures as live authorization.

## Reporting

Send a minimal synthetic reproduction through the repository's private reporting channel if enabled. If no private channel is listed, request one from the maintainer without disclosing sensitive details. Do not post credentials or live system details in issues, logs or pull requests. If credentials are exposed, revoke or rotate them through the issuing provider before cleaning up copies.
