"""Domain handlers for requests already admitted by the console's shared session guard."""

import re
from typing import Any, Callable
from urllib.parse import SplitResult, parse_qs

from console import touch
from console.evidence import bounded
from console.hostinger import SetupError

Send = Callable[..., None]


def workspace(server: Any, route: SplitResult, send: Send) -> None:
    if route.path == "/api/projects/status" and not route.query:
        projects = server.projects
        send(200, dict(projects.sync.status(), hosting=projects.site_status()))
    elif route.path == "/api/projects/memory" and route.query:
        query = parse_qs(route.query, strict_parsing=True, keep_blank_values=True, max_num_fields=4)
        send(200, server.projects.memory(query))
    elif route.path == "/api/tool" and route.query == "projects":
        send(200, server.projects.encode(lambda: server.workspace("projects")))
    elif route.path == "/api/tool" and route.query in {
        "missions",
        "settings",
        "worker",
    }:
        send(200, server.workspace(route.query))
    else:
        send(404, {"error": "Unknown local endpoint"})


def observations(server: Any, route: SplitResult, send: Send) -> None:
    if route.path == "/api/observation":
        query = parse_qs(route.query, strict_parsing=True, keep_blank_values=True, max_num_fields=2)
        if (
            set(query) - {"revision", "workload"}
            or len(query.get("revision", [])) != 1
            or not re.fullmatch("[a-f0-9]{24}", query["revision"][0])
            or len(query.get("workload", [""])) != 1
        ):
            raise ValueError("Invalid observation")
        send(
            200,
            server.overview.detail(query["revision"][0], query.get("workload", [None])[0]),
        )
    elif route.path == "/api/connections" and not route.query:
        send(200, server.links.view())
    elif route.path == "/api/response/guide" and not route.query:
        send(200, bounded(server.project / "docs/response.md", 32768), "text/plain")
    elif route.path == "/api/threats" and (
        not route.query or re.fullmatch(r"history=(?:coordinator|server-[a-z][a-z0-9-]{0,47})", route.query)
    ):
        data = server.response_controls.snapshot(history=route.query.removeprefix("history="))
        data["touch_id"] = touch.status(server.project)
        send(200, data)
    else:
        send(404, {"error": "Unknown local endpoint"})


def host_action(
    server: Any, route: SplitResult, session: dict[str, Any], payload: dict[str, Any], send: Send
) -> None:
    if route.path == "/api/mitigation" and not route.query:
        try:
            send(200, server.mitigations.request(session, payload))
        except (ValueError, KeyError, TypeError, OSError):
            send(422, {"error": "Check the island, live readings, inventory and approval again."})
    elif route.path == "/api/response" and not route.query:
        try:
            send(200, server.response_controls.request(session, payload))
        except (ValueError, KeyError, TypeError, OSError):
            send(
                422,
                {"error": "The reading, scope or review changed. Review the current options again."},
            )
    elif route.path == "/api/threats" and not route.query:
        try:
            send(200, server.response_controls.snapshot(change=payload))
        except (ValueError, KeyError, TypeError, OSError):
            send(422, {"error": "Check this server’s registration and monitoring permissions."})
    elif route.path == "/api/servers" and not route.query:
        try:
            send(200, server.setup.request(session, payload))
        except SetupError as error:
            send(422, {"error": str(error)})
    else:
        send(404, {"error": "Unknown local endpoint"})
