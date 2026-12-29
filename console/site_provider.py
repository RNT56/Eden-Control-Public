"""Provider calls limited to reviewed site bindings. Never pass browser-supplied commands."""

from pathlib import Path
import re

from console import netlify
from deploy import servers, site_services, threat_install

NETLIFY = netlify.SITE_IDS


def _vps(root, key, target=None, expected=None):
    if (
        key not in site_services.SERVICES
        or not servers.read_record(root / ".local/coordinator/installed/release.json", 128 * 1024)[
            "canary_id"
        ]
    ):
        raise ValueError("Missing operator installation")
    # Send only the operator-reviewed service list for this one project.
    source = (
        Path(site_services.__file__)
        .read_text()
        .replace(
            "from adapters.settings import SERVICES",
            f"SERVICES = {{ {key!r}: {site_services.SERVICES[key]!r} }}",
        )
    )
    source += f"\nimport json\nprint(json.dumps(operate({key!r}, {target!r}, {expected!r})))\n"
    base = threat_install.ssh()
    args = ["/usr/bin/ssh", *base[1:-2], "-S", "none", *base[-2:], "/usr/bin/python3 -I -B -"]
    rows = servers._exchange(args, source.encode(), 60 if target else 19, 4096)
    names = [f"{project}-{service}-1" for project, service in site_services.SERVICES[key]]
    if (
        not isinstance(rows, list)
        or [r["name"] for r in rows] != names
        or any(not re.fullmatch("[a-f0-9]{64}", r["id"]) for r in rows)
    ):
        raise ValueError("Unexpected service identity")
    status = "unknown"
    if all(r["state"] == "exited" for r in rows):
        status = "offline"
    elif all(r["state"] == "running" and r["health"] == "healthy" for r in rows):
        status = "online"
    return dict(services=rows, status=status)


def inspect(root, key):
    if key in NETLIFY:
        return netlify.inspect(key)
    return _vps(root, key)


def change(root, key, target, expected):
    if (
        target not in ("online", "offline")
        or expected["status"] != {"online": "offline", "offline": "online"}[target]
    ):
        raise ValueError("Invalid change")
    if key in NETLIFY:
        netlify.change(key, target, expected)
    else:
        _vps(root, key, target, expected["services"])


def identity(record):
    if "services" in record:
        return [r["id"] for r in record["services"]]
    return [record["id"], record["deployment"]]
