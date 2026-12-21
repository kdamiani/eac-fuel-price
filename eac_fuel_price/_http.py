"""The one way this tool makes an HTTP request, for the EAC page and for Home Assistant.

It checks the URL first, enforces one time limit for the whole request (name lookup, connection, headers and body) and
a size limit, refuses an answer that ended before its announced length, decides what happens on a redirect and whether
an environment proxy may be used, and turns every failure into an HttpError whose text cannot contain a request header
(and so never a token).
"""

from __future__ import annotations

import http.client
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import IO

from eac_fuel_price.errors import EacFuelPriceError

_CHUNK = 64 * 1024
_UNFIT_IN_URL = re.compile(r"[\x00-\x20\x7f]")
_NO_BODY = (204, 304)


class HttpError(EacFuelPriceError):
    """The request did not produce a complete, successful answer."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def check_url(url: str) -> None:
    if _UNFIT_IN_URL.search(url):
        raise HttpError("the URL contains a space or a control character")
    try:
        parts = urllib.parse.urlsplit(url)
        parts.port  # noqa: B018  (raises ValueError for a port that is not a number)
    except ValueError:
        raise HttpError("the URL is not valid (check brackets and the port)") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise HttpError("the URL must start with http:// or https:// and name a host")
    if parts.username is not None or parts.password is not None:
        raise HttpError("the URL must not contain a user name or password")


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only if asked to, only to http or https, and never from https down to http."""

    def __init__(self, follow: bool) -> None:
        self._follow = follow

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        old = urllib.parse.urlsplit(req.full_url).scheme
        new = urllib.parse.urlsplit(newurl).scheme
        if not self._follow or new not in ("http", "https") or (old == "https" and new == "http"):
            return None  # urllib then raises the redirect as an HTTPError
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read(response: http.client.HTTPResponse, max_bytes: int, deadline: float, timeout_text: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := response.read1(_CHUNK):  # one network read at a time, so the deadline is checked often
        total += len(chunk)
        if total > max_bytes:
            raise HttpError(f"the answer is larger than {max_bytes} bytes")
        chunks.append(chunk)
        if time.monotonic() > deadline:
            raise HttpError(timeout_text)
    body = b"".join(chunks)
    announced = response.headers.get("Content-Length", "")
    # With chunked framing, or for an answer that has no body, the announced length is not the length of what was read.
    if (
        not response.chunked
        and response.status not in _NO_BODY
        and announced.isascii()
        and announced.isdigit()
        and int(announced) != len(body)
    ):
        raise HttpError("the answer ended before its announced length")
    return body


def _send(
    prepared: urllib.request.Request,
    opener: urllib.request.OpenerDirector,
    seconds: float,
    max_bytes: int,
    timeout_text: str,
) -> bytes:
    deadline = time.monotonic() + seconds
    try:
        with opener.open(prepared, timeout=seconds) as response:
            return _read(response, max_bytes, deadline, timeout_text)
    except urllib.error.HTTPError as error:
        error.close()
        raise HttpError(f"HTTP {error.code}", status=error.code) from None
    except OSError as error:
        reason = getattr(error, "reason", error)
        raise HttpError(timeout_text if isinstance(reason, TimeoutError) else str(reason)) from None
    except (http.client.HTTPException, ValueError) as error:
        # Not the exception text: for a bad header value it would repeat the header, and with it the token.
        raise HttpError(f"the server's answer or the request could not be processed ({type(error).__name__})") from None


def request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    seconds: float,
    max_bytes: int,
    follow_redirects: bool,
    use_proxy: bool = True,
) -> bytes:
    """Answer body of a successful request, which must be complete within `seconds`.

    The request runs in a helper thread that this function stops waiting for after `seconds`: the standard library
    limits every single wait but not the whole request, so a server that sends its headers byte by byte, or a name
    lookup that does not return, could otherwise hold the program for ever. A request abandoned this way ends with the
    process (the thread is a daemon thread) or when its own socket gives up.

    With `use_proxy=False` an HTTP proxy named in the environment is not used. A request that carries a secret to a
    machine on the local network needs this: the proxy would see the secret.
    """
    check_url(url)
    timeout_text = f"no complete answer within {seconds:g} seconds"
    handlers: list[urllib.request.BaseHandler] = [_Redirects(follow_redirects)]
    if not use_proxy:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    prepared = urllib.request.Request(url, data=body, headers=headers or {}, method=method)  # noqa: S310
    outcome: list[bytes | HttpError] = []

    def work() -> None:
        try:
            outcome.append(_send(prepared, opener, seconds, max_bytes, timeout_text))
        except HttpError as error:
            outcome.append(error)
        except Exception as error:  # noqa: BLE001  (a thread must not die silently: the caller would wait for nothing)
            outcome.append(HttpError(f"the request failed unexpectedly ({type(error).__name__})"))

    worker = threading.Thread(target=work, name="eac-fuel-price-request", daemon=True)
    worker.start()
    worker.join(seconds)
    if not outcome:
        raise HttpError(timeout_text)
    result = outcome[0]
    if isinstance(result, HttpError):
        raise result
    return result
