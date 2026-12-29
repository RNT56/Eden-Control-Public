"""Linux client for Eden. There is deliberately no command or update channel."""

import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import time

import probe

UNIT = "eden-observer.service"
MARKER = "# Eden read-only observer v1\n"


class Refused(Exception):
    pass


def post(config, route, payload):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    certificate = base64.b64decode(config["ca"], validate=True)
    context.load_verify_locations(cadata=certificate)
    conn = http.client.HTTPSConnection(config["host"], config["port"], timeout=12, context=context)
    try:
        conn.connect()
        if conn.sock.getpeercert(binary_form=True) != certificate:
            raise ValueError("Receiver identity changed")
        conn.request(
            "POST",
            "/v1/" + route,
            json.dumps(payload, separators=(",", ":"), allow_nan=False),
            {"Authorization": "Bearer " + config["key"], "Content-Type": "application/json"},
        )
        response = conn.getresponse()
        if response.status == 403:
            raise Refused("Invite expired, already used or access revoked.")
        if response.status != 200:
            raise ValueError("Observation rejected. Check the system clock and receiver.")
        return json.loads(response.read(2048))
    finally:
        conn.close()


def layout():
    system = os.geteuid() == 0
    base = Path("/var/lib/eden-observer") if system else Path.home() / ".local/share/eden-observer"
    directory = Path("/etc/systemd/system") if system else Path.home() / ".config/systemd/user"
    command = ["systemctl"] if system else ["systemctl", "--user"]
    return base, directory / UNIT, command


def ctl(command, *args):
    subprocess.run(command + list(args), check=True, stdin=subprocess.DEVNULL, timeout=30)


def service_file(base):
    program = Path(sys.executable).resolve()
    for path in (base, program):
        if not re.fullmatch(r"/[a-zA-Z0-9._+/@ -]+", str(path)):
            raise ValueError("Unsupported installation path")
    target = "multi-user.target" if os.geteuid() == 0 else "default.target"
    return (
        MARKER
        + f"""[Unit]
Description=Eden read-only server observer
After=network-online.target

[Service]
Type=simple
ExecStart="{program}" -I "{base}/observer.pyz" run
Restart=on-failure
RestartSec=45s
UMask=0077
NoNewPrivileges=yes
MemoryMax=128M
CPUQuota=15%
TasksMax=48
Environment=PYTHONDONTWRITEBYTECODE=1
"""
        + (
            """ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=yes
CapabilityBoundingSet=
RestrictSUIDSGID=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
"""
            if os.geteuid() == 0
            else ""
        )
        + f"""
[Install]
WantedBy={target}
"""
    )


def remove():
    base, unit, command = layout()
    if unit.is_symlink() or base.is_symlink() or not unit.read_text().startswith(MARKER):
        raise ValueError("No matching Eden service.")
    ctl(command, "disable", "--now", UNIT)
    unit.unlink()
    ctl(command, "daemon-reload")
    for name in ("config.json", "observer.pyz"):
        (base / name).unlink(missing_ok=True)
    base.rmdir()
    print("Observer removed. Revoke its island in Eden to discard the receiver record.")


def register(settings):
    # Generate the device secret here. Only the digest is needed at enrollment.
    device = secrets.token_hex(32)
    sample = probe.collect(include_labels=settings["labels"])
    result = post(
        settings, "join", {"digest": hashlib.sha256(device.encode("ascii")).hexdigest(), "snapshot": sample}
    )
    if not result.get("ok"):
        raise ValueError("Enrollment failed.")
    config = dict(settings, key=device)
    return config, sample


def run(config, sample=None):
    until = time.monotonic() + (300 if sample else 0)
    delay = 10
    while True:
        try:
            if time.monotonic() >= until:
                sample = probe.collect(include_labels=config["labels"])
                post(config, "report", sample)
                until = time.monotonic() + 300
            pulse = post(config, "pulse", {})
            if config.get("threats") is True and pulse.get("signals") is True:
                import guard_probe

                try:
                    post(config, "signals", guard_probe.collect())
                except (OSError, ValueError, subprocess.SubprocessError, http.client.HTTPException):
                    pass
            key = pulse.get("round")
            if sample and type(key) is str and re.fullmatch("[0-9a-f]{64}", key):
                instances = {
                    engine["id"]: [item["instance"] for item in engine["containers"]]
                    for engine in sample["engines"]
                }
                report = probe.connection_sample(key, instances)
                post(config, "flow", {"round": key, "report": report})
            delay = 10
        except Refused:
            print("Eden access revoked. Observation stopped.", flush=True)
            return
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            http.client.HTTPException,
            subprocess.SubprocessError,
        ):
            delay = min(300, delay * 2)
        time.sleep(delay)


def service_available():
    return (
        sys.platform.startswith("linux")
        and shutil.which("systemctl")
        and Path("/run/systemd/system").is_dir()
    )


def install(settings, foreground):
    if (not foreground and not sys.platform.startswith("linux")) or sys.version_info < (3, 8):
        raise ValueError("Use Linux with Python 3.8+ or connect over SSH.")
    if foreground:
        config, sample = register(settings)
        print("Eden connected. Foreground only. Press Ctrl+C to stop.", flush=True)
        return run(config, sample)
    base, unit, command = layout()
    if not service_available():
        raise ValueError("Use foreground mode or SSH for this host.")
    if base.exists() or base.is_symlink() or unit.exists() or unit.is_symlink():
        raise ValueError("Eden is already installed. No files replaced.")
    service = service_file(base)
    ctl(command, "show", "--property=Version", "--value")
    base.mkdir(mode=0o700, parents=True, exist_ok=False)
    owns_unit = False
    enabled = False
    try:
        unit.parent.mkdir(parents=True, exist_ok=True)
        with unit.open("x") as stream:
            owns_unit = True
            stream.write(service)
        with (base / "observer.pyz").open("xb") as stream:
            stream.write(Path(sys.argv[0]).read_bytes())
        ctl(command, "daemon-reload")
        ctl(command, "enable", UNIT)
        enabled = True
        config, sample = register(settings)
        with (base / "config.json").open("x") as stream:
            json.dump(config, stream)
        ctl(command, "start", UNIT)
    except BaseException:
        if enabled:
            subprocess.run(command + ["disable", "--now", UNIT], timeout=30, check=False)
        if owns_unit:
            unit.unlink(missing_ok=True)
        for file in ("config.json", "observer.pyz"):
            (base / file).unlink(missing_ok=True)
        base.rmdir()
        subprocess.run(command + ["daemon-reload"], timeout=30, check=False)
        raise
    print("Connected to Eden. Health observations every five minutes.")
    if os.geteuid() != 0:
        print("This is a user service. It requires a running user manager to stay online after logout.")
    print('Remove with python3 -I "' + str(base / "observer.pyz") + '" remove')


def main():
    os.umask(0o077)
    mode = sys.argv[1]
    if mode == "run":
        config = json.loads((layout()[0] / "config.json").read_text())
        # The installer has already submitted the first observation.
        run(config, probe.collect(include_labels=config["labels"]))
    elif mode == "remove":
        remove()
    elif mode in ("install", "foreground"):
        install(json.loads(sys.stdin.buffer.read(8192)), mode == "foreground")
    else:
        raise ValueError("Unknown mode.")


if __name__ == "__main__":
    try:
        main()
    except Refused as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        sys.exit(0)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        http.client.HTTPException,
        subprocess.SubprocessError,
    ):
        sys.exit(
            "Eden could not connect. Check the invitation, clock, HTTPS and systemd access. Use foreground mode for systems without systemd. No automatic retries of setup."
        )
