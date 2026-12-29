"""Opt-in operator bindings. Never import code or accept destinations from the browser."""

from dataclasses import dataclass, field
import ipaddress
import json
import os
from pathlib import Path
import re
import stat

ROOT = Path(__file__).resolve().parents[1]
NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}"
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


@dataclass
class Bindings:
    projects: dict = field(default_factory=dict)
    sites: dict = field(default_factory=dict)
    repositories: dict = field(default_factory=dict)
    site_ids: dict = field(default_factory=dict)
    services: dict = field(default_factory=dict)
    coordinator_ip: str = ""
    coordinator_user: str = ""
    coordinator_dashboard: str = ""


def require(condition):
    if not condition:
        raise ValueError("Check private connection settings")


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def parse(data):
    require(
        type(data) is dict
        and data.keys() <= {"projects", "coordinator_ip", "coordinator_user", "coordinator_dashboard"}
    )
    result = Bindings()
    if "coordinator_ip" in data:
        ip = data["coordinator_ip"]
        require(isinstance(ip, str))
        result.coordinator_ip = str(ipaddress.IPv4Address(ip))
    if "coordinator_user" in data:
        user = data["coordinator_user"]
        require(matches(r"[a-z_][a-z0-9_-]{0,31}", user) and user != "root")
        result.coordinator_user = user
    if "coordinator_dashboard" in data:
        path = data["coordinator_dashboard"]
        require(isinstance(path, str) and 1 <= len(path) <= 1024)
        require(path.startswith("/") and all(part not in ("", ".", "..") for part in path.split("/")[1:]))
        require(all(32 <= ord(char) < 127 for char in path))
        result.coordinator_dashboard = path
    projects = data.get("projects", {})
    require(type(projects) is dict and len(projects) <= 128)
    identities = set()
    hosts = set()
    for key, row in projects.items():
        require(matches(r"[a-z][a-z0-9-]{0,47}", key))
        require(type(row) is dict and row.keys() <= {"repository", "folder", "site"})
        repo, folder = row.get("repository"), row.get("folder")
        require(matches(NAME + "/" + NAME, repo) and repo.casefold() not in identities)
        require(folder is None or matches(NAME, folder))
        identities.add(repo.casefold())
        result.projects[key] = (repo, folder)
        if "site" not in row:
            continue
        site = row["site"]
        require(
            type(site) is dict
            and site.keys() in ({"host", "title", "provider"}, {"host", "title", "provider", "control"})
        )
        host, title, provider = site["host"], site["title"], site["provider"]
        require(matches(rf"{LABEL}(?:\.{LABEL})+", host) and len(host) <= 253 and host not in hosts)
        require(host.rsplit(".", 1)[1].isalpha())
        require(isinstance(title, str) and 1 <= len(title.strip()) <= 128 and title.isprintable())
        require(provider in ("Netlify", "Hostinger VPS", "Other"))
        hosts.add(host)
        result.sites[key] = (provider, host, title)
        if "control" not in site:
            continue
        control = site["control"]
        require(type(control) is dict and type(control.get("repository_id")) is int)
        require(
            control["repository_id"] > 0 and control["repository_id"] not in result.repositories.values()
        )
        if provider == "Netlify":
            require(control.keys() == {"repository_id", "site_id"})
            require(matches(LABEL + r"\.netlify\.app", host))
            site_id = control["site_id"]
            require(matches(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", site_id))
            require(site_id not in result.site_ids.values())
            result.site_ids[key] = site_id
        else:
            require(provider == "Hostinger VPS" and result.coordinator_ip)
            require(control.keys() == {"repository_id", "services"})
            services = control["services"]
            require(type(services) is list and 1 <= len(services) <= 8)
            pairs = []
            for pair in services:
                require(type(pair) is list and len(pair) == 2 and all(matches(LABEL, s) for s in pair))
                require(
                    tuple(pair) not in pairs
                    and all(tuple(pair) not in group for group in result.services.values())
                )
                pairs.append(tuple(pair))
            result.services[key] = tuple(pairs)
        result.repositories[key] = control["repository_id"]
    return result


def unique(pairs):
    require(len(pairs) == len(dict(pairs)))
    return dict(pairs)


def load(root=ROOT):
    if os.getenv("EDEN_CONNECTIONS") != "1":
        return Bindings()
    directory = root / ".local"
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077)
    fd = os.open(directory / "connections.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077)
        raw = stream.read(65537)
    require(len(raw) <= 65536)
    return parse(json.loads(raw, object_pairs_hook=unique))


_bindings = load()
PROJECTS = _bindings.projects
SITES = _bindings.sites
REPOSITORIES = _bindings.repositories
SITE_IDS = _bindings.site_ids
SERVICES = _bindings.services
COORDINATOR_IP = _bindings.coordinator_ip
COORDINATOR_USER = _bindings.coordinator_user
COORDINATOR_DASHBOARD = _bindings.coordinator_dashboard
