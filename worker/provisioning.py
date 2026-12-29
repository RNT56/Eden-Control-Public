"""Render external-host launch files without installing or contacting anything."""

from __future__ import annotations

import re

from .runner import PolicyError


def render_launchers(config_digest: str) -> dict[str, str]:
    if not re.fullmatch(r"[a-f0-9]{64}", config_digest):
        raise PolicyError("a reviewed supervisor configuration digest is required")
    launcher = f'''#!/usr/bin/python3 -I
import sys
sys.path.insert(0, "/opt/eden-control")
from worker.supervisor import main
if sys.argv[1:] not in ([], ["--reap-expired"]):
    raise SystemExit("unsupported supervisor operation")
main(["--config", "/etc/eden-worker/config.json", "--digest", "{config_digest}", *sys.argv[1:]])
'''
    service = """[Unit]
Description=Remove expired Eden worker virtual machines

[Service]
Type=oneshot
ExecStart=/usr/local/libexec/eden-worker-supervisor --reap-expired
NoNewPrivileges=yes
RestrictSUIDSGID=yes
LockPersonality=yes
"""
    timer = """[Unit]
Description=Check Eden worker expiry every thirty seconds

[Timer]
OnBootSec=30s
OnUnitActiveSec=30s
AccuracySec=1s
Unit=eden-worker-reaper.service

[Install]
WantedBy=timers.target
"""
    return {
        "eden-worker-supervisor": launcher,
        "eden-worker-reaper.service": service,
        "eden-worker-reaper.timer": timer,
    }
