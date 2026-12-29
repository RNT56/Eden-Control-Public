"""One operator-approval boundary for interactive host installers."""

from pathlib import Path
from typing import Any, Callable

from deploy import secure

Authorize = Callable[[Path, str, dict[str, Any], str], object]


def approve_install(
    project: Path, action: str, scope: dict[str, Any], label: str, *, authorize: Authorize | None = None
) -> None:
    if not secure.configured(project):
        return
    if authorize is None:
        from console.touch import authorize as native

        authorize = native
    authorize(project, action, scope, label)
