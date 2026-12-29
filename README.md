<h1 align="center">
  <img src="docs/art/eden-control.svg" alt="Eden-Control" width="100%">
</h1>

<p align="center">
  <a href="docs/validation.md#known-limitations"><img src="docs/art/preview.svg" alt="Preview" width="75"></a>
  <a href="#quick-start"><img src="docs/art/python.svg" alt="Python 3.10+" width="98"></a>
  <a href="LICENSE"><img src="docs/art/license.svg" alt="GPL-3.0-only" width="96"></a>
</p>

**Eden-Control** is a local dashboard for your servers and software projects. Find a container that keeps restarting, check whether a site is online, or see why a code change failed a test.

## Quick start

The offline demo needs **Python 3.10+**, **Git** and a browser on **macOS or Linux**. It runs without credentials or extra packages.

Clone or unzip the repository, then run these commands from the project folder.

```sh
umask 077
python3 -m pilot.run
EDEN_SYNC_ENABLED=0 python3 \
  -m console.server --open
```

Open **Evidence studio → Changes** to see `Draft` become `Welcome to Eden`. Under **Logs**, compare **Check output** with **Negative attempt**. The second check fails on purpose because it expects the old greeting.

## Explore the console

When connected, Eden reads server data over SSH and repository activity through the GitHub CLI. A local SQLite database tracks tasks and review decisions.

| View | What to try |
| --- | --- |
| [Servers](docs/servers.md) | Press **F** to switch between 3D and flat maps. Inspect services, containers and [alerts](docs/threats.md). |
| [Projects](docs/connections.md) | Track GitHub activity, map dependencies and check website availability. |
| [Mission control](docs/orchestration.md) | Set a budget and approve each stage from design through verification. |
| [Evidence studio](docs/retention.md) | Compare a patch with its test results, logs and final decision. |

### Add your first server

The demo starts with no connections. Stop it with **Ctrl+C**. Run `python3 -m console.server --open`, then choose **+ → Existing VPS** or **Home server**.

Keep your one-use console link and `.local/` private. Read the [safety notes](SECURITY.md) before enabling live controls.

---

[Validation](docs/validation.md) · [Contributing](CONTRIBUTING.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)<br>
© 2026 Eden-Control contributors · [GPL-3.0-only](LICENSE)
