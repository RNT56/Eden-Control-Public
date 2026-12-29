"""Fixed Coordinator application targets. Sent as a standalone, non-persistent operator request."""

import re
import subprocess

from adapters.settings import SERVICES

FORMAT = " ".join(
    "{{" + field + "}}"
    for field in (
        ".Id",
        ".Name",
        'index .Config.Labels "com.docker.compose.project"',
        'index .Config.Labels "com.docker.compose.service"',
        ".HostConfig.RestartPolicy.Name",
        ".HostConfig.AutoRemove",
        ".State.Status",
        ".State.ExitCode",
        ".State.OOMKilled",
        ".State.StartedAt",
        ".State.FinishedAt",
        ".State.Health.Status",
    )
)


def docker(*args, timeout=5):
    return subprocess.check_output(
        ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args],
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=timeout,
        env={"PATH": "/usr/bin:/bin"},
    ).strip()


def observe(key):
    rows = []
    for project, service in SERVICES[key]:
        name = f"{project}-{service}-1"
        fields = docker("inspect", "--type", "container", "--format", FORMAT, name).split()
        if (
            len(fields) != 12
            or not re.fullmatch("[a-f0-9]{64}", fields[0])
            or fields[1:6] != ["/" + name, project, service, "unless-stopped", "false"]
            or fields[8] != "false"
            or fields[6] not in ("running", "exited")
            or (fields[6] == "exited" and fields[7] not in ("0", "143"))
        ):
            raise ValueError("Unexpected deployment")
        rows.append(
            dict(
                id=fields[0],
                name=name,
                state=fields[6],
                started=fields[9],
                finished=fields[10],
                health=fields[11],
            )
        )
    return rows


def operate(key, target=None, expected=None):
    rows = observe(key)
    if target is None:
        return rows
    if target not in ("online", "offline") or rows != expected:
        raise ValueError("Deployment changed")
    if target == "offline":
        if not all(r["state"] == "running" and r["health"] == "healthy" for r in rows):
            raise ValueError("Unexpected service state")
        # No forced kill after a grace period. A timeout requires reconciliation.
        docker("stop", "--timeout=-1", *(r["id"] for r in reversed(rows)), timeout=32)
    else:
        if not all(r["state"] == "exited" for r in rows):
            raise ValueError("Unexpected service state")
        docker("start", *(r["id"] for r in rows), timeout=32)
    return observe(key)
