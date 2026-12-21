"""A local HTTP server that plays the EAC page and a Home Assistant with one number helper."""

from __future__ import annotations

import datetime
import json
import socket
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "fuel-price-adjustment.html"
EXAMPLE_TARIFF = ROOT / "examples" / "tariff.toml"
TOKEN = "test-token"
# The day the fixture was taken. Its newest value is for monthly consumers November and bimonthly consumers December;
# the age check looks at the bimonthly label.
TODAY = datetime.date(2026, 12, 21)

Hook = Callable[[BaseHTTPRequestHandler], bool]

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October"]

HEADER = (
    '<tr><th rowspan="2">VOLTAGE</th><th rowspan="2">Fuel Adjustment<br /> Coefficient</th>'
    '<th rowspan="2">Monthly<br /> Consumers</th><th rowspan="2">Bimonthly<br /> Consumers</th>'
    '<th>Weighted Average Fuel Price</th><th colspan="2">Fuel Adjustment (cent/kWh)</th>'
    '<th rowspan="2">Revised Fuel Adjustment Price<br /> (cent/kWh)</th></tr>'
    "<tr><th>Euro</th><th>VOLTAGE</th><th>Total</th></tr>"
)

# months() starts with January/February, so with up to three rows the newest label is at most April
SYNTHETIC_TODAY = datetime.date(2026, 4, 10)


def row(voltage: str, monthly: str, bimonthly: str, revised: str) -> str:
    return (
        f"<tr><td>{voltage}</td><td>0,0002</td><td>{monthly}</td><td>{bimonthly}</td><td>700,00</td>"
        f"<td>{voltage}</td><td>10,5</td><td><strong>{revised}</strong></td></tr>"
    )


def page(*rows: str, header: str = HEADER) -> str:
    return "<html><body><table>" + header + "".join(rows) + "</table></body></html>"


def months(prices: list[str], voltage: str = "LOW") -> list[str]:
    """Rows for consecutive months starting with January/February; an empty price is an unpublished month."""
    return [row(voltage, MONTHS[i], MONTHS[i + 1], price) for i, price in enumerate(prices)]


class FakeServer:
    """GET /fuel is the page; /api/states/<entity> and /api/services/input_number/set_value are Home Assistant.

    `on_get` and `on_post` run first and return True when they have answered the request themselves.
    """

    def __init__(self, page: bytes | None = None, state: str | None = "0.3000") -> None:
        self.page = FIXTURE.read_bytes() if page is None else page
        self.state = state  # None: the helper does not exist
        self.store: Callable[[float], str] = str  # what Home Assistant keeps after a write
        self.writes: list[dict[str, Any]] = []
        self.requests: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.on_get: Hook | None = None
        self.on_post: Hook | None = None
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
                server.headers.append({key.lower(): value for key, value in self.headers.items()})
                if server.on_get is not None and server.on_get(self):
                    return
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
                server.headers.append({key.lower(): value for key, value in self.headers.items()})
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if server.on_post is not None and server.on_post(self):
                    return
                if self.path.startswith("/api/services/") and self._authorised():
                    server.writes.append({"path": self.path, **body})
                    server.state = server.store(body["value"])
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


def redirect_to(location: str, code: int = 302) -> Hook:
    def hook(handler: BaseHTTPRequestHandler) -> bool:
        handler.send_response(code)
        handler.send_header("Location", location + handler.path)
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return True

    return hook


def respond(body: bytes, code: int = 200, content_type: str = "application/json") -> Hook:
    def hook(handler: BaseHTTPRequestHandler) -> bool:
        handler.send_response(code)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
        return True

    return hook


def answer_raw(raw: bytes) -> Hook:
    """Send these exact bytes (not necessarily valid HTTP) and hang up."""

    def hook(handler: BaseHTTPRequestHandler) -> bool:
        handler.wfile.write(raw)
        return True

    return hook


def announce_more_than_sent(announced: int, sent: bytes) -> Hook:
    def hook(handler: BaseHTTPRequestHandler) -> bool:
        handler.send_response(200)
        handler.send_header("Content-Length", str(announced))
        handler.end_headers()
        handler.wfile.write(sent)
        return True

    return hook


def drip(total: int, pause: float) -> Hook:
    """Send `total` bytes, one per `pause` seconds, as a slow or hostile server would."""

    def hook(handler: BaseHTTPRequestHandler) -> bool:
        handler.send_response(200)
        handler.send_header("Content-Length", str(total))
        handler.end_headers()
        try:
            for _ in range(total):
                handler.wfile.write(b"x")
                handler.wfile.flush()
                time.sleep(pause)
        except OSError:
            pass  # the client gave up, which is what the test expects
        return True

    return hook


def drip_raw(raw: bytes, pause: float) -> Hook:
    """Send these exact bytes one at a time, `pause` seconds apart: a server that is slow before the body starts."""

    def hook(handler: BaseHTTPRequestHandler) -> bool:
        try:
            for index in range(len(raw)):
                handler.wfile.write(raw[index : index + 1])
                handler.wfile.flush()
                time.sleep(pause)
        except OSError:
            pass  # the client gave up, which is what the test expects
        return True

    return hook


class RawServer:
    """Answers every request with the same body and keeps the request line exactly as it came over the wire.

    http.server rewrites a path that starts with two slashes, so only a raw socket can show what a client really sent.
    """

    def __init__(self, body: bytes = b'{"state": "0.3000"}') -> None:
        self.request_lines: list[str] = []
        self._body = body
        self._listener = socket.socket()
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(5)
        self._listener.settimeout(0.05)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._listener.getsockname()[1]}"

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with connection:
                connection.settimeout(2)
                data = b""
                try:
                    while b"\r\n\r\n" not in data and (part := connection.recv(4096)):
                        data += part
                    self.request_lines.append(data.split(b"\r\n", 1)[0].decode("latin-1"))
                    head = f"HTTP/1.1 200 OK\r\nContent-Length: {len(self._body)}\r\nConnection: close\r\n\r\n"
                    connection.sendall(head.encode() + self._body)
                except OSError:
                    pass

    def __enter__(self) -> RawServer:
        self._thread.start()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self._stop.set()
        self._thread.join()
        self._listener.close()


def stay_silent(seconds: float) -> Hook:
    def hook(_handler: BaseHTTPRequestHandler) -> bool:
        time.sleep(seconds)
        return True

    return hook
