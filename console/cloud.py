"""Small, fixed cloud API clients. A new paid instance always needs a fresh review."""

import base64
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
import hashlib
import http.client
import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from console import hostinger
from console.hostinger import SetupError
from deploy.receiver import VENDORS

# The account, API origin, resource paths, and HTTP methods are bound here.
PROVIDERS = {
    "hetzner": ("api.hetzner.cloud", "/v1/", "servers"),
    "digitalocean": ("api.digitalocean.com", "/v2/", "droplets"),
    "vultr": ("api.vultr.com", "/v2/", "instances"),
}
READS = {
    "hetzner": {
        "regions": ("locations", "locations"),
        "plans": ("server_types", "server_types"),
        "systems": ("images?type=system", "images"),
        "keys": ("ssh_keys", "ssh_keys"),
        "pricing": ("pricing", "pricing"),
    },
    "digitalocean": {
        "regions": ("regions", "regions"),
        "plans": ("sizes", "sizes"),
        "systems": ("images?type=distribution", "images"),
        "keys": ("account/keys", "ssh_keys"),
    },
    "vultr": {
        "regions": ("regions", "regions"),
        "plans": ("plans?type=vc2", "plans"),
        "systems": ("os", "os"),
        "keys": ("ssh-keys", "ssh_keys"),
    },
}
FIELDS = ("plans", "regions", "systems", "keys")


def _request(session, vendor, route, body=None):
    domain, base, create = PROVIDERS[vendor]
    token = hostinger._access(session, vendor)
    if body is not None and route != create:
        raise SetupError("Unknown provider action.")
    conn = http.client.HTTPSConnection(domain, timeout=12)
    try:
        conn.request(
            "POST" if body else "GET",
            base + route,
            json.dumps(body) if body else None,
            {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": "Bearer " + token,
            },
        )
        response = conn.getresponse()
        if response.status not in (200, 201, 202):
            raise ValueError()
        data = response.read(4_000_001)
        if len(data) <= 4_000_000:
            value = json.loads(data)
            if isinstance(value, dict):
                return value
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    if body:
        raise SetupError(
            "Creation was not confirmed. Check your provider account before retrying to avoid duplicate charges."
        )
    raise SetupError("Could not read the cloud catalog. Check the token, permissions and account limits.")


def _list(session, vendor, field):
    resource, attribute = READS[vendor][field]
    if field == "pricing":
        return _request(session, vendor, resource)[attribute]
    output = []
    cursor = None
    for page in range(1, 11):
        params = {"per_page": 50 if vendor == "hetzner" else 100}
        if vendor == "vultr":
            if cursor:
                params["cursor"] = cursor
        else:
            params["page"] = page
        data = _request(session, vendor, resource + ("&" if "?" in resource else "?") + urlencode(params))
        rows = data.get(attribute)
        if not isinstance(rows, list) or any(not isinstance(item, dict) for item in rows):
            raise ValueError()
        output.extend(rows)
        if vendor == "vultr":
            link = data.get("meta", {}).get("links", {}).get("next")
            if not link:
                break
            # Reuse only the opaque cursor. Never follow an API-supplied URL.
            cursor = parse_qs(urlsplit(link).query).get("cursor", [link])[0]
            if len(cursor) > 1024:
                raise ValueError()
        elif vendor == "hetzner":
            if not data.get("meta", {}).get("pagination", {}).get("next_page"):
                break
        elif not data.get("links", {}).get("pages", {}).get("next"):
            break
    else:
        raise SetupError("This account exceeds the console's catalog limit.")
    return output


def _id(value):
    if (
        not isinstance(value, (int, str))
        or isinstance(value, bool)
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,100}", str(value))
    ):
        raise ValueError()
    return str(value)


def _price(value):
    number = Decimal(str(value))
    if not number.is_finite() or not 0 < number <= 100000:
        raise ValueError()
    return number


def _option(identifier, name, **extra):
    return {"id": _id(identifier), "name": hostinger._name(name), **extra}


