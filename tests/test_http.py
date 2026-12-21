import contextlib
import os
import threading
import time
import unittest
import urllib.request
from typing import Any
from unittest import mock

from eac_fuel_price import _http
from tests.helpers import (
    FakeServer,
    announce_more_than_sent,
    answer_raw,
    drip,
    drip_raw,
    redirect_to,
    stay_silent,
)


def get(url: str, *, seconds: float = 5, max_bytes: int = 1024, follow_redirects: bool = False) -> bytes:
    return _http.request(url, seconds=seconds, max_bytes=max_bytes, follow_redirects=follow_redirects)


class CheckUrlTest(unittest.TestCase):
    def assert_rejected(self, url: str, message: str) -> None:
        with self.assertRaisesRegex(_http.HttpError, message):
            _http.check_url(url)

    def test_accepts_http_and_https(self) -> None:
        for url in ("http://homeassistant.local:8123", "https://example.org/path", "http://[::1]:8123"):
            with self.subTest(url=url):
                _http.check_url(url)

    def test_other_schemes_and_missing_hosts(self) -> None:
        for url in ("ftp://example.org", "file:///etc/hosts", "example.org", "http://", "javascript:alert(1)"):
            with self.subTest(url=url):
                self.assert_rejected(url, "must start with http:// or https://")

    def test_spaces_and_control_characters(self) -> None:
        for url in (
            "http://exa mple.org",
            "http://example.org/\n",
            "http://example.org/\x1b[0m",
            "http://a/\x7f",
            "http://a/\x00b",
            "http://a/\x1fb",
        ):
            with self.subTest(url=repr(url)):
                self.assert_rejected(url, "space or a control character")

    def test_broken_brackets_and_ports(self) -> None:
        for url in ("https://[::1", "http://example.org:abc", "http://example.org:99999"):
            with self.subTest(url=url):
                self.assert_rejected(url, "not valid")

    def test_credentials_in_the_url(self) -> None:
        self.assert_rejected("http://user:secret@example.org", "user name or password")
        self.assert_rejected("http://user@example.org", "user name or password")


def request_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "eac-fuel-price-request"]


