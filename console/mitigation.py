"""Reviewed, bounded island responses for explicitly enrolled Linux servers.

One in-memory slot per registration. The HTTP handler never waits for SSH.
A new connection verifies every lease. Only the server can keep a timer alive
after the console exits, and its maximum duration is independent of the client.
"""

from dataclasses import dataclass, field
import json
import os
import re
import secrets
import threading
import time

from deploy import servers, sync, threats
from deploy.ssh_cooldown import HEX, HOLDS, KINDS, proposed, valid_target

REVIEW = 60
READY = 120
AUTO = 3600
VERIFY = 10
COMMAND = "/usr/bin/python3 -I -B /usr/local/sbin/eden-ssh-cooldown forward"
ERRORS = threats.ERRORS
BUSY = ("applying", "verifying", "active", "orphan")
IDLE = ("ready", "restored", "expired", "blocked", "unknown", "drift", "stopped")


def exchange(target, payload):
    argv = (
        *sync.SSH_ARGV[:-2],
        "-T",
        "-S",
        "none",
        "-o",
        "ControlMaster=no",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "PermitLocalCommand=no",
        "-o",
        "ConnectionAttempts=1",
        "--",
        servers.ssh_target(target),
        COMMAND,
    )
    return servers._exchange(argv, json.dumps(payload).encode() + b"\n", 20, max_output=1024)


def checked(reply, kind="ssh"):
    if (
        type(reply) is not dict
        or set(reply) != {"binding", "before", "bans", "auto", "lease", "remaining"}
        or type(reply["binding"]) is not str
        or not HEX.fullmatch(reply["binding"])
        or type(reply["before"]) is not int
        or type(reply["auto"]) is not bool
        or type(reply["bans"]) is not bool
        or type(reply["remaining"]) is not int
        or type(reply["lease"]) is not str
        or not (
            reply["lease"] == ""
            and reply["remaining"] == 0
            or HEX.fullmatch(reply["lease"])
            and 0 < reply["remaining"] <= 900
        )
    ):
        raise ValueError()
    if kind in HOLDS:
        if reply["before"] != 0 or reply["bans"]:
            raise ValueError()
    else:
        proposed(reply["before"], kind)
    return reply


PRIORITY = ("login", "sudo", "ssh", "web", "rate", "firewall", "bans")


def requirements(kind):
    if kind in HOLDS:
        return {0}
    return {0, 2, threats.probe.ROUTE[KINDS.index(kind)]}


def coverage_ok(row, kind):
    return (
        row["state"] == "live"
        and not row["limited"]
        and all(row["coverage"][i] >= 2 for i in requirements(kind))
    )


def reliable(row, kind="ssh"):
    if not coverage_ok(row, kind):
        return False
    if row["counts"][6]:
        return kind == "login"
    if row["counts"][3] >= threats.HIGH[3]:
        return kind in HOLDS
    return True


def incident(row, kind="ssh"):
    index = KINDS.index(kind)
    return (
        reliable(row, kind)
        and row["counts"][index] >= threats.HIGH[index]
        and (kind in HOLDS or row["counts"][2] > 0)
    )


@dataclass(frozen=True)
class Plan:
    kind: str
    target: str
    before: int
    bans: bool
    auto: bool

    def __post_init__(self):
        if (
            not valid_target(self.kind, self.target)
            or type(self.before) is not int
            or type(self.bans) is not bool
            or type(self.auto) is not bool
        ):
            raise ValueError()
        if self.kind in HOLDS:
            if self.before != 0 or self.bans:
                raise ValueError()
        else:
            proposed(self.before, self.kind)

    @property
    def after(self):
        return 0 if self.kind in HOLDS else proposed(self.before, self.kind)

    def brief(self):
        return dict(kind=self.kind, target=self.target, before=self.before, after=self.after)

    def view(self, row, ready):
        allowed = ready and reliable(row, self.kind)
        active = self.kind in HOLDS or self.bans
        return dict(
            **self.brief(),
            bans=self.bans,
            auto=self.auto,
            coverage=coverage_ok(row, self.kind),
            safe=allowed,
            can_arm=allowed and self.auto,
            can_apply=allowed and active and incident(row, self.kind),
        )