def _prices(hardware, region, pricing):
    def price(options):
        return next((p for p in options.get("prices", []) if p.get("location") == region), None)

    compute = price(hardware)
    v4 = next((price(o) for o in pricing.get("primary_ips", []) if o["type"] == "ipv4"), None)
    if not v4 or not compute:
        return None
    return _price(compute["price_monthly"]["gross"]) + _price(v4["price_monthly"]["gross"])


def _catalog(session, vendor):
    hostinger._access(session, vendor)
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {field: pool.submit(_list, session, vendor, field) for field in READS[vendor]}
        raw = {field: future.result() for field, future in futures.items()}
    keys = []
    digests = {}
    for k in raw["keys"]:
        public = k.get("public_key") or k.get("ssh_key")
        if not public or not isinstance(public, str):
            continue
        fingerprint = hashlib.sha256(public.strip().encode()).hexdigest()
        keys.append(_option(k["id"], f"{k['name']} · {fingerprint[:10]}"))
        digests[_id(k["id"])] = fingerprint
    locations = []
    for r in raw["regions"]:
        if r.get("available") is False:
            continue
        if vendor == "hetzner":
            code, name = r["name"], r["city"]
        elif vendor == "digitalocean":
            code, name = r["slug"], r["name"]
        else:
            code, name = r["id"], r["city"]
        locations.append(_option(code, f"{name} · {code}"))
    regions = {loc["id"] for loc in locations}
    images = []
    for image in raw["systems"]:
        if image.get("deprecated") or image.get("status", "available") != "available":
            continue
        name = image.get("description") if vendor == "hetzner" else image["name"]
        if vendor == "digitalocean":
            name = image.get("distribution", "") + " " + name
        # Plain Linux distribution images only. No marketplace licenses or custom images.
        if not re.search(r"\b(ubuntu|debian|fedora|alma\s*linux|rocky\s*linux)\b", name or "", re.I):
            continue
        if re.search(r"(gpu|marketplace|application|plesk|cpanel|windows)", name, re.I):
            continue
        arch = image.get("architecture") or image.get("arch") or "x86"
        if arch in ("x64", "amd64", "x86_64"):
            arch = "x86"
        if arch in ("arm64", "aarch64"):
            arch = "arm"
        if arch not in ("x86", "arm"):
            continue
        images.append(
            _option(
                image["id"],
                name,
                arch=arch,
                regions=sorted(regions.intersection(image.get("regions", regions))),
                disk=int(image.get("min_disk_size") or 0),
            )
        )
    plans = []
    prices = raw.get("pricing", {})
    currency = prices.get("currency", "USD")
    if not re.fullmatch("[A-Z]{3}", currency):
        raise ValueError()
    for plan in raw["plans"]:
        if plan.get("available") is False:
            continue
        if vendor == "hetzner":
            identifier = plan["name"]
            current = next((o for o in prices["server_types"] if o["name"] == identifier), None)
            if not current:
                continue
            arch = plan["architecture"]
            cpu, ram = plan["cores"], plan["memory"]
            offered = [
                item["name"]
                for item in plan["locations"]
                if item.get("available") and not item.get("deprecation")
            ]
        elif vendor == "digitalocean":
            identifier = plan["slug"]
            if not identifier.startswith("s-"):
                continue
            arch = "x86"
            cpu, ram = plan["vcpus"], plan["memory"] / 1024
            offered = plan["regions"]
        else:
            identifier = plan["id"]
            if plan.get("type") != "vc2":
                continue
            arch = "x86"
            cpu, ram = plan["vcpu_count"], plan["ram"] / 1024
            offered = plan["locations"]
        quotes = {}
        for place in sorted(regions.intersection(offered)):
            value = (
                _prices(current, place, prices)
                if vendor == "hetzner"
                else _price(plan["price_monthly"] if vendor == "digitalocean" else plan["monthly_cost"])
            )
            if value:
                quotes[place] = format(value, "f")
        if quotes:
            plans.append(
                _option(
                    identifier,
                    f"{identifier} · {cpu} CPU · {ram:g} GB · {plan['disk']} GB SSD",
                    arch=arch,
                    disk=int(plan["disk"]),
                    quotes=quotes,
                )
            )
    valid = [r for r in locations if any(r["id"] in p["quotes"] for p in plans)]
    return {
        "keys": keys,
        "plans": plans,
        "regions": valid,
        "systems": images,
        "currency": currency,
    }, digests


