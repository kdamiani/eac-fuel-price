import os
import socket
import unittest
from unittest import mock

from eac_fuel_price import homeassistant
from eac_fuel_price.homeassistant import HomeAssistant, HomeAssistantError
from tests.helpers import TOKEN, FakeServer, RawServer, answer_raw, redirect_to, respond, stay_silent

ENTITY = "input_number.price"


class GetNumberTest(unittest.TestCase):
    def test_reads_the_state_as_a_number(self) -> None:
        with FakeServer(state="0.3358") as server:
            self.assertEqual(HomeAssistant(server.url, TOKEN).get_number(ENTITY), 0.3358)
            self.assertEqual(server.requests, ["/api/states/" + ENTITY])

    def test_sends_the_token_as_a_bearer_header_and_nowhere_else(self) -> None:
        with FakeServer() as server:
            HomeAssistant(server.url, TOKEN).get_number(ENTITY)
        self.assertEqual(server.headers[0]["authorization"], "Bearer " + TOKEN)
        self.assertNotIn(TOKEN, server.requests[0])

    def test_a_trailing_slash_in_the_url_is_not_sent_twice(self) -> None:
        # http.server rewrites a path that starts with //, so the raw request line is what shows it
        for suffix in ("", "/", "///"):
            with self.subTest(suffix=suffix), RawServer() as server:
                HomeAssistant(server.url + suffix, TOKEN).get_number(ENTITY)
                self.assertEqual(server.request_lines, [f"GET /api/states/{ENTITY} HTTP/1.1"])

    def test_the_path_of_the_url_is_kept(self) -> None:
        with RawServer() as server:
            HomeAssistant(server.url + "/ha/", TOKEN).get_number(ENTITY)
        self.assertEqual(server.request_lines, [f"GET /ha/api/states/{ENTITY} HTTP/1.1"])

    def test_unknown_and_unavailable_are_none(self) -> None:
        for state in ("unknown", "unavailable"):
            with self.subTest(state=state), FakeServer(state=state) as server:
                self.assertIsNone(HomeAssistant(server.url, TOKEN).get_number(ENTITY))

    def test_a_state_that_is_not_a_finite_number(self) -> None:
        for state in ("on", "", "nan", "inf", "-inf", "0,3"):
            with (
                self.subTest(state=state),
                FakeServer(state=state) as server,
                self.assertRaisesRegex(HomeAssistantError, "does not hold a number"),
            ):
                HomeAssistant(server.url, TOKEN).get_number(ENTITY)

    def test_answers_of_the_wrong_shape(self) -> None:
        for body in (b'{"state": 5}', b"[]", b'{"entity_id": "x"}', b"null", b'{"state": null}'):
            with (
                self.subTest(body=body),
                FakeServer() as server,
                self.assertRaisesRegex(HomeAssistantError, "does not hold a number"),
            ):
                server.on_get = respond(body)
                HomeAssistant(server.url, TOKEN).get_number(ENTITY)

    def test_an_answer_that_is_not_json(self) -> None:
        for body in (b"<html>login</html>", b"", b"\xff\xfe", b"[" * 100_000):
            with (
                self.subTest(body=body[:10]),
                FakeServer() as server,
                self.assertRaisesRegex(HomeAssistantError, "did not answer with JSON"),
            ):
                server.on_get = respond(body)
                HomeAssistant(server.url, TOKEN).get_number(ENTITY)

    def test_missing_helper_says_to_create_it(self) -> None:
        with (
            FakeServer(state=None) as server,
            self.assertRaisesRegex(HomeAssistantError, "HTTP 404.*the helper does not exist"),
        ):
            HomeAssistant(server.url, TOKEN).get_number(ENTITY)

    def test_wrong_token(self) -> None:
        with FakeServer() as server, self.assertRaisesRegex(HomeAssistantError, r"HTTP 401 \(check the access token\)"):
            HomeAssistant(server.url, "wrong").get_number(ENTITY)

    def test_no_error_message_contains_the_token(self) -> None:
        cases = [
            (FakeServer(state=None), "404"),
            (FakeServer(), "garbage"),
        ]
        for server, kind in cases:
            with self.subTest(kind=kind), server:
                if kind == "garbage":
                    server.on_get = respond(b"not json")
                with self.assertRaises(HomeAssistantError) as caught:
                    HomeAssistant(server.url, TOKEN).get_number(ENTITY)
                self.assertNotIn(TOKEN, str(caught.exception))

    def test_unreachable(self) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with self.assertRaisesRegex(HomeAssistantError, "calling Home Assistant"):
            HomeAssistant(f"http://127.0.0.1:{port}", TOKEN, seconds=2).get_number(ENTITY)

    def test_a_server_that_never_answers_runs_into_the_time_limit(self) -> None:
        with FakeServer() as server:
            server.on_get = stay_silent(3)
            with self.assertRaisesRegex(HomeAssistantError, "no complete answer within 0.5 seconds"):
                HomeAssistant(server.url, TOKEN, seconds=0.5).get_number(ENTITY)

    def test_an_answer_over_the_size_limit(self) -> None:
        with (
            FakeServer() as server,
            mock.patch.object(homeassistant, "MAX_ANSWER_BYTES", 20),
            self.assertRaisesRegex(HomeAssistantError, "larger than 20 bytes"),
        ):
            HomeAssistant(server.url, TOKEN).get_number(ENTITY)