def read_survey(reply):
    """Reject extra metadata, malformed plans and mismatched active leases."""
    if type(reply) is not dict:
        raise ValueError()
    if "plans" not in reply:
        # A first-generation installation can only ever authorize sshd.
        checked(reply)
        plans = {"ssh": Plan("ssh", "sshd", reply["before"], reply["bans"], reply["auto"])}
        return plans, (), "ssh" if reply["lease"] else "", False
    if (
        set(reply) != {"binding", "plans", "unavailable", "selected", "lease", "remaining"}
        or type(reply["plans"]) is not dict
        or type(reply["unavailable"]) is not list
        or type(reply["binding"]) is not str
        or not HEX.fullmatch(reply["binding"])
        or type(reply["lease"]) is not str
        or type(reply["remaining"]) is not int
        or type(reply["selected"]) is not str
    ):
        raise ValueError()
    plans = {}
    for kind, raw in reply["plans"].items():
        if type(raw) is not list or len(raw) != 4:
            raise ValueError()
        plans[kind] = Plan(kind, *raw)
    unavailable = tuple(reply["unavailable"])
    if (
        any(k not in KINDS or k in plans for k in unavailable)
        or len(set(unavailable)) != len(unavailable)
        or not (plans or unavailable)
    ):
        raise ValueError()
    selected = reply["selected"]
    if selected:
        if (
            list(plans) != [selected]
            or not HEX.fullmatch(reply["lease"])
            or not 0 < reply["remaining"] <= 900
        ):
            raise ValueError()
    elif reply["lease"] or reply["remaining"]:
        raise ValueError()
    return plans, unavailable, selected, True


def healthy(host):
    now = time.time()
    fleet = host.get("fleet") or {}
    family = (host.get("system") or {}).get("family")
    return (
        host.get("health") == "healthy"
        and host.get("source") not in ("offline", "paired")
        and (
            family == "Linux"
            or not family
            and re.fullmatch(
                "linux|ubuntu|debian|raspbian|alpine|fedora|centos|rocky", host.get("system_name", ""), re.I
            )
        )
        and fleet.get("complete") is True
        and all(type(t) is int and now - 900 <= t <= now + 5 for t in (host.get("at"), fleet.get("at")))
    )


@dataclass
class Slot:
    key: str
    spec: tuple
    revision: str = field(default_factory=lambda: secrets.token_hex(12))
    state: str = "checking"
    binding: str = ""
    plans: dict = field(default_factory=dict)
    unavailable: tuple = ()
    modern: bool = False
    kind: str = ""
    chosen: tuple = ()
    progress: dict = field(default_factory=dict)
    baseline: int = 0
    applied_at: int = 0
    mode: str = ""
    lease: str = ""
    checked_at: int = 0
    until: int = 0
    deadline: float = 0
    due: float = 0
    lifetime: object = None
    coverage: tuple = ()
    last: int = 0
    streak: int = 0
    reconnects: int = 0
    running: bool = False
    stop: bool = False

    def expired(self):
        return time.monotonic() >= self.deadline or time.time() >= self.until

    def duration(self, seconds):
        self.until = int(time.time()) + seconds
        self.deadline = time.monotonic() + seconds

    def view(self, row):
        ready = self.state == "ready" and not self.expired()
        plans = {k: self.plans[k].view(row, ready) for k in PRIORITY if k in self.plans}
        recommended = next((k for k, p in plans.items() if p["can_apply"]), None)
        if not recommended and row["state"] == "live":
            recommended = next(
                (k for k in plans if row["counts"][KINDS.index(k)] >= threats.HIGH[KINDS.index(k)]), None
            )
        kind = self.kind or recommended or ("ssh" if "ssh" in plans else next(iter(plans), ""))
        focus = plans.get(kind, {})
        return dict(
            state="expired" if self.state == "ready" and not ready else self.state,
            revision=self.revision,
            kind=kind,
            plans=plans,
            unavailable=list(self.unavailable),
            chosen=list(self.chosen),
            progress=dict(self.progress),
            baseline=self.baseline,
            applied_at=self.applied_at,
            before=focus.get("before", 0),
            after=focus.get("after", 0),
            checked_at=self.checked_at,
            until=self.until,
            mode=self.mode,
            streak=self.streak,
            auto=focus.get("auto", False),
            bans=focus.get("bans", False),
            stopping=self.stop,
            can_apply=focus.get("can_apply", False),
            can_arm=focus.get("can_arm", False),
        )


