"""Local security tools. Routine status uses only the restricted observer route."""

from pathlib import Path
import subprocess
import sys
import time

from console import touch
from deploy import secure, servers


def overview():
    route = secure.receipt()
    health = secure.test_route(route)
    print("Eden Control · Coordinator")
    print("Restricted SSH  ·  " + ("private address" if route.get("private") else "original address"))
    print(
        "VPS observer  · ", health["uptime"] // 60, "minutes online  · ", health["containers"], "workloads"
    )
    print(
        "Dashboard  · ",
        health["observer"],
        " ·  private reader",
        "connected" if health["reader"] else "unavailable",
    )
    print("Touch ID on this Mac  · ", touch.status(secure.ROOT))
    file = secure.directory() / "checkpoint.json"
    if file.exists():
        stamp = servers.read_record(file, 4096)["at"]
        print("Latest signed receipt  · ", time.strftime("%d %b %Y %H:%M UTC", time.gmtime(stamp)))
    print("Open the shield for individual log sources. Existing administrator access remains separate.")


def devices():
    realm = secure.receipt()["realm"]
    current = touch.paired(secure.ROOT)["id"] if touch.status(secure.ROOT) == "paired" else None
    ids = secure.admin("devices", realm=realm)["devices"]
    for key, active in ids:
        if not secure.HEX.fullmatch(key) or type(active) is not bool:
            raise ValueError()
        print(key[:16], "·", "enabled" if active else "revoked", "· this Mac" if key == current else "")
    print("Revocation blocks future signatures. It leaves SSH access and any active operation unchanged.")
    value = input("Type REVOKE followed by the device prefix, or press Return to exit  ").strip()
    if not value:
        return
    matches = [key for key, active in ids if active and value == "REVOKE " + key[:16]]
    if len(matches) != 1:
        raise ValueError()
    if matches[0] == current and input("Type THIS MAC to revoke the current signing key  ") != "THIS MAC":
        return
    if secure.admin("revoke", realm=realm, device=matches[0]) != {"revoked": True}:
        raise ValueError()
    print("Signing key revoked. Retain its public record for audit verification.")


def main():
    if not sys.stdin.isatty():
        raise ValueError()
    try:
        overview()
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print("Observer unavailable. Your independent administrator route may still be available.")
    print("\n1  Test Touch ID with an approval that changes no infrastructure")
    print("2  Check signed history using administrator SSH")
    print("3  List or revoke signing devices using administrator SSH")
    print("4  Compare independent recovery access using administrator SSH")
    choice = input("Choose a number, or press Return to close  ").strip()
    if choice == "1":
        touch.authorize(
            Path(secure.ROOT), "device", {"test": True}, "Test device only. No infrastructure changes"
        )
        print("Coordinator recorded the signed test.")
    elif choice == "2":
        result = secure.audit()
        print("Verified", result["count"], "signed approvals. Check the actual outcomes separately.")
    elif choice == "3":
        devices()
    elif choice == "4":
        result = secure.recovery()
        print(
            "Same boot confirmed. Keep the independent session open."
            if result["same_boot"]
            else "Boot mismatch. Preserve current access."
        )


if __name__ == "__main__":
    try:
        main()
    except touch.Refused as error:
        sys.exit(str(error))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, EOFError):
        sys.exit("Check the registered route and device. The result was not verified.")
