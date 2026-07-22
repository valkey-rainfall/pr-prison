"""Tiny localhost-only HTTP server for the dashboard.

Serves exactly two things: the dashboard page and state.json. Binds to
127.0.0.1 explicitly — the dashboard is meant for the machine driving the
meeting-room screen, not the network. There is no authentication, which is
acceptable only because of the loopback-only bind; do not change the bind
address without adding auth.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path

BIND_HOST = "127.0.0.1"


def _index_html():
    return (resources.files("pr_prison") / "web" / "index.html").read_bytes()


def make_handler(state_path):
    index = _index_html()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send(200, "text/html; charset=utf-8", index)
            elif path == "/state.json":
                try:
                    body = Path(state_path).read_bytes()
                except FileNotFoundError:
                    self._send(404, "application/json", b'{"error": "no state yet"}')
                    return
                self._send(200, "application/json", body)
            else:
                self._send(404, "text/plain", b"not found")

        def _send(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass  # keep the poller's status line readable

    return Handler


def start_server(state_path, port):
    """Start the dashboard server in a daemon thread. Returns (server, url)."""
    server = ThreadingHTTPServer((BIND_HOST, port), make_handler(state_path))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://{BIND_HOST}:{server.server_address[1]}/"
