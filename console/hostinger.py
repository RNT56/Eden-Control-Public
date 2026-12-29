"""Opt-in initial setup of existing Hostinger subscriptions. No purchase or reinstall endpoint."""

import hashlib
import http.client
import json
import re
import threading
import time


class SetupError(ValueError):
    """Fixed recovery messages only. Do not return credentials or provider replies."""


class Grant:
    """Short-lived capability passed only over Eden's existing private Unix socket."""

    lifetime = 15 * 60

    def __init__(self, value, vendor="hostinger"):
        self.vendor = vendor
        if not isinstance(value, str) or not re.fullmatch(r"[!-~]{12,2048}", value):
            raise SetupError("Check the provider token format.")
        self._value = value
        self.expires = time.monotonic() + self.lifetime
        self.timer = threading.Timer(self.lifetime, self.close)
        self.timer.daemon = True
        self.timer.start()

    def close(self):
        self._value = None
        self.timer.cancel()

    def active(self):
        return bool(self._value and time.monotonic() < self.expires)

    def access(self):
        value = self._value
        if not self.active():
            raise SetupError("Provider access expired. Reopen Eden-Cloud.command.")
        return value


def _access(session, vendor="hostinger"):
    grant = session.get("provider")
    if grant is None or grant.vendor != vendor:
        raise SetupError("Open Eden-Cloud.command and select this provider to continue.")
    return grant.access()


def _request(access, resource, values=None):
    connection = http.client.HTTPSConnection("developers.hostinger.com", timeout=12)
    try:
        headers = {"Authorization": "Bearer " + access, "Accept": "application/json"}
        body = None
        if values is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(values)
        connection.request("POST" if body else "GET", "/api/vps/v1/" + resource, body, headers)
        response = connection.getresponse()
        if response.status not in (200, 201, 202):
            raise ValueError("provider rejected request")
        if body:
            return None
        data = response.read(2_000_001)
        if len(data) <= 2_000_000:
            return json.loads(data)
    except (ValueError, OSError, http.client.HTTPException, RecursionError):
        pass
    finally:
        connection.close()
    if body:
        raise SetupError("Setup was not confirmed. Check this VPS in hPanel before trying again.")
    raise SetupError("Could not read the Hostinger account. Check the API connection or open hPanel.")


def _rows(values):
    if (
        not isinstance(values, list)
        or len(values) > 4096
        or any(not isinstance(v, dict) or type(v.get("id")) is not int or v["id"] <= 0 for v in values)
    ):
        raise SetupError("Unexpected Hostinger reply. Check the account in hPanel.")
    return values


def _name(value):
    return re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", str(value or ""))[:100].strip()


def _read(access):
    catalog = {"plans": [], "regions": [], "systems": [], "keys": []}
    material = {}
    for vm in _rows(_request(access, "virtual-machines")):
        if vm.get("state") == "initial" and not vm.get("actions_lock"):
            catalog["plans"].append(
                {
                    "id": vm["id"],
                    "name": f"{_name(vm.get('plan')) or 'VPS'} · #{vm['id']}",
                    "hostname": _name(vm.get("hostname")),
                }
            )
    if not catalog["plans"]:
        return catalog, material
    for dc in _rows(_request(access, "data-centers")):
        name = " · ".join(
            filter(None, [_name(dc.get("city") or dc.get("name")), _name(dc.get("location")).upper()])
        )
        if name:
            catalog["regions"].append({"id": dc["id"], "name": name})
    for image in _rows(_request(access, "templates")):
        name = _name(image.get("name"))
        if name:
            catalog["systems"].append({"id": image["id"], "name": name})
    # Only key references leave the operator process. Do not follow provider URLs.
    for page in range(1, 6):
        result = _request(access, "public-keys?page=" + str(page))
        if not isinstance(result, dict):
            raise SetupError("Check your saved SSH keys in hPanel.")
        for item in _rows(result.get("data")):
            key = item.get("key")
            if isinstance(key, str) and 0 < len(key) <= 16384 and "\n" not in key.strip():
                material[item["id"]] = key.strip()
                catalog["keys"].append(
                    {"id": item["id"], "name": f"{_name(item.get('name'))} · #{item['id']}"}
                )
        meta = result.get("meta") or {}
        if not isinstance(meta, dict) or type(meta.get("last_page", 1)) is not int:
            raise SetupError("Could not read the public key list. Check hPanel.")
        if page >= meta.get("last_page", 1):
            break
    return catalog, material


def catalog(session):
    return _read(_access(session))[0]


def _pick(access, values):
    choices, keys = _read(access)
    selection = {}
    for field, options in choices.items():
        value = values.get(field)
        option = next((row for row in options if row["id"] == value), None)
        if type(value) is not int or option is None:
            raise SetupError(
                "That VPS or setup option is no longer available. Reload the Hostinger choices."
            )
        selection[field] = option
    return selection, keys[values["keys"]]


def plan(session, values):
    if set(values) != {"kind", "plans", "systems", "keys", "regions"}:
        raise SetupError("Choose the VPS, region, operating system and saved SSH key.")
    selection, key = _pick(_access(session), values)
    return {
        "kind": "hostinger",
        "label": selection["plans"]["name"],
        "selection": selection,
        "_key_digest": hashlib.sha256(key.encode()).hexdigest(),
    }


def activate(session, reviewed, *, before_send=None):
    access = _access(session)
    choices = reviewed["selection"]
    ids = {field: value["id"] for field, value in choices.items()}
    current, key = _pick(access, ids)
    if current != choices or hashlib.sha256(key.encode()).hexdigest() != reviewed["_key_digest"]:
        raise SetupError("The provider details changed. Review the VPS and key again.")
    access = _access(session)
    if before_send:
        before_send()
    _request(
        access,
        f"virtual-machines/{ids['plans']}/setup",
        {"template_id": ids["systems"], "data_center_id": ids["regions"], "ssh_keys": [key]},
    )
    return {"state": "provisioned", "hostname": current["plans"]["hostname"], "label": reviewed["label"]}
