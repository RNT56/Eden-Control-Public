"""First-party structural checks for private review records.

This module validates consistency only. Diagnostics contain fixed field labels and
numeric positions; input values and arbitrary mapping keys are never returned.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from urllib.parse import urlsplit

DECISIONS = frozenset(
    "identity editorial privacy device age fonts replay marketing subscriptions uploads "
    "contracts withdrawal termination disputes accessibility ai platform sector".split()
)
_REVIEW = ("coverage", "operator_facts", "law", "runtime", "copy_parity")
PLACEHOLDER = re.compile(
    r"^\s*(?:missing|unknown|unverified|pending|null|tbc|tbd|n/?a|none|-|nicht\s+verfügbar|"
    r"unbekannt|offen|ungeprüft|fehlt|ausstehend|inconnu|manquant|en\s+attente|indisponible|desconocido|"
    r"pendiente|sin\s+datos|sconosciuto|mancante|non\s+disponibile|desconhecido|"
    r"onbekend|ontbreekt|未知|不明|未確認|없음|미정)\s*$"
    r"|\[[^\]]*\]|\{[^}]*\}|<\s*(?:insert|name|address|email|todo|placeholder)[^>]*>"
    r"|\b(?:todo|tbc|tbd|fixme|xxx+|placeholder|lorem\s+ipsum|your\s+(?:name|address|company|email))\b"
    r"|\b(?:example\.(?:com|org|net)|example\s+(?:name|address|company)|sample\s+(?:text|address))\b"
    r"|\b[A-Za-z0-9.-]+\.example\b|\b(?:dummy|sample|test)\s+(?:name|address|email|company)\b"
    r"|\b(?:john\s+doe|jane\s+doe|max\s+mustermann|musterstraße|musterstrasse)\b"
    r"|\b(?:postal\s+address|contact\s+details|postal\s+contact|address)\s+(?:is\s+)?(?:currently\s+)?"
    r"(?:not\s+(?:yet\s+)?available|unavailable|pending|missing|to\s+(?:follow|be\s+added))\b"
    r"|\b(?:interim\s+notice|details\s+are\s+(?:pending|currently\s+unavailable))\b"
    r"|\b(?:vorläufige\s+angaben|angaben\s+stehen\s+(?:noch|derzeit)|postanschrift\s+derzeit\s+nicht)\b"
    r"|\b(?:notice|translation|text|content|page)\s+(?:is\s+)?(?:coming\s+soon|under\s+construction|"
    r"incomplete|not\s+(?:yet\s+)?(?:available|ready|translated)|pending|to\s+follow)\b"
    r"|\b(?:adresse|anschrift|postanschrift)\s+(?:noch\s+)?(?:nicht\s+verfügbar|folgt|ausstehend)\b"
    r"|\b(?:traduction|contenu|adresse)\s+(?:à\s+venir|indisponible|en\s+attente)\b"
    r"|\b(?:insert|enter|replace|add)\s+(?:here|name|address|email|text|translation)\b"
    r"|\b(?:translation\s+(?:missing|pending)|not\s+(?:yet\s+)?translated|address\s+(?:missing|pending))\b"
    r"|\b(?:bitte\s+(?:eintragen|ergänzen)|hier\s+einfügen|noch\s+auszufüllen|musteradresse|"
    r"platzhalter|übersetzung\s+fehlt|adresse\s+fehlt|à\s+compléter|à\s+traduire|"
    r"adresse\s+manquante|por\s+completar|pendiente\s+de\s+traducción|"
    r"da\s+compilare|da\s+tradurre|a\s+preencher|nog\s+invullen)\b"
    r"|待填写|待填寫|待翻译|待翻譯|未翻訳|未入力|작성\s*예정|번역\s*예정",
    re.IGNORECASE,
)


def normalized(value: str) -> str:
    """Normalize compatibility characters and collapse Unicode whitespace."""
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _text(value: object) -> bool:
    if not isinstance(value, str):
        return False
    text = normalized(value)
    return bool(text) and not PLACEHOLDER.search(text)


def _date(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return dt.date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _https(value: object) -> bool:
    if not _text(value) or any(c.isspace() or ord(c) < 32 for c in value) or "\\" in value:
        return False
    try:
        parts = urlsplit(value)
        return bool(
            parts.scheme == "https"
            and parts.hostname
            and parts.username is None
            and parts.password is None
            and parts.port != 0
        )
    except ValueError:
        return False


def _path(value: object) -> bool:
    if not _text(value) or not value.startswith("/") or value.startswith("//"):
        return False
    if "\\" in value or any(c.isspace() or ord(c) < 32 for c in value):
        return False
    try:
        parts = urlsplit(value)
        return not parts.scheme and not parts.netloc and not parts.fragment
    except ValueError:
        return False


def _references(value: object, allowed: set[str], *, empty: bool = False) -> bool:
    return (
        isinstance(value, list)
        and (empty or bool(value))
        and all(_text(item) for item in value)
        and len(value) == len(set(value))
        and set(value).issubset(allowed)
    )


def evaluate(record: object, revision: str, today: str) -> list[str]:
    """Return structural errors without copying any private record data."""
    errors = []
    if not isinstance(record, dict):
        return ["record.invalid"]

    def require_text(row, names, prefix):
        for name in names:
            if not _text(row.get(name)):
                errors.append(prefix + "." + name)

    require_text(record, ("project", "environment", "revision"), "record")
    if (
        not isinstance(revision, str)
        or not re.fullmatch(r"[0-9a-f]{40,64}", revision)
        or record.get("revision") != revision
    ):
        errors.append("record.revision-mismatch")
    if not _date(today) or not _date(record.get("reviewed")) or record.get("reviewed") != today:
        errors.append("record.reviewed")
    if not isinstance(record.get("blockers"), list) or record["blockers"]:
        errors.append("record.blockers")
    locales = record.get("locales")
    if (
        not isinstance(locales, list)
        or not locales
        or not all(
            _text(item) and re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", item) for item in locales
        )
        or len({item.lower() for item in locales}) != len(locales)
    ):
        errors.append("record.locales")
        locales = []
    review = record.get("review")
    if not isinstance(review, dict):
        errors.append("record.review")
    else:
        require_text(review, _REVIEW, "review")

    def rows(name):
        value = record.get(name)
        if not isinstance(value, list):
            errors.append("record." + name)
            return []
        return value

    def identified(items, prefix):
        result = {}
        for index, row in enumerate(items):
            label = f"{prefix}.{index}"
            if not isinstance(row, dict):
                errors.append(label + ".invalid")
                continue
            identifier = row.get("id")
            if not _text(identifier):
                errors.append(label + ".id")
            elif identifier in result:
                errors.append(label + ".duplicate-id")
            else:
                result[identifier] = row
        return result

    source_rows = rows("sources")
    sources = identified(source_rows, "source")
    if not source_rows:
        errors.append("record.sources-empty")
    for index, row in enumerate(source_rows):
        if not isinstance(row, dict):
            continue
        label = f"source.{index}"
        require_text(row, ("provision", "effective", "evidence"), label)
        if not _https(row.get("url")):
            errors.append(label + ".url")
        if not _date(today) or not _date(row.get("checked")) or row.get("checked") != today:
            errors.append(label + ".checked")

    surface_rows = rows("surfaces")
    surfaces = identified(surface_rows, "surface")
    if not surface_rows:
        require_text(record, ("no_surfaces_reason",), "record")
    for index, row in enumerate(surface_rows):
        if not isinstance(row, dict):
            continue
        label = f"surface.{index}"
        kind = row.get("kind")
        if kind not in ("web", "native", "control"):
            errors.append(label + ".kind")
        checks = row.get("checks")
        if not isinstance(checks, list):
            errors.append(label + ".checks")
            continue
        if kind == "control" and len(checks) != 1:
            errors.append(label + ".control-count")
        seen = []
        for number, check in enumerate(checks):
            path = f"{label}.check.{number}"
            if not isinstance(check, dict):
                errors.append(path + ".invalid")
                continue
            require_text(check, ("evidence",), path)
            if check.get("passed") is not True:
                errors.append(path + ".passed")
            if kind in ("web", "native"):
                locale = check.get("locale")
                if not _text(locale) or locale not in locales or check.get("observed_locale") != locale:
                    errors.append(path + ".locale")
                else:
                    seen.append(locale)
                require_text(check, ("heading", "expected_heading", "content"), path)
                if (
                    not _text(check.get("heading"))
                    or not _text(check.get("expected_heading"))
                    or check["heading"] != check["expected_heading"]
                ):
                    errors.append(path + ".heading-mismatch")
                if not _text(check.get("content")) or len(normalized(check["content"])) < 80:
                    errors.append(path + ".incomplete-content")
                if kind == "web":
                    if type(check.get("status")) is not int or check["status"] != 200:
                        errors.append(path + ".status")
                    if not _path(check.get("expected_path")) or check.get("path") != check.get(
                        "expected_path"
                    ):
                        errors.append(path + ".path")
        if kind in ("web", "native") and (len(seen) != len(locales) or set(seen) != set(locales)):
            errors.append(label + ".locale-coverage")

    decisions = record.get("decisions")
    used = set()
    applicable = {}
    if not isinstance(decisions, dict):
        errors.append("record.decisions")
        decisions = {}
    if set(decisions) != DECISIONS:
        errors.append("record.decision-inventory")
    for name in sorted(DECISIONS):
        row = decisions.get(name)
        label = "decision." + name
        if not isinstance(row, dict):
            errors.append(label + ".invalid")
            continue
        require_text(row, ("reason", "evidence"), label)
        if not _references(row.get("sources"), set(sources)):
            errors.append(label + ".sources")
        status = row.get("status")
        if status not in ("applies", "na"):
            errors.append(label + ".status")
        links = row.get("surfaces", [])
        if status == "applies":
            if not _references(links, set(surfaces)):
                errors.append(label + ".surfaces")
            else:
                used.update(links)
                applicable[name] = set(links)
                if name in ("identity", "privacy") and not any(
                    surfaces[link].get("kind") in ("web", "native") for link in links
                ):
                    errors.append(label + ".notice")
        elif not isinstance(links, list) or links:
            errors.append(label + ".na-surfaces")

    flow_rows = rows("flows")
    identified(flow_rows, "flow")
    if not flow_rows:
        require_text(record, ("no_flows_reason",), "record")
        if not isinstance(decisions.get("privacy"), dict) or decisions["privacy"].get("status") != "na":
            errors.append("record.no-flows-privacy")
    for index, row in enumerate(flow_rows):
        if not isinstance(row, dict):
            continue
        label = f"flow.{index}"
        require_text(
            row, ("purpose", "basis", "recipients", "retention", "transfers", "access", "evidence"), label
        )
        links = row.get("surfaces")
        if not _references(links, set(surfaces)):
            errors.append(label + ".surfaces")
        else:
            if "privacy" in applicable and not any(
                link in applicable["privacy"] and surfaces[link].get("kind") in ("web", "native")
                for link in links
            ):
                errors.append(label + ".privacy-notice")
    if set(surfaces) - used:
        errors.append("record.orphaned-surfaces")
    return errors
