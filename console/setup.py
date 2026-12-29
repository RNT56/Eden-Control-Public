"""Two-step local operator setup. Plans live only in the authenticated session."""

import ipaddress
import os
import re
import secrets
import subprocess
import threading
import time

from console import hostinger, cloud, orders
from console.hostinger import SetupError
from deploy import servers, sync, receiver


def capabilities(session, channel=None):
    grant = session.get("provider")
    vendor = grant.vendor if grant and grant.active() else None
    return {
        "vendor": vendor,
        "pairing": bool(channel and channel.enabled()),
        "hostinger": vendor == "hostinger",
        "enabled": os.environ.get("EDEN_SYNC_ENABLED", "1") != "0",
    }


def _identity(label):
    stem = re.sub("[^a-z0-9]+", "-", label.lower()).strip("-")
    if not stem or not stem[0].isalpha():
        stem = "machine-" + stem
    return servers._slug(stem[:43].rstrip("-"))


def validate(project, values, session, channel):
    if not capabilities(session)["enabled"]:
        raise SetupError("This console has server sync disabled.")
    if values.get("kind") == "revoke" and set(values) == {"kind", "host"}:
        entry = next((host for host in channel.hosts() if host["id"] == values["host"]), None)
        if not entry:
            raise SetupError("This device is no longer paired.")
        return {"kind": "revoke", "label": entry["hostname"], "host": entry["id"]}
    if isinstance(values.get("kind"), str) and values["kind"] in cloud.PROVIDERS:
        if values.get("auto") and not channel.enabled():
            raise SetupError("Enable the receiver before requesting automatic enrollment.")
        return cloud.plan(session, values)
    if values.get("kind") == "hostinger":
        return hostinger.plan(session, values)
    if (
        values.get("kind") != "ssh"
        or set(values) != {"kind", "target", "label", "labels"}
        or type(values["labels"]) is not bool
    ):
        raise SetupError("Use an existing remote server or start a purchased VPS.")
    try:
        label = servers._label(values["label"])
    except servers.ProfileError:
        raise SetupError("Enter a display name.") from None
    if len(label) > 48 or any(ord(char) in range(0x202A, 0x202F) for char in label):
        raise SetupError("Choose a shorter display name without directional formatting.")
    name = _identity(label)
    profiles = servers.list_profiles(project)
    if len(profiles) >= servers.MAX_PROFILES:
        raise SetupError("The profile limit has been reached.")
    if name in {"coordinator", "hostinger"} or any(
        p["id"] == name or p["label"].casefold() == label.casefold() for p in profiles
    ):
        raise SetupError("That name is taken. Give this island a distinct name.")
    plan = {"id": name, "label": label, "kind": "ssh", "labels": values["labels"]}
    try:
        target = servers.ssh_target(values["target"])
    except servers.ProfileError:
        raise SetupError(
            "Use one trusted SSH alias or user@host. Do not enter a password or command."
        ) from None
    host = target.split("@")[-1].strip("[]").lower().rstrip(".")
    try:
        address = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        address = None
    if (
        host in {"localhost", "localhost.localdomain"}
        or host.endswith(".localhost")
        or (
            address
            and (
                address.is_loopback
                or address.is_unspecified
                or getattr(address, "ipv4_mapped", None)
                and address.ipv4_mapped.is_loopback
            )
        )
    ):
        raise SetupError("Enter the SSH address of a remote VPS or physical server.")
    if (
        host == sync.SSH_ARGV[-2].split("@")[-1].lower()
        and (project / ".local/coordinator/live.json").is_file()
    ):
        raise SetupError("The coordinator already has an island. Select it from the server list.")
    if any(p.get("target", "").split("@")[-1].strip("[]").lower().rstrip(".") == host for p in profiles):
        raise SetupError("This server already has an island.")
    plan["target"] = target
    return plan


