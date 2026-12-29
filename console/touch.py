"""Touch ID approval boundary. No biometric material or provider credentials leave the Mac."""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import threading
import time

from deploy import secure, servers
from deploy.attestation import canonical, digest

ROOT = secure.ROOT
SERIAL = threading.Lock()


class Refused(ValueError):
    pass


def build():
    if sys.platform != "darwin":
        raise Refused("Touch ID requires the paired Mac.")
    root = secure.directory()
    secure.private(root)
    src = ROOT / "console/TouchID.swift"
    with tempfile.TemporaryDirectory(dir=root) as work:
        binary = Path(work) / "eden-touch"
        subprocess.run(
            [
                "/usr/bin/swiftc",
                "-O",
                "-module-cache-path",
                str(root / "swift-cache"),
                str(src),
                "-o",
                str(binary),
            ],
            timeout=120,
            check=True,
        )
        binary.chmod(0o700)
        os.replace(binary, root / "eden-touch")
    return native(ROOT, "check", {})


def native(project, mode, values):
    binary = secure.directory(project) / "eden-touch"
    info = binary.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise Refused("Rebuild the Touch ID helper from a trusted checkout.")
    try:
        job = subprocess.run(
            [str(binary), mode], input=canonical(values), capture_output=True, timeout=36, check=True
        )
    except subprocess.SubprocessError:
        raise Refused("Touch ID was cancelled or unavailable. No action was approved.") from None
    if len(job.stdout) > 8192:
        raise ValueError()
    return json.loads(job.stdout)


def paired(project):
    root = secure.directory(project)
    device = servers.read_record(root / "device.json", 8192)
    if (
        device["realm"] != secure.receipt(project)["realm"]
        or device["id"] != digest(device["pem"].encode())
        or not isinstance(device["wrapped"], str)
    ):
        raise ValueError()
    return device


def status(project: Path) -> str:
    if not secure.configured(project):
        return "unconfigured"
    try:
        paired(project)
        return "paired"
    except (ValueError, OSError, KeyError, TypeError):
        return "enrollment-required"


def enroll():
    realm = secure.receipt()["realm"]
    path = secure.directory() / "device.json"
    if os.path.lexists(path):
        paired(ROOT)
        return
    if not sys.stdin.isatty():
        raise Refused("Use Eden-Touch-ID.command in Terminal.")
    print("Pair this Mac with the registered coordinator.")
    print("Touch ID protects your signing key. Only the public key is registered on the VPS.")
    print("You will be asked to approve enrollment, then a harmless signature test.")
    if input("Type PAIR to continue  ").strip() != "PAIR":
        raise Refused("Enrollment cancelled.")
    challenge = base64.b64encode(secrets.token_bytes(32)).decode()
    key = native(ROOT, "enroll", dict(label="Pair this Mac with the Eden coordinator", message=challenge))
    device = dict(id=digest(key["pem"].encode()), realm=realm, pem=key["pem"], wrapped=key["wrapped"])
    response = secure.admin("register", device=device["id"], realm=realm, pem=device["pem"])
    if response != {"registered": True}:
        raise Refused("Server registration was not confirmed.")
    servers.write_record(path, device)


def authorize(project, action, scope, label):
    root = secure.directory(project)
    try:
        identity = paired(project)
    except (OSError, ValueError, TypeError, KeyError):
        raise Refused("Pair this Mac using Eden-Touch-ID.command before approving changes.") from None
    if not SERIAL.acquire(blocking=False):
        raise Refused("Another approval is in progress.")
    try:
        label = re.sub(r"[^a-zA-Z0-9_ .,+/@-]", "?", label)[:220]
        intent = digest(canonical({"scope": scope, "label": label}))
        msg = dict(
            v="eden-approval/1",
            device=identity["id"],
            realm=identity["realm"],
            nonce=secrets.token_hex(32),
            at=int(time.time()),
            action=action,
            intent=intent,
        )
        result = native(
            project,
            "sign",
            dict(
                label=label + " / " + intent[:10],
                wrapped=identity["wrapped"],
                message=base64.b64encode(canonical(msg)).decode(),
            ),
        )
        if result["pem"] != identity["pem"]:
            raise Refused("Device identity changed.")
        body = canonical(dict(message=msg, signature=result["signature"]))
        ack = secure.read(project, "approve", body=body + b"\n")
        if (
            ack.get("accepted") is not True
            or not secure.HEX.fullmatch(ack["prior"])
            or ack["chain"] != digest(ack["prior"].encode() + body)
            or not -5 <= time.time() - msg["at"] <= 45
        ):
            raise Refused("The coordinator did not confirm the approval.")
        servers.write_record(
            root / "checkpoint.json",
            {"head": ack["chain"], "at": msg["at"], "action": action, "intent": intent},
        )
    finally:
        SERIAL.release()