def catalog(session, vendor, private=False):
    if vendor not in PROVIDERS:
        raise SetupError("Choose a supported provider.")
    try:
        data, keys = _catalog(session, vendor)
    except SetupError:
        raise
    except (ValueError, KeyError, AttributeError, TypeError, OverflowError, InvalidOperation):
        raise SetupError("Provider details were incomplete. Check your provider console.") from None
    return (data, keys) if private else data


def plan(session, values):
    vendor = values.get("kind")
    if (
        set(values) != {"kind", "label", "auto", *FIELDS}
        or type(values["auto"]) is not bool
        or not isinstance(values["label"], str)
        or not re.fullmatch("[a-z][a-z0-9-]{0,46}[a-z0-9]", values["label"])
    ):
        raise SetupError("Use a short lowercase hostname with letters, digits and interior hyphens.")
    data, keys = catalog(session, vendor, True)
    options = {
        field: next((item for item in data[field] if item["id"] == values[field]), None) for field in FIELDS
    }
    if not all(options.values()):
        raise SetupError("Reload the catalog. A selection changed.")
    price = options["plans"]["quotes"].get(values["regions"])
    image = options["systems"]
    if (
        not price
        or values["regions"] not in image["regions"]
        or image["arch"] != options["plans"]["arch"]
        or image["disk"] > options["plans"]["disk"]
    ):
        raise SetupError("Choose a compatible location, operating system and plan.")
    selection = {field: {"id": item["id"], "name": item["name"]} for field, item in options.items()}
    return {
        "kind": vendor,
        "label": values["label"],
        "selection": selection,
        "cost": data["currency"] + " " + price.rstrip("0").rstrip(".") + "/month"
        if "." in price
        else data["currency"] + " " + price + "/month",
        "auto": values["auto"],
        "_key": keys[values["keys"]],
        "_values": dict(values),
        "_quote": price,
    }


def activate(session, reviewed, channel, *, before_send=None):
    vendor = reviewed["kind"]
    if plan(session, reviewed["_values"]) != reviewed:
        raise SetupError(
            "Price, plan, location, image or key changed. Review again before creating a server."
        )
    values = reviewed["_values"]
    region, hardware, image, key = (values[k] for k in ("regions", "plans", "systems", "keys"))
    label = reviewed["label"]
    if vendor == "hetzner":
        payload = {
            "name": label,
            "location": region,
            "server_type": hardware,
            "image": int(image),
            "ssh_keys": [int(key)],
            "public_net": {"enable_ipv4": True, "enable_ipv6": True},
        }
    elif vendor == "digitalocean":
        payload = {
            "name": label,
            "region": region,
            "size": hardware,
            "image": int(image),
            "ssh_keys": [int(key)],
        }
    else:
        payload = {
            "label": label,
            "hostname": label,
            "region": region,
            "plan": hardware,
            "os_id": int(image),
            "sshkey_id": [key],
        }
    invite = None
    if reviewed["auto"]:
        invite = channel.issue(label=label, vendor=vendor)
        script = "#!/bin/sh\nset -eu\n" + invite["command"] + "\n"
        payload["user_data"] = base64.b64encode(script.encode()).decode() if vendor == "vultr" else script
    try:
        if before_send:
            before_send()
        result = _request(session, vendor, PROVIDERS[vendor][2], payload)
        identifier = _id(
            result[{"hetzner": "server", "digitalocean": "droplet", "vultr": "instance"}[vendor]]["id"]
        )
    except (ValueError, TypeError, KeyError):
        if invite:
            try:
                channel.discard(invite["id"])
            except (ValueError, OSError, TimeoutError):
                pass
        raise SetupError(
            "Creation was not confirmed. Check "
            + VENDORS[vendor]
            + " before retrying to avoid duplicate charges."
        ) from None
    return {
        "state": "created",
        "reference": identifier,
        "vendor": vendor,
        "label": label,
        "pair": invite["id"] if invite else None,
    }
