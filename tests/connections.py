"""Test-only bindings. All provider access in tests must be simulated."""

from contextlib import contextmanager, ExitStack
from unittest.mock import patch

from adapters import settings


@contextmanager
def fixtures():
    projects = {
        "sample": ("example/sample-web", "sample-web"),
        "shop": ("example/demo-store", None),
        "portal": ("example/portal", "portal"),
        "database": ("example/database", "database"),
        "gallery": ("example/gallery", None),
        **{
            key: ("example/" + key, None)
            for key in ("alpha", "beta", "automation", "messages", "sample-lib")
        },
    }
    sites = {
        "sample": ("Hostinger VPS", "sample.lab.invalid", "Sample"),
        "portal": ("Hostinger VPS", "portal.lab.invalid", "Portal"),
        "database": ("Hostinger VPS", "database.invalid", "Café"),
        "shop": ("Netlify", "demo-store.invalid", "Shop"),
        "gallery": ("Netlify", "gallery.invalid", "Gallery"),
    }
    services = {"database": (("sample-stack", "api"),), "sample": (("one", "web"), ("two", "web"))}
    with ExitStack() as stack:
        for name, value in {
            "PROJECTS": projects,
            "SITES": sites,
            "SERVICES": services,
            "SITE_IDS": {"shop": "synthetic-store-id", "gallery": "synthetic-gallery-id"},
            "REPOSITORIES": {key: n for n, key in enumerate(sites, 100)},
        }.items():
            stack.enter_context(patch.dict(getattr(settings, name), value, clear=True))
        yield


def install(case):
    scope = ExitStack()
    case.addCleanup(scope.close)
    scope.enter_context(fixtures())
