# Validation

## Known limitations

The local demo exercises a fixed example. It does not qualify a production deployment. The following limits apply.

- A backup receipt alone cannot establish that an independent copy can be restored. Verify the destination and perform a separate recovery drill.
- Interrupted jobs and incomplete cleanup can require manual reconciliation. Verify worker state independently before reusing capacity.
- A provider request can succeed even if its response is lost. Inspect the provider before any retry and verify the selected resource again after filtering.
- Monitor freshness per source. A healthy local process can still show stale readings.
- Review the actual merge result and retain independent release records. A successful candidate check alone cannot justify deployment.

## Local checks

Use a fresh checkout without real profiles or credentials. Run from the repository root. Tests use disposable state, local loopback and Unix sockets, child-process cleanup and simulated providers. Python 3.10+, Git, Ruff, age, OpenSSL and Go 1.24+ with a C toolchain cover the Python and receiver checks.

```sh
unset EDEN_CONNECTIONS EDEN_DESKTOP_IMAGE
python3 -m unittest discover -s tests -v
ruff check .
(cd receiver && go test -race ./...)
python3 -m pilot.run
python3 -m orchestration.rehearsal --demo
```

The pilot should produce a positive acceptance and a negative rejection, with publication disabled. The demo records four reviewed stages. Both write private local files.

## Console

Use Node 26.15.1 or later in the 26.x line. The development lockfile pins Playwright. Installing the dependencies and Chromium may contact their distribution servers.

```sh
npm ci --ignore-scripts --prefix pilot
pilot/node_modules/.bin/playwright install chromium
node console/racks-check.mjs
node console/response-check.mjs
node console/signals-check.mjs
node console/topology-check.mjs
python3 benchmarks/ui_checks.py
python3 benchmarks/ui_checks.py --suite browser --empty-evidence
```

The Python browser runner creates a disposable console with synthetic records. Use it instead of pointing individual browser scripts at an operator session. Run `sh benchmarks/check.sh` separately on an idle machine to check local performance budgets. Timing results depend on the machine.

## Extended checks

For the optional quality runner, work from a dedicated Git checkout of the public distribution. Use a disposable environment. Reports can include local paths, tool versions, revision IDs and system details. Keep reports and any inputs to `benchmarks/release_report.py` private.

```sh
python3 -m pip install -r requirements-quality.txt
npm ci --ignore-scripts --prefix quality-tools
python3 quality.py doctor
python3 quality.py fast
```

The fast checks also use shellcheck, zsh and the Go and Node tools. Integration mode adds Python 3.10, 3.12 and 3.13 tests, the example pilot, a four-role demo, Go race checks, Swift, browser automation and performance measurements. An optional image upgrade test needs a locally built image. The report cannot grant permission to deploy.

## Storage and rollback

The coordinator uses schema v3. Local mission data has a [separate upgrade procedure](orchestration.md#local-storage-upgrade). Stop existing writers before either upgrade. Back up any private profiles, receipts and consistent SQLite snapshots before upgrading. Keep copies outside the repository. Avoid running two versions against the same state. Test restoration in a separate workspace without provider access. Reconcile pending operations against independent provider records before allowing new changes. Do not retry an uncertain order during recovery.

## Release review

Review the complete file list and Git history, including authors and email addresses. Review all new domains, host addresses, provider IDs, executable files, vendored code and generated assets. Run a local secret scanner on the exact source archive after extraction. Confirm that settings, shell history, private reports, screenshots, keys, dependency caches and internal repository metadata are absent. Test the extracted copy before tagging it.