class ProxyTest(unittest.TestCase):
    """The token goes to the address given and nowhere else, so an environment proxy must not see the request."""

    def test_the_limits_the_readme_names(self) -> None:
        self.assertEqual(homeassistant.SECONDS, 30)
        self.assertEqual(homeassistant.MAX_ANSWER_BYTES, 1024 * 1024)

    def test_the_environment_proxy_is_ignored(self) -> None:
        with FakeServer() as proxy, mock.patch.dict(os.environ, {"http_proxy": proxy.url, "HTTP_PROXY": proxy.url}):
            with self.assertRaisesRegex(HomeAssistantError, "calling Home Assistant"):
                HomeAssistant("http://ha-target.test:8123", TOKEN, seconds=5).get_number(ENTITY)
            with self.assertRaisesRegex(HomeAssistantError, "calling Home Assistant"):
                HomeAssistant("http://ha-target.test:8123", TOKEN, seconds=5).set_number(ENTITY, 0.3)
        self.assertEqual((proxy.requests, proxy.headers), ([], []))


class SetNumberTest(unittest.TestCase):
    def test_calls_the_set_value_service(self) -> None:
        with FakeServer() as server:
            HomeAssistant(server.url, TOKEN).set_number(ENTITY, 0.3358)
        self.assertEqual(
            server.writes, [{"path": "/api/services/input_number/set_value", "entity_id": ENTITY, "value": 0.3358}]
        )
        self.assertEqual(server.headers[0]["authorization"], "Bearer " + TOKEN)
        self.assertEqual(server.headers[0]["content-type"], "application/json")

    def test_wrong_token_writes_nothing(self) -> None:
        with FakeServer() as server, self.assertRaisesRegex(HomeAssistantError, "HTTP 401"):
            HomeAssistant(server.url, "wrong").set_number(ENTITY, 0.1)
        self.assertEqual(server.writes, [])

    def test_only_the_status_of_the_write_counts(self) -> None:
        for body in (b"", b"not json", b"[]", b'{"a": 1}'):
            with self.subTest(body=body), FakeServer() as server:
                server.on_post = respond(body)
                HomeAssistant(server.url, TOKEN).set_number(ENTITY, 0.3)

    def test_a_refused_value_names_the_helper_settings(self) -> None:
        with FakeServer() as server:
            server.on_post = respond(b'{"message": "Value 9 for input_number.price is out of range"}', code=400)
            with self.assertRaisesRegex(HomeAssistantError, r"HTTP 400 \(.*min, max and step"):
                HomeAssistant(server.url, TOKEN).set_number(ENTITY, 9.0)

    def test_an_answer_that_is_not_http_is_a_failure_of_the_write(self) -> None:
        with FakeServer() as server:
            server.on_post = answer_raw(b"not http\r\n\r\n")
            with self.assertRaisesRegex(HomeAssistantError, "could not be processed"):
                HomeAssistant(server.url, TOKEN).set_number(ENTITY, 0.3)

    def test_values_that_are_not_numbers_are_never_sent(self) -> None:
        with FakeServer() as server:
            for value in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(value=value), self.assertRaisesRegex(HomeAssistantError, "refusing to write"):
                    HomeAssistant(server.url, TOKEN).set_number(ENTITY, value)
        self.assertEqual(server.requests, [])