class Mitigations:
    def __init__(self, monitor, inventory):
        self.monitor = monitor
        self.inventory = inventory
        self.slots = {}
        self.enabled = monitor.allowed and os.environ.get("EDEN_MITIGATIONS_ENABLED", "1") != "0"
        self.lock = monitor.lock

    def decorate(self, data):
        if not self.enabled or not data.get("allowed"):
            return
        with self.lock:
            for key, spec in self.monitor.candidates().items():
                row = data["hosts"].get(key)
                if not spec[1] or not row:
                    continue
                slot = self.slots.get(key)
                row["defense"] = slot.view(row) if slot and spec == slot.spec else {"state": "idle"}

    def _registered(self, slot):
        if (
            not self.enabled
            or not self.monitor.allowed
            or not self.monitor.readable
            or self.slots.get(slot.key) is not slot
            or self.monitor.candidates().get(slot.key) != slot.spec
        ):
            raise ValueError()

    def _reading(self, slot, *, kinds=None, require_incident=False, inventory=True):
        self._registered(slot)
        if self.monitor.choices.get(slot.key) != slot.spec[0]:
            raise ValueError()
        series = self.monitor.histories[slot.key, slot.spec]
        row = series.view(int(time.time()), history=False)
        kinds = kinds or ((slot.kind,) if slot.kind else slot.chosen)
        if (
            slot.stop
            or not any(reliable(row, k) for k in kinds)
            or require_incident
            and not incident(row, slot.kind)
            or slot.lifetime is not None
            and (slot.lifetime is not series.lifetime or slot.coverage != self._coverage(row, slot.chosen))
        ):
            raise ValueError()
        if inventory:
            hosts, _ = self.inventory()
            matches = [h for h in hosts if h.get("id") == slot.key]
            if len(matches) != 1 or not healthy(matches[0]):
                raise ValueError()
        return series, row

    @staticmethod
    def _coverage(row, kinds):
        sources = set().union(*(requirements(k) for k in kinds))
        return tuple((i, row["coverage"][i]) for i in sorted(sources))

    def _plan(self, slot, change, kind):
        if (
            slot.state != "ready"
            or slot.expired()
            or change not in ("apply", "arm")
            or type(kind) is not str
            or kind == "any"
            and change != "arm"
        ):
            raise ValueError()
        candidates = tuple(k for k in PRIORITY if k in slot.plans and (kind == "any" or k == kind))
        series, row = self._reading(slot, kinds=candidates)
        eligible = tuple(k for k in candidates if slot.plans[k].view(row, True)["can_" + change])
        if not eligible:
            raise ValueError()
        return (series.lifetime, self._coverage(row, eligible), eligible), row["at"]

    def request(self, session, payload):
        """One reviewed decision per session. Undo never needs new incident evidence."""
        with self.lock:
            if not self.enabled or not self.monitor.allowed or not self.monitor.readable:
                raise ValueError()
            op = payload.get("action")
            if op == "confirm" and set(payload) == {"action", "ticket", "recovery"}:
                return self._confirm(session, payload)
            key = payload.get("host")
            spec = self.monitor.candidates().get(key)
            if not spec or not spec[1]:
                raise ValueError()
            slot = self.slots.get(key)
            if op == "check" and set(payload) == {"action", "host"}:
                if slot and (slot.running or slot.state not in IDLE):
                    raise ValueError()
                # Preserve an unresolved operation until a matching readback.
                if not slot or slot.spec != spec or slot.state != "unknown":
                    slot = self.slots[key] = Slot(key, spec)
                slot.state = "checking"
                return {"state": "queued"}
            if not slot or spec != slot.spec or payload.get("revision") != slot.revision:
                raise ValueError()
            if op == "stop" and set(payload) == {"action", "host", "revision"}:
                if slot.state == "armed":
                    slot.state = "stopped"
                elif slot.state in BUSY:
                    slot.stop = True
                    slot.due = 0
                else:
                    raise ValueError()
                return {"state": "queued"}
            if op != "review" or set(payload) - {"kind"} != {"action", "host", "change", "revision"}:
                raise ValueError()
            change, kind = payload["change"], payload.get("kind", "ssh")
            fingerprint, _ = self._plan(slot, change, kind)
            approval = [slot.plans[k].brief() for k in fingerprint[2]]
            ticket = secrets.token_urlsafe(24)
            expiry = min(slot.until, int(time.time()) + REVIEW)
            session["mitigation"] = (
                ticket,
                time.monotonic() + REVIEW,
                expiry,
                slot,
                change,
                kind,
                fingerprint,
            )
            return dict(
                state="review",
                host=key,
                change=change,
                ticket=ticket,
                revision=slot.revision,
                before=approval[0]["before"],
                after=approval[0]["after"],
                kind=kind,
                approval=approval,
                expires=expiry,
            )

    def _confirm(self, session, payload):
        ticket, deadline, expiry, slot, change, kind, fingerprint = session.pop("mitigation")
        if (
            payload["recovery"] is not True
            or type(payload["ticket"]) is not str
            or not secrets.compare_digest(payload["ticket"], ticket)
            or time.monotonic() >= deadline
            or time.time() >= expiry
        ):
            raise ValueError()
        current, at = self._plan(slot, change, kind)
        if fingerprint != current:
            raise ValueError()
        slot.lifetime, slot.coverage, slot.chosen = fingerprint
        slot.kind = kind if change == "apply" else ""
        slot.last = at
        slot.progress = {k: 0 for k in slot.chosen}
        slot.state = "armed" if change == "arm" else "applying"
        slot.mode = "auto" if change == "arm" else "apply"
        slot.duration(AUTO if change == "arm" else 30)
        slot.revision = secrets.token_hex(12)
        return {"state": "queued"}

    def _call(self, slot, op):
        with self.lock:
            self._registered(slot)
            payload = dict(op=op, island=slot.key)
            if op != "check":
                plan = slot.plans[slot.kind]
                if slot.modern:
                    payload.update(kind=slot.kind)
                if op != "prepare":
                    payload.update(binding=slot.binding, lease=slot.lease, before=plan.before)
        # No shared lock across network I/O. Never send mutable UI fields to SSH.
        reply = exchange(slot.spec[1], payload)
        if op == "check":
            return reply
        if op == "restore":
            if (
                type(reply) is not dict
                or set(reply) != {"binding", "restored"}
                or reply["binding"] != slot.binding
                or type(reply["restored"]) is not bool
            ):
                raise ValueError()
            return reply["restored"]
        if op == "prepare":
            challenge = reply.pop("challenge")
            if type(challenge) is not str or not HEX.fullmatch(challenge):
                raise ValueError()
        if slot.modern and (reply.pop("kind") != slot.kind or reply.pop("target") != plan.target):
            raise ValueError()
        reply = checked(reply, slot.kind)
        if reply["binding"] != slot.binding or reply["before"] != plan.before or reply["auto"] != plan.auto:
            raise ValueError()
        if op == "prepare":
            reply["challenge"] = challenge
        elif op != "check" and reply["lease"] != slot.lease:
            raise ValueError()
        return reply

    def _check(self, slot):
        prior = slot.lease
        try:
            reply = self._call(slot, "check")
            plans, unavailable, selected, modern = read_survey(reply)
            if prior:
                if (
                    reply["lease"] not in ("", prior)
                    or modern != slot.modern
                    or reply["binding"] != slot.binding
                    or selected not in ("", slot.kind)
                    or plans[slot.kind].brief() != slot.plans[slot.kind].brief()
                ):
                    raise ValueError()
            with self.lock:
                self._registered(slot)
                slot.binding = reply["binding"]
                slot.plans, slot.unavailable, slot.modern = plans, unavailable, modern
                slot.kind = selected or slot.kind
                slot.checked_at = int(time.time())
                slot.lease = reply["lease"]
                if not prior:
                    slot.revision = secrets.token_hex(12)
                if slot.lease:
                    # After a restart or unknown result, never renew a found lease.
                    slot.state = "orphan"
                    slot.duration(reply["remaining"])
                    slot.due = time.monotonic() + VERIFY
                elif prior:
                    slot.state = "restored"
                    slot.stop = False
                else:
                    slot.state = "ready" if plans else "blocked"
                    slot.duration(READY)
        except ERRORS:
            with self.lock:
                slot.state = "unknown" if prior else "blocked"
                slot.due = time.monotonic() + 55

    def _restore(self, slot):
        with self.lock:
            slot.state = "restoring"
        try:
            restored = self._call(slot, "restore")
        except ERRORS:
            with self.lock:
                slot.state = "unknown"
                slot.stop = False
                slot.due = time.monotonic() + 55
            return
        with self.lock:
            slot.state = "restored" if restored else "drift"
            slot.checked_at = int(time.time())
            slot.stop = False
            if restored:
                slot.lease = ""

    def _verify(self, slot):
        try:
            with self.lock:
                self._reading(slot)
                if slot.expired():
                    raise ValueError()
            reply = self._call(slot, "verify")
            with self.lock:
                self._reading(slot)
                if slot.expired():
                    raise ValueError()
                slot.state = "active"
                slot.checked_at = int(time.time())
                slot.due = time.monotonic() + VERIFY
                slot.duration(min(reply["remaining"], max(0, slot.until - slot.checked_at)))
        except ERRORS:
            self._restore(slot)

    def _apply(self, slot):
        try:
            # Even a one-shot approval always gets a fresh preflight and a
            # second local evidence check immediately before the single write.
            with self.lock:
                self._reading(slot, require_incident=True)
                if slot.expired():
                    raise ValueError()
            reply = self._call(slot, "prepare")
            with self.lock:
                _, row = self._reading(slot, require_incident=True)
                if (
                    slot.kind not in HOLDS
                    and not reply["bans"]
                    or reply["lease"]
                    or slot.expired()
                    or slot.mode == "auto"
                    and not slot.plans[slot.kind].auto
                ):
                    raise ValueError()
                slot.baseline = row["counts"][KINDS.index(slot.kind)]
                slot.lease = reply["challenge"]
            reply = self._call(slot, slot.mode)
            with self.lock:
                slot.state = "verifying"
                slot.applied_at = int(time.time())
                slot.duration(reply["remaining"])
        except ERRORS:
            if slot.lease:
                self._restore(slot)
            else:
                with self.lock:
                    slot.state = "stopped" if slot.stop else "blocked"
            return
        self._verify(slot)

    def _armed(self, slot):
        if slot.expired():
            slot.state = "expired"
            return
        try:
            series, row = self._reading(slot, inventory=False)
            at = row["at"]
            if at == slot.last:
                return
            self._reading(slot)
            recent = series.bins.get(at - 5, threats.EMPTY)
            for kind in slot.chosen:
                prior = slot.progress[kind] if at == slot.last + 5 else 0
                # Rare correlated acceptances and sudo/ban bursts need one NEW
                # high event window, then two consecutive high confirmations.
                new = recent[KINDS.index(kind)] > 0
                sustained = incident(row, kind) and (new or prior and kind in ("login", "sudo", "bans"))
                slot.progress[kind] = prior + 1 if sustained else 0
            slot.streak = max(slot.progress.values())
            slot.last = at
            if slot.streak >= 3:
                slot.kind = next(k for k in slot.chosen if slot.progress[k] >= 3)
                slot.state = "applying"
        except ERRORS:
            slot.state = "stopped"

    def _work(self, slot, function):
        try:
            function(slot)
        finally:
            with self.lock:
                slot.running = False

    def tick(self, *, background=True):
        """Dispatch at most one bounded worker for each registered island."""
        jobs = []
        with self.lock:
            if not any(
                s.state not in IDLE or (s.state == "unknown" and s.reconnects < 3)
                for s in self.slots.values()
            ):
                return
            found = self.monitor.candidates()
            for key, slot in list(self.slots.items()):
                if slot.running:
                    continue
                if found.get(key) != slot.spec:
                    # Never send cleanup to a replacement. The host watchdog owns it.
                    del self.slots[key]
                    continue
                if slot.state == "armed":
                    self._armed(slot)
                if slot.state in ("checking", "applying"):
                    function = self._check if slot.state == "checking" else self._apply
                elif slot.state == "unknown":
                    # Try to confirm watchdog recovery without repeating a write.
                    if (
                        slot.reconnects >= 3
                        or time.monotonic() < slot.due
                        or self.monitor.choices.get(key) != slot.spec[0]
                    ):
                        continue
                    slot.reconnects += 1
                    function = self._check
                elif slot.state in ("active", "orphan"):
                    if slot.state == "active":
                        try:
                            self._reading(slot, inventory=False)
                        except ERRORS:
                            slot.stop = True
                    if slot.stop or slot.expired():
                        function = self._restore
                    elif time.monotonic() >= slot.due:
                        function = self._verify if slot.state == "active" else self._check
                    else:
                        continue
                else:
                    continue
                slot.running = True
                jobs.append((slot, function))
        for job in jobs:
            if background:
                threading.Thread(target=self._work, args=job, daemon=True).start()
            else:
                self._work(*job)

    def run(self, stop):
        while not stop.wait(1):
            try:
                self.tick()
            except ERRORS:
                # A bad local registration must not prolong any remote lease.
                with self.lock:
                    for slot in self.slots.values():
                        slot.stop = True
