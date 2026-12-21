"""A local HTTP server that plays the EAC page and a Home Assistant with one number helper."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "fuel-price-adjustment.html"
EXAMPLE_TARIFF = ROOT / "examples" / "tariff.toml"
TOKEN = "test-token"


class FakeServer:
    """GET /fuel is the page; /api/states/<entity> and /api/services/<domain>/set_value are Home Assistant."""

    def __init__(self, page: bytes | None = None, state: str | None = "0.3000") -> None:
        self.page = FIXTURE.read_bytes() if page is None else page
        self.state = state  # None: the helper does not exist
        self.writes: list[dict[str, Any]] = []
        self.requests: list[str] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def _send(self, code: int, body: bytes, content_type: str = "application/json") -> None:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authorised(self) -> bool:
                if self.headers.get("Authorization") == "Bearer " + TOKEN:
                    return True
                self._send(401, b'{"message": "Unauthorized"}')
                return False

            def do_GET(self) -> None:
                server.requests.append(self.path)
                if self.path == "/fuel":
                    self._send(200, server.page, "text/html; charset=utf-8")
                elif self.path.startswith("/api/states/") and self._authorised():
                    if server.state is None:
                        self._send(404, b'{"message": "Entity not found."}')
                    else:
                        entity = self.path.rsplit("/", 1)[1]
                        self._send(200, json.dumps({"entity_id": entity, "state": server.state}).encode())
                elif not self.path.startswith("/api/"):
                    self._send(404, b"{}")

            def do_POST(self) -> None:
                server.requests.append(self.path)
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if self.path.startswith("/api/services/") and self._authorised():
                    server.writes.append({"path": self.path, **body})
                    server.state = str(body["value"])
                    self._send(200, b"[]")

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    def __enter__(self) -> FakeServer:
        self._thread.start()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join()
