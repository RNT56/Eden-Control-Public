"""One reviewed, signed, single-use availability change at a time."""

import secrets
import re
import sqlite3
import subprocess
import threading
import time

from console import hosting, netlify, site_provider, touch
from console.projects import read_catalog
from deploy import secure, servers
import orchestration

from adapters.settings import REPOSITORIES

REVIEW_SECONDS = 120
OPPOSITE = {"online": "offline", "offline": "online"}
FAILURES = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    sqlite3.Error,
    subprocess.SubprocessError,
)


class Refused(ValueError):
    """Only these fixed messages may be shown to an operator."""


class SiteControl:
    def __init__(self, projects):
        self.root = projects.root
        self.hosting = projects.hosting
        self.serial = threading.Lock()
        self.journal = secure.directory(self.root) / "availability.json"
        projects.availability = self

    def _eligible(self, key):
        if not self.hosting.enabled:
            raise Refused("Enable site checks before managing availability.")
        if touch.status(self.root) != "paired":
            raise Refused("Pair this Mac with Eden Touch ID before managing live sites.")
        row = read_catalog(self.root).get("projects", {}).get(key, {})
        if row.get("repository_id") != REPOSITORIES[key]:
            raise Refused("Refresh GitHub and verify the original project identity.")
        state = orchestration.control_summary(self.root)
        if state["controls"]["emergency_stop"] is not False:
            raise Refused("Emergency stop is active. Availability changes are blocked.")

    def _history(self):
        try:
            rows = servers.read_record(self.journal, 128 * 1024)
        except FileNotFoundError:
            return []
        if (
            not isinstance(rows, list)
            or len(rows) > 200
            or not all(
                isinstance(r, dict)
                and r.get("project") in REPOSITORIES
                and r.get("target") in OPPOSITE
                and isinstance(r.get("resources"), list)
                and r.get("result") in ("pending", "unverified", "verified", "cancelled", "reconciled")
                and isinstance(r.get("event"), str)
                and re.fullmatch("[a-f0-9]{32}", r["event"])
                for r in rows
            )
        ):
            raise Refused("Check the local availability journal before continuing.")
        return rows

    @staticmethod
    def _open(rows, key):
        return [r for r in rows if r["project"] == key and r["result"] in ("pending", "unverified")]

    def _prior(self, rows, key):
        if self._open(rows, key):
            raise Refused("Resolve the outstanding change before reviewing another change.")
        return next((r["event"] for r in reversed(rows) if r["project"] == key), None)

    def _save(self, rows):
        # Never evict uncertain operations to make space for completed history.
        keep = {r["event"] for r in rows if r["result"] in ("pending", "unverified")}
        completed = [r for r in rows if r["event"] not in keep]
        keep.update(r["event"] for r in completed[-100:])
        servers.write_record(
            self.journal, [r for r in rows if r["event"] in keep], durable=True, maximum=128 * 1024
        )

    def annotate(self, snapshot):
        try:
            rows = self._history()
            for key, site in snapshot["sites"].items():
                unresolved = self._open(rows, key)
                if unresolved:
                    site["outstanding"] = unresolved[0]["target"]
        except (OSError, ValueError, TypeError):
            for site in snapshot["sites"].values():
                if site.get("host"):
                    site["journal_error"] = True
        return snapshot

    def _inspect_resolution(self, key, row):
        binding = site_provider.inspect(self.root, key)
        observed, reason = hosting.check(key)
        if observed not in OPPOSITE or binding["status"] != observed:
            raise Refused("Provider and public state must agree. Check each affected resource.")
        return binding, observed, reason

    def _resolution_review(self, session, key, current):
        if key not in REPOSITORIES or not current():
            raise Refused("Review expired.")
        self._eligible(key)
        pending = self._open(self._history(), key)
        if not pending:
            raise Refused("No outstanding change. Refresh the site.")
        row = pending[0]
        provider, host, _ = hosting.SITES[key]
        binding, observed, _ = self._inspect_resolution(key, row)
        replaced = site_provider.identity(binding) != row["resources"]
        review = dict(
            project=key,
            host=host,
            provider=provider,
            source=row["target"],
            target=observed,
            resources=row["resources"],
            ticket=secrets.token_urlsafe(32),
            seconds=REVIEW_SECONDS,
            phrase="RESOLVE " + key,
            impact=(
                "The original resources have changed. Verify their final disposition separately. "
                if replaced
                else ""
            )
            + "Check that the earlier operation has finished in the provider. Confirm only after "
            "inspecting every original resource. This records your finding without sending a change.",
        )
        session["site_review"] = dict(
            **review, binding=binding, resolution=row["event"], deadline=time.monotonic() + REVIEW_SECONDS
        )
        return review

    def _resolve(self, plan, current):
        key = plan["project"]
        self._eligible(key)
        rows = self._history()
        pending = self._open(rows, key)
        if not pending or pending[0]["event"] != plan["resolution"]:
            raise Refused("This operation has changed. Check the site again.")
        row = pending[0]
        if not current() or time.monotonic() >= plan["deadline"]:
            raise Refused("Review expired.")
        scope = dict(
            action="resolve-availability",
            event=row["event"],
            project=key,
            resources=row["resources"],
            binding=plan["binding"],
            observed=plan["target"],
        )
        touch.authorize(
            self.root, "servers", scope, f"Record {plan['host']} as {plan['target']} after inspection"
        )
        binding, observed, reason = self._inspect_resolution(key, row)
        self._eligible(key)
        if (
            not current()
            or time.monotonic() >= plan["deadline"]
            or binding != plan["binding"]
            or observed != plan["target"]
        ):
            raise Refused("Review expired or provider changed. Inspect again.")
        row.update(
            previous=row["result"],
            result="reconciled",
            observed=observed,
            resolved=int(time.time()),
            observed_resources=site_provider.identity(binding),
        )
        # Completion time determines retention, including long-pending operations.
        rows.remove(row)
        rows.append(row)
        self._save(rows)
        self.hosting.record(key, observed, reason)
        return dict(
            result="reconciled",
            project=key,
            event=row["event"],
            site=self.annotate(self.hosting.snapshot([key]))["sites"][key],
        )

    def request(self, session, payload, current):
        if not self.serial.acquire(blocking=False):
            raise Refused("Another availability request is in progress. Check the site again shortly.")
        try:
            if payload.get("action") == "cancel" and set(payload) == {"action", "ticket"}:
                if session.get("site_review", {}).get("ticket") == payload["ticket"]:
                    session.pop("site_review", None)
                return {"cancelled": True}
            if payload.get("action") == "resolve" and set(payload) == {"action", "project"}:
                session.pop("site_review", None)
                return self._resolution_review(session, payload["project"], current)
            if payload.get("action") == "review" and set(payload) == {"action", "project", "target"}:
                session.pop("site_review", None)
                return self._review(session, payload["project"], payload["target"], current)
            if payload.get("action") == "confirm" and set(payload) == {"action", "ticket", "phrase"}:
                plan = session.pop("site_review", None)
                if not plan or plan["ticket"] != payload["ticket"] or plan["phrase"] != payload["phrase"]:
                    raise Refused("Confirmation did not match. Review the project again.")
                secure.private(self.journal.parent)
                with servers.record_lock(self.journal.with_suffix(".lock")):
                    if "resolution" in plan:
                        return self._resolve(plan, current)
                    return self._confirm(plan, current)
            raise Refused("Invalid availability request.")
        except Refused:
            raise
        except netlify.Error as error:
            raise Refused(str(error)) from None
        except touch.Refused:
            raise Refused("Touch ID approval was not verified. No change was sent.") from None
        except FAILURES:
            raise Refused(
                "Unable to verify the deployment or operator access. No change was sent."
            ) from None
        finally:
            self.serial.release()

    def _review(self, session, key, target, current):
        if key not in REPOSITORIES or target not in OPPOSITE:
            raise Refused("Choose a supported hosted project and direction.")
        self._eligible(key)
        prior = self._prior(self._history(), key)
        status = self.hosting.snapshot([key])["sites"][key]["status"]
        if status != OPPOSITE[target]:
            raise Refused("Site status changed or expired. Check sites and review again.")
        provider, host, _ = hosting.SITES[key]
        binding = site_provider.inspect(self.root, key)
        if binding["status"] != status:
            raise Refused(
                "The public site and provider disagree. Inspect the deployment before changing it."
            )
        if not current():
            raise Refused("Session expired. Reopen Eden Control.")
        if key in site_provider.NETLIFY:
            impact = (
                "Enable the existing Netlify deployment and its preview links. Anyone with a link may access it."
                if target == "online"
                else "Disable the Netlify site, including preview links. Deployments and configuration are retained."
            )
            resources = ["Published deployment " + binding["deployment"]]
        else:
            resources = [r["name"] for r in binding["services"]]
            impact = (
                "Start the listed containers in place. The existing version becomes publicly accessible."
                if target == "online"
                else "Stop the listed containers. Visitors and active requests may be interrupted."
            )
            impact += " The shared proxy, databases and background workers stay running."
        review = dict(
            project=key,
            host=host,
            provider=provider,
            source=status,
            target=target,
            impact=impact,
            resources=resources,
            phrase=target.upper() + " " + key,
            ticket=secrets.token_urlsafe(32),
            seconds=REVIEW_SECONDS,
        )
        session["site_review"] = dict(
            **review,
            binding=binding,
            deadline=time.monotonic() + REVIEW_SECONDS,
            prior=prior,
        )
        return review

    def _validate(self, plan, current):
        if not current() or time.monotonic() >= plan["deadline"]:
            raise Refused("Review or session expired. Review the current deployment again.")
        key = plan["project"]
        self._eligible(key)
        if self.hosting.snapshot([key])["sites"][key]["status"] != plan["source"]:
            raise Refused("Public status changed or expired. Check sites again.")

    def _confirm(self, plan, current):
        self._validate(plan, current)
        history = self._history()
        if self._prior(history, plan["project"]) != plan["prior"]:
            raise Refused("Another change was recorded. Review the deployment again.")
        key, target = plan["project"], plan["target"]
        event = secrets.token_hex(16)
        scope = dict(
            action="site-availability",
            event=event,
            project=key,
            host=plan["host"],
            provider=plan["provider"],
            source=plan["source"],
            target=target,
            binding=plan["binding"],
        )
        touch.authorize(self.root, "servers", scope, f"Take {plan['host']} {target} on {plan['provider']}")
        self._validate(plan, current)
        if site_provider.inspect(self.root, key) != plan["binding"]:
            raise Refused("Deployment or provider state changed. No change was sent.")
        self._validate(plan, current)
        row = dict(
            event=event,
            at=int(time.time()),
            project=key,
            target=target,
            result="pending",
            resources=site_provider.identity(plan["binding"]),
        )
        history.append(row)
        self._save(history)
        sent = False
        result = "unverified"
        try:
            self._validate(plan, current)
            self.hosting.record(key, "unknown", "Availability change in progress")
            sent = True
            site_provider.change(self.root, key, target, plan["binding"])
            for pause in (0, 2, 5, 9):
                if pause:
                    time.sleep(pause)
                record = site_provider.inspect(self.root, key)
                if site_provider.identity(record) != row["resources"]:
                    break
                if record["status"] == target:
                    observed, reason = hosting.check(key)
                    if observed == target:
                        self.hosting.record(key, observed, reason)
                        result = "verified"
                        break
        except FAILURES:
            if not sent:
                result = "cancelled"
                raise
        finally:
            row.update(result=result, finished=int(time.time()))
            if result == "unverified":
                self.hosting.record(
                    key, "unknown", "Change unverified · Check the provider before retrying"
                )
            try:
                self._save(history)
            except FAILURES:
                raise Refused("Receipt could not be saved. Check the provider before retrying.") from None
        return dict(
            result=result,
            event=event,
            project=key,
            target=target,
            site=self.annotate(self.hosting.snapshot([key]))["sites"][key],
        )
