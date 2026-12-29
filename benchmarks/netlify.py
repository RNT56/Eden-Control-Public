"""Loopback HTTPS benchmark. The client can only reach a temporary server with a synthetic login."""

from contextlib import ExitStack
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import ssl
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from console import netlify  # noqa: E402
from tests.connections import fixtures  # noqa: E402
from tests.test_netlify import fixture  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    @property
    def site_path(self):
        return "/api/v1/sites/" + netlify.SITE_IDS["gallery"]

    def log_message(self, *args):
        pass

    def _respond(self):
        if (
            self.headers.get("Authorization") != "Bearer synthetic-local-only"
            or self.headers.get("Content-Length", "0") != "0"
        ):
            self.send_error(403)
            return
        if self.command == "GET" and self.path == self.site_path:
            self.server.reads += 1
            body = json.dumps(fixture(offline=self.server.offline)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        action = (
            "/enable"
            if self.server.offline
            else "/disable?reason=Operator-requested+downtime+via+Eden+Control"
        )
        if self.command == "PUT" and self.path == self.site_path + action:
            self.server.writes += 1
            self.server.offline = not self.server.offline
            self.send_response(204)
            self.end_headers()
            return
        self.send_error(404)

    do_GET = _respond
    do_PUT = _respond


def benchmark(root):
    key, cert, config = (root / name for name in ("server.key", "server.pem", "tls.cnf"))
    config.write_text(
        "[req]\ndistinguished_name=dn\nx509_extensions=ext\n[dn]\n[ext]\nsubjectAltName=IP:127.0.0.1\nbasicConstraints=critical,CA:TRUE\n"
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-x509",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-config",
            str(config),
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=20,
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert, key)
    client_context = ssl.create_default_context(cafile=cert)
    with fixtures(), ExitStack() as stack:
        provider, _, title = netlify.SITES["gallery"]
        netlify.SITES["gallery"] = (provider, "synthetic-gallery.netlify.app", title)
        server = stack.enter_context(HTTPServer(("127.0.0.1", 0), Handler))
        server.socket = server_context.wrap_socket(server.socket, server_side=True)
        server.reads = server.writes = 0
        server.offline = False
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)

        def connect(host, *, timeout, context):
            assert host == "api.netlify.com" and context is client_context
            return HTTPSConnection(*server.server_address, timeout=timeout, context=context)

        stack.enter_context(patch.object(netlify, "_login", return_value="synthetic-local-only"))
        stack.enter_context(patch.object(netlify, "_tls", return_value=client_context))
        stack.enter_context(patch.object(netlify, "HTTPSConnection", new=connect))
        reads, writes = [], []
        for index in range(34):
            start = time.perf_counter()
            prior = netlify.inspect("gallery")
            read = time.perf_counter()
            target = "offline" if index % 2 == 0 else "online"
            netlify.change("gallery", target, prior)
            write = time.perf_counter()
            assert netlify.inspect("gallery")["status"] == target
            if index >= 3:
                reads.append((read - start) * 1000)
                writes.append((write - read) * 1000)
        assert server.reads == 68 and server.writes == 34 and not server.offline

    def stats(data):
        return dict(median_ms=round(statistics.median(data), 3), p95_ms=round(sorted(data)[29], 3))

    return dict(
        method="31 warm local HTTPS trials with a temporary certificate and synthetic site. No provider traffic.",
        total_gets=server.reads,
        total_puts=server.writes,
        read=stats(reads),
        change=stats(writes),
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        result = benchmark(Path(work))
    print(json.dumps(result, indent=2))
    if "--check" in sys.argv:
        assert max(result["read"]["p95_ms"], result["change"]["p95_ms"]) < 100
