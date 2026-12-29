"""Operator-reviewed, temporary controls. No host command or provider call."""

import secrets
import time

from deploy.threats import EARLY, HIGH, WATCH

DURATION = 15 * 60
REVIEW_TTL = 60


class Response:
    def __init__(self, monitor, setup, mitigations=None):
        self.monitor = monitor
        self.setup = setup
        self.mitigations = mitigations

    def snapshot(self, *, history="", change=None):
        data = self.monitor.change(change) if change is not None else self.monitor.view(history=history)
        with self.setup.lock:
            data["setup_hold"] = self.setup.held()
        if self.mitigations:
            self.mitigations.decorate(data)
        return data

    def _plan(self, key, change):
        held = self.setup.held()
        if change == "release" and key == "" and held:
            return (self.setup.generation,), None
        if not isinstance(key, str) or not key or change not in ("hold", "early", "normal"):
            raise ValueError()
        active = self.monitor._active(self.monitor.candidates())
        series = self.monitor.histories.get((key, active.get(key)))
        if series is None:
            raise ValueError()
        row = series.view(int(time.time()), history=False)
        identity = (series.lifetime, series.early_until)
        if change == "normal" and series.early_until:
            return identity, series
        if row["state"] != "live" or row["limited"]:
            raise ValueError()
        if change == "early" and not series.early_until:
            return (*identity, tuple(row["coverage"])), series
        # A firewall or HTTP spike alone is not evidence of operator access.
        if change == "hold" and not held:
            triggers = tuple(i for i in (0, 3, 6) if row["counts"][i] >= HIGH[i])
            if triggers:
                return (*identity, self.setup.generation, triggers), series
        raise ValueError()

    def request(self, session, payload):
        # Serialize review, revalidation and mutation with the monitor and
        # setup decisions. Tickets hold no logs, sample histories or SSH targets.
        with self.monitor.lock, self.setup.lock:
            if payload.get("action") == "review" and set(payload) == {"action", "host", "change"}:
                key, change = payload["host"], payload["change"]
                fingerprint, _ = self._plan(key, change)
                ticket = secrets.token_urlsafe(24)
                session["response_plan"] = (
                    ticket,
                    time.monotonic() + REVIEW_TTL,
                    key,
                    change,
                    fingerprint,
                )
                return {
                    "state": "review",
                    "ticket": ticket,
                    "host": key,
                    "change": change,
                    "seconds": DURATION,
                    "expires": int(time.time()) + REVIEW_TTL,
                    "watch": EARLY if change == "early" else WATCH,
                }
            if payload.get("action") != "confirm" or set(payload) != {"action", "ticket"}:
                raise ValueError()
            record = session.pop("response_plan", None)
            ticket = payload["ticket"]
            if (
                not record
                or type(ticket) is not str
                or not ticket.isascii()
                or not secrets.compare_digest(record[0], ticket)
                or time.monotonic() >= record[1]
            ):
                raise ValueError()
            _, _, key, change, previous = record
            fingerprint, series = self._plan(key, change)
            if previous != fingerprint:
                raise ValueError()
            until, deadline = 0, 0
            if change in ("early", "hold"):
                until = int(time.time()) + DURATION
                deadline = time.monotonic() + DURATION
            if change in ("early", "normal"):
                series.early_until, series.early_deadline = until, deadline
                series.lifetime = object()
            else:
                self.setup.hold_until, self.setup.hold_deadline = until, deadline
                self.setup.generation += 1
            return {"state": "applied", "host": key, "change": change, "until": until}