def apply(project, plan, progress, session, channel):
    if plan["kind"] == "revoke":
        channel.discard(plan["host"].removeprefix("server-node-"), revoke=True)
        return {"state": "revoked", "label": plan["label"]}
    if plan["kind"] in orders.VENDORS:
        with orders.dispatch(project, plan) as (before_send, record):
            if plan["kind"] == "hostinger":
                progress("Checking the purchased VPS and requesting initial setup…")
                result = hostinger.activate(session, plan, before_send=before_send)
            else:
                progress("Verifying price, region, operating system and SSH key…")
                result = cloud.activate(session, plan, channel, before_send=before_send)
                record["reference"] = result["reference"]
                if result.get("pair"):
                    session["pending_enrollment"] = result["pair"]
            record["outcome"] = "confirmed"
            return result
    progress("Reading the first observation…")
    try:
        observation = servers._remote(
            {"target": plan["target"], "kind": "ssh", "include_labels": plan["labels"]}
        )
        servers.add(
            project,
            plan["id"],
            plan["label"],
            kind="ssh",
            target=plan["target"],
            include_labels=plan["labels"],
            first_observation=observation,
        )
    except (OSError, TypeError, KeyError, ValueError, subprocess.SubprocessError):
        raise SetupError(
            "Check SSH trust, sign-in without prompts and Python 3.8 or newer on the remote server. No profile was added."
        ) from None
    return {"state": "done", "host": "server-" + plan["id"], "label": plan["label"]}