class RedirectTest(unittest.TestCase):
    """A redirect must never carry the token to another address, and never turn a write into a silent read."""

    def test_a_redirected_read_stops_and_the_target_sees_nothing(self) -> None:
        for code in (301, 302, 307, 308):
            with self.subTest(code=code), FakeServer() as target, FakeServer() as server:
                server.on_get = redirect_to(target.url, code)
                with self.assertRaisesRegex(HomeAssistantError, "redirects are not followed"):
                    HomeAssistant(server.url, TOKEN).get_number(ENTITY)
                self.assertEqual((target.requests, target.headers), ([], []))

    def test_a_redirected_write_is_an_error_not_a_success(self) -> None:
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code), FakeServer() as target, FakeServer() as server:
                server.on_post = redirect_to(target.url, code)
                with self.assertRaisesRegex(HomeAssistantError, f"HTTP {code}, redirects are not followed"):
                    HomeAssistant(server.url, TOKEN).set_number(ENTITY, 0.3)
                self.assertEqual((target.requests, target.headers, server.writes), ([], [], []))


class ValidationTest(unittest.TestCase):
    def test_only_input_number_helpers_are_accepted_and_nothing_is_sent_otherwise(self) -> None:
        bad = (
            "sensor.price",
            "number.price",
            "input_number.",
            "input_number.a/../b",
            "input_number.A",
            "input_number.a b",
            "input_number.a\n",
            "input_number.a?x=1",
            "price",
            "",
        )
        with FakeServer() as server:
            home = HomeAssistant(server.url, TOKEN)
            for entity in bad:
                with (
                    self.subTest(entity=entity, call="get"),
                    self.assertRaisesRegex(HomeAssistantError, "input_number"),
                ):
                    home.get_number(entity)
                with (
                    self.subTest(entity=entity, call="set"),
                    self.assertRaisesRegex(HomeAssistantError, "input_number"),
                ):
                    home.set_number(entity, 1.0)
        self.assertEqual(server.requests, [])

    def test_the_entity_is_shown_escaped(self) -> None:
        with FakeServer() as server, self.assertRaises(HomeAssistantError) as caught:
            HomeAssistant(server.url, TOKEN).get_number("input_number.a\x1b[31m")
        self.assertNotIn("\x1b", str(caught.exception))

    def test_a_valid_name_with_digits_and_underscores(self) -> None:
        with FakeServer() as server:
            HomeAssistant(server.url, TOKEN).get_number("input_number.electricity_price_kwh_2")

    def test_url_scheme_and_credentials(self) -> None:
        for url in ("ftp://homeassistant.local", "http://user:pw@homeassistant.local", "homeassistant.local", ""):
            with self.subTest(url=url), self.assertRaisesRegex(HomeAssistantError, "Home Assistant URL: "):
                HomeAssistant(url, TOKEN)

    def test_a_url_with_a_query_or_a_fragment(self) -> None:
        # the tool appends /api/... itself, so anything after a ? or # would swallow the path
        for url in (
            "http://ha.local:8123?x=1",
            "http://ha.local:8123/#top",
            "http://ha.local:8123/?",
            "http://ha.local#",
        ):
            with self.subTest(url=url), self.assertRaisesRegex(HomeAssistantError, "must not contain a \\? or a #"):
                homeassistant.check_base_url(url)
                HomeAssistant(url, TOKEN)

    def test_the_public_checks_accept_what_the_client_accepts(self) -> None:
        homeassistant.check_base_url("http://homeassistant.local:8123/")
        homeassistant.check_entity("input_number.electricity_price_kwh")
        with self.assertRaisesRegex(HomeAssistantError, "input_number helper"):
            homeassistant.check_entity("sensor.price")

    def test_a_token_with_characters_a_token_cannot_have(self) -> None:
        for token in ("", "two words", "line\nbreak", "tab\there", "t\u00f6ken", "abc\r\nX-Evil: 1", "x" * 10 + "\x00"):
            with self.subTest(token=ascii(token)), self.assertRaises(HomeAssistantError) as caught:
                HomeAssistant("http://127.0.0.1:1", token)
            for part in (token, ascii(token)):
                if len(part) > 3:
                    self.assertNotIn(part, str(caught.exception))

    def test_the_kinds_of_token_home_assistant_issues_are_accepted(self) -> None:
        jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJhYmMifQ.c2lnbmF0dXJlLV8tMDk"
        HomeAssistant("http://127.0.0.1:1", jwt)
        HomeAssistant("http://127.0.0.1:1", "abc_-.~+/=")