class RequestTest(unittest.TestCase):
    def assert_request_thread_ends(self, others: list[threading.Thread], within: float = 1.5) -> None:
        """A request given up on must not go on reading in the background for as long as the server likes.

        `others` are the request threads that were alive before: an earlier test may have left one running.
        """
        end = time.monotonic() + within
        while (new := [t for t in request_threads() if t not in others]) and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(new, [])

    def test_returns_the_body(self) -> None:
        with FakeServer() as server:
            self.assertEqual(get(server.url + "/fuel", max_bytes=10_000_000)[:15], b"<!doctype html>")

    def test_http_errors_carry_the_status(self) -> None:
        with FakeServer() as server, self.assertRaises(_http.HttpError) as caught:
            get(server.url + "/nothing")
        self.assertEqual((caught.exception.status, str(caught.exception)), (404, "HTTP 404"))

    def test_unreachable_server(self) -> None:
        with FakeServer() as server:
            url = server.url + "/fuel"
        with self.assertRaises(_http.HttpError) as caught:
            get(url, seconds=2)
        self.assertIsNone(caught.exception.status)

    def test_an_answer_that_is_not_http(self) -> None:
        with FakeServer() as server:
            server.on_get = answer_raw(b"this is not http\r\n\r\n")
            with self.assertRaisesRegex(_http.HttpError, "could not be processed"):
                get(server.url + "/fuel")

    def test_a_chunked_answer_cut_off_is_an_error(self) -> None:
        with FakeServer() as server:
            server.on_get = answer_raw(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n")
            with self.assertRaisesRegex(_http.HttpError, "could not be processed"):
                get(server.url + "/fuel")

    def test_a_header_the_library_refuses_is_never_repeated_in_the_error(self) -> None:
        with FakeServer() as server, self.assertRaises(_http.HttpError) as caught:
            _http.request(
                server.url + "/fuel",
                headers={"Authorization": "Bearer secret-value\nX-Injected: 1"},
                seconds=5,
                max_bytes=1000,
                follow_redirects=False,
            )
        self.assertNotIn("secret-value", str(caught.exception))
        self.assertEqual(server.requests, [])

    def test_an_answer_cut_short_is_an_error_not_a_smaller_page(self) -> None:
        with FakeServer() as server:
            server.on_get = announce_more_than_sent(1000, b"only ten b")
            with self.assertRaisesRegex(_http.HttpError, "ended before its announced length"):
                get(server.url + "/fuel")

    def test_an_answer_over_the_size_limit(self) -> None:
        with FakeServer(page=b"x" * 5000) as server, self.assertRaisesRegex(_http.HttpError, "larger than 1000 bytes"):
            get(server.url + "/fuel", max_bytes=1000)

    def test_an_answer_exactly_at_the_size_limit_is_fine(self) -> None:
        with FakeServer(page=b"x" * 1000) as server:
            self.assertEqual(len(get(server.url + "/fuel", max_bytes=1000)), 1000)

    def test_a_server_that_never_answers_runs_into_the_time_limit(self) -> None:
        with FakeServer() as server:
            server.on_get = stay_silent(3)
            others = request_threads()
            started = time.monotonic()
            with self.assertRaisesRegex(_http.HttpError, "no complete answer within 0.5 seconds"):
                get(server.url + "/fuel", seconds=0.5)
            self.assertLess(time.monotonic() - started, 2.5)
            self.assert_request_thread_ends(
                others
            )  # the single wait ends with the limit, long before the server hangs up

    def test_a_server_that_drips_runs_into_the_total_time_limit(self) -> None:
        with FakeServer() as server:
            server.on_get = drip(total=60, pause=0.05)  # 3 s for the whole answer, each wait far below the limit
            others = request_threads()
            started = time.monotonic()
            with self.assertRaisesRegex(_http.HttpError, "no complete answer within 0.5 seconds"):
                get(server.url + "/fuel", seconds=0.5)
            self.assertLess(time.monotonic() - started, 2.5)
            self.assert_request_thread_ends(others)  # it stops reading at the limit, not when the server is done

    def test_a_server_that_drips_before_the_body_runs_into_the_total_time_limit(self) -> None:
        # The standard library limits each single wait, not the sum: all three of these keep every wait short.
        status_and_headers = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
        interim = b"HTTP/1.1 100 Continue\r\n\r\n" * 3 + status_and_headers
        chunked = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5;" + b"x" * 40 + b"\r\nhello\r\n0\r\n\r\n"
        for name, raw in (("headers", status_and_headers), ("100 Continue", interim), ("chunk extension", chunked)):
            with self.subTest(name=name), FakeServer() as server:
                server.on_get = drip_raw(raw, pause=0.05)
                started = time.monotonic()
                with self.assertRaisesRegex(_http.HttpError, "no complete answer within 0.5 seconds"):
                    get(server.url + "/fuel", seconds=0.5)
                self.assertLess(time.monotonic() - started, 2.0)

    def test_the_same_slow_answers_pass_when_the_limit_is_generous(self) -> None:
        with FakeServer() as server:
            server.on_get = drip_raw(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok", pause=0.005)
            self.assertEqual(get(server.url + "/fuel", seconds=10), b"ok")

    def test_an_answer_with_chunks_is_read_and_its_length_is_not_compared(self) -> None:
        with FakeServer() as server:
            server.on_get = answer_raw(
                b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Length: 999\r\n\r\n5\r\nhello\r\n0\r\n\r\n"
            )
            self.assertEqual(get(server.url + "/fuel"), b"hello")

    def test_an_answer_without_a_body_may_still_announce_a_length(self) -> None:
        with FakeServer() as server:
            server.on_get = answer_raw(b"HTTP/1.1 204 No Content\r\nContent-Length: 5\r\n\r\n")
            self.assertEqual(get(server.url + "/fuel"), b"")


class ProxyTest(unittest.TestCase):
    """A proxy named in the environment sees every request that is sent through it: a request with a token must not."""

    TARGET = (
        "http://eac-target.test:8123/api/states/input_number.price"  # a name nothing resolves: only a proxy knows it
    )

    def environment(self, proxy: str) -> contextlib.AbstractContextManager[Any]:
        return mock.patch.dict(os.environ, {"http_proxy": proxy, "HTTP_PROXY": proxy})

    def test_the_environment_proxy_is_used_by_default(self) -> None:
        with FakeServer() as proxy, self.environment(proxy.url), self.assertRaises(_http.HttpError):
            get(self.TARGET)  # the fake proxy has no such page, but it is the one that was asked
        self.assertEqual(proxy.requests, [self.TARGET])

    def test_without_the_proxy_it_goes_straight_to_the_host_and_the_proxy_sees_nothing(self) -> None:
        with FakeServer() as proxy, self.environment(proxy.url), self.assertRaises(_http.HttpError):
            _http.request(self.TARGET, seconds=5, max_bytes=1000, follow_redirects=False, use_proxy=False)
        self.assertEqual(proxy.requests, [])


class RedirectTest(unittest.TestCase):
    def test_not_followed_when_not_asked_for(self) -> None:
        with FakeServer() as target, FakeServer() as server:
            server.on_get = redirect_to(target.url)
            with self.assertRaises(_http.HttpError) as caught:
                get(server.url + "/fuel", follow_redirects=False)
            self.assertEqual(caught.exception.status, 302)
            self.assertEqual(target.requests, [])

    def test_followed_when_asked_for(self) -> None:
        with FakeServer(page=b"final") as target, FakeServer() as server:
            server.on_get = redirect_to(target.url)
            self.assertEqual(get(server.url + "/fuel", follow_redirects=True), b"final")
            self.assertEqual(target.requests, ["/fuel"])

    def test_a_redirect_to_another_scheme_or_down_from_https_is_refused(self) -> None:
        handler = _http._Redirects(follow=True)
        https = urllib.request.Request("https://example.org/a")
        plain = urllib.request.Request("http://example.org/a")
        headers = _http.http.client.HTTPMessage()
        for source, target, followed in (
            (https, "http://example.org/b", False),
            (https, "ftp://example.org/b", False),
            (https, "file:///etc/hosts", False),
            (plain, "ftp://example.org/b", False),
            (https, "https://example.org/b", True),
            (plain, "https://example.org/b", True),
            (plain, "http://example.org/b", True),
        ):
            with self.subTest(source=source.full_url, target=target):
                result = handler.redirect_request(source, None, 302, "Found", headers, target)  # type: ignore[arg-type]
                self.assertEqual(result is not None, followed)