class Setup:
    def __init__(self, project):
        self.project = project
        self.channel = receiver.Channel(project)
        self.lock = threading.Lock()
        self.busy = False
        self.hold_until = 0
        self.hold_deadline = 0
        self.generation = 0

    def held(self):
        # Caller holds self.lock. Bound the hold across wall-clock changes.
        if self.hold_until and (time.time() >= self.hold_until or time.monotonic() >= self.hold_deadline):
            self.hold_until = self.hold_deadline = 0
            self.generation += 1
        return self.hold_until

    def check_hold(self, kind):
        if kind != "revoke" and self.held():
            raise SetupError("New server setup is paused. Open the shield to review the hold.")

    def request(self, session, payload):
        action = payload.get("action")
        if action in ("invite", "watch", "cancel") and capabilities(session)["enabled"]:
            try:
                if action == "invite" and set(payload) - {"threats"} == {
                    "action",
                    "label",
                    "mode",
                    "labels",
                    "vendor",
                }:
                    with self.lock:
                        self.check_hold("invite")
                        generation = self.generation
                    previous = session.get("pending_enrollment")
                    if previous and self.channel.status(previous)["state"] == "waiting":
                        raise SetupError(
                            "An invitation is already waiting. Cancel it before requesting a new one."
                        )
                    with self.lock:
                        self.check_hold("invite")
                        if self.generation != generation:
                            raise SetupError("Review this invitation again.")
                    invitation = self.channel.issue(
                        payload["label"],
                        payload["labels"],
                        payload["mode"],
                        payload["vendor"],
                        payload.get("threats", False),
                    )
                    session["pending_enrollment"] = invitation["id"]
                    return invitation
                if (
                    action in ("watch", "cancel")
                    and set(payload) == {"action", "id"}
                    and isinstance(payload["id"], str)
                    and payload["id"] == session.get("pending_enrollment")
                ):
                    if action == "watch":
                        state = self.channel.status(payload["id"])
                        if state["state"] != "waiting":
                            session.pop("pending_enrollment", None)
                        return state
                    self.channel.discard(payload["id"])
                    session.pop("pending_enrollment", None)
                    return {"state": "cancelled"}
            except receiver.ReceiverError as error:
                raise SetupError(str(error)) from None
            except receiver.TRANSPORT_ERRORS:
                raise SetupError("Check the receiver and its private SSH connection.") from None
            raise SetupError("Review this invitation in its original session.")
        if action == "disconnect" and set(payload) == {"action"}:
            grant = session.pop("provider", None)
            if grant:
                grant.close()
            return capabilities(session, self.channel)
        if (
            action == "catalog"
            and set(payload) == {"action", "vendor"}
            and capabilities(session)["enabled"]
        ):
            if not isinstance(payload["vendor"], str):
                raise SetupError("Choose a provider.")
            return cloud.catalog(session, payload["vendor"])
        if action == "catalog" and set(payload) == {"action"} and capabilities(session)["enabled"]:
            return hostinger.catalog(session)
        if (
            action == "review"
            and set(payload) == {"action", "values"}
            and isinstance(payload["values"], dict)
        ):
            with self.lock:
                self.check_hold(payload["values"].get("kind"))
                generation = self.generation
            plan = validate(self.project, payload["values"], session, self.channel)
        else:
            plan = None
        with self.lock:
            if action == "reconcile":
                if self.busy or not capabilities(session)["enabled"]:
                    raise SetupError("Setup is not available for review yet.")
                result = orders.reconcile(self.project, payload)
                self.generation += 1
                session.pop("setup_plan", None)
                session.pop("setup_result", None)
                return result
            if action == "status" and set(payload) == {"action"}:
                result = dict(session.get("setup_result", {"state": "idle"}))
                try:
                    history = orders.history(self.project)
                    if history:
                        result["operations"] = history
                except (OSError, ValueError, TypeError, KeyError):
                    result["history_unavailable"] = True
                if session.get("pending_enrollment") and self.channel.enabled():
                    result["pending"] = session["pending_enrollment"]
                return result
            if plan:
                self.check_hold(plan["kind"])
                if plan["kind"] in orders.VENDORS:
                    orders.check(orders.history(self.project), plan["kind"])
                if plan["kind"] != "revoke" and self.generation != generation:
                    raise SetupError("Return to setup and review the plan again.")
                if self.busy:
                    raise SetupError("Another setup is running. Please wait for it to finish.")
                ticket = secrets.token_urlsafe(24)
                session["setup_plan"] = (ticket, time.monotonic() + 180, plan, self.generation)
                return {
                    "state": "review",
                    "ticket": ticket,
                    "plan": {k: v for k, v in plan.items() if not k.startswith("_")},
                }
            if action == "confirm" and set(payload) in (
                {"action", "ticket"},
                {"action", "ticket", "charge"},
            ):
                record = session.pop("setup_plan", None)
                if (
                    self.busy
                    or not record
                    or type(payload["ticket"]) is not str
                    or not payload["ticket"].isascii()
                    or not secrets.compare_digest(record[0], payload["ticket"])
                    or time.monotonic() > record[1]
                    or not capabilities(session)["enabled"]
                ):
                    raise SetupError("Return to setup and review the plan again.")
                plan = record[2]
                self.check_hold(plan["kind"])
                if plan["kind"] != "revoke" and self.generation != record[3]:
                    raise SetupError("Setup was paused. Return to setup and review the plan again.")
                if plan["kind"] in cloud.PROVIDERS:
                    if payload.get("charge") != plan["label"]:
                        raise SetupError("Enter the reviewed hostname to confirm the new charges.")
                elif "charge" in payload:
                    raise SetupError("Review the plan again.")
                if plan["kind"] in orders.VENDORS:
                    orders.check(orders.history(self.project), plan["kind"])
                    self.generation += 1
                self.busy = True
                session["setup_result"] = {
                    "state": "starting",
                    "message": "Preparing " + plan["label"] + "…",
                }
                threading.Thread(target=self._perform, args=(session, plan), daemon=True).start()
                return dict(session["setup_result"])
            raise SetupError("Unknown setup operation.")

    def _perform(self, session, plan):
        def progress(message):
            with self.lock:
                session["setup_result"] = {"state": "starting", "message": message}

        try:
            result = apply(self.project, plan, progress, session, self.channel)
        except (SetupError, receiver.ReceiverError) as error:
            result = {"state": "failed", "message": str(error)}
        except Exception:
            result = {
                "state": "failed",
                "message": "Setup was interrupted. Check existing machines before retrying.",
            }
        with self.lock:
            self.busy = False
            session["setup_result"] = result