def decision(route, payload, session):
    """Build the signed intent from the server's review record, never from button text."""
    op = payload.get("action")
    if route == "/api/action" and op not in ("emergency-stop", "pause", "dry-run"):
        return (
            "action",
            payload,
            "Mission "
            + str(op)
            + " "
            + str(payload.get("mission_id", ""))
            + " "
            + str(payload.get("stage", "")),
        )
    if route == "/api/threats" and op in ("clear", "disable"):
        return "threats", payload, str(op) + " local monitoring for " + str(payload.get("host", ""))
    if route == "/api/servers" and op == "reconcile":
        return "servers", payload, "Record provider outcome for " + str(payload.get("label", ""))
    if route == "/api/servers" and op == "invite":
        return "servers", payload, "Issue enrollment for " + str(payload.get("label", ""))
    if op != "confirm":
        return
    field = {
        "/api/mitigation": "mitigation",
        "/api/response": "response_plan",
        "/api/servers": "setup_plan",
    }.get(route)
    if not field:
        return
    record = session.get(field)
    if not record or record[0] != payload.get("ticket") or record[1] <= time.monotonic():
        raise Refused("This approval expired. Review it again.")
    if field == "setup_plan":
        plan = record[2]
        scope = {k: v for k, v in plan.items() if not k.startswith("_")}
        label = "Server setup " + str(plan["kind"]) + " " + str(plan["label"])
    elif field == "response_plan":
        if record[3] in ("normal", "release"):
            return
        scope = {"host": record[2], "change": record[3]}
        label = "Temporary " + record[3] + " for " + record[2]
    else:
        _, _, _, slot, change, kind, fp = record
        plans = [slot.plans[k].brief() for k in fp[2]]
        scope = dict(
            host=slot.key,
            revision=slot.revision,
            kind=kind,
            change=change,
            plans=plans,
            binding=slot.binding,
        )
        label = change + " " + slot.key + " " + ", ".join(p["kind"] + " " + p["target"] for p in plans)
    return route.split("/")[-1], dict(review=scope, confirmation=payload), label


def gate(project, route, payload, session):
    try:
        decision_data = decision(route, payload, session)
        if decision_data:
            authorize(project, *decision_data)
            if decision(route, payload, session) != decision_data:
                raise Refused("Approval scope changed. Review it again.")
    except Refused:
        raise
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        subprocess.SubprocessError,
        AttributeError,
        IndexError,
    ):
        raise Refused(
            "Could not verify a fresh Touch ID approval on the coordinator. No change was dispatched."
        ) from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "pair", "test"))
    op = parser.parse_args().action
    if op != "test":
        capabilities = build()
        print("Touch ID", capabilities["touchID"], "· Secure Enclave", capabilities["secureEnclave"])
        if op == "check":
            return
        if set(capabilities.values()) != {"yes"}:
            raise Refused("Check Touch ID and your enrolled fingerprints in System Settings.")
        enroll()
    authorize(ROOT, "device", {"test": True}, "Verify pairing only. No infrastructure changes")
    print("The coordinator verified this Mac’s Touch ID signature. Pairing complete.")


if __name__ == "__main__":
    try:
        main()
    except Refused as e:
        sys.exit(str(e))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        sys.exit("Pairing could not be verified. Check your private operator connection and try again.")
