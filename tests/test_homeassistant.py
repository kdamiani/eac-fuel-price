import socket
import unittest

from eac_fuel_price.homeassistant import HomeAssistant, HomeAssistantError
from tests.helpers import TOKEN, FakeServer


class GetNumberTest(unittest.TestCase):
    def test_reads_the_state_as_a_number(self) -> None:
        with FakeServer(state="0.3358") as server:
            self.assertEqual(HomeAssistant(server.url, TOKEN).get_number("input_number.price"), 0.3358)
            self.assertEqual(server.requests, ["/api/states/input_number.price"])

    def test_unknown_and_unavailable_are_none(self) -> None:
        for state in ("unknown", "unavailable"):
            with self.subTest(state=state), FakeServer(state=state) as server:
                self.assertIsNone(HomeAssistant(server.url, TOKEN).get_number("input_number.price"))

    def test_a_state_that_is_not_a_number(self) -> None:
        with FakeServer(state="on") as server, self.assertRaisesRegex(HomeAssistantError, "not a number"):
            HomeAssistant(server.url, TOKEN).get_number("input_number.price")

    def test_missing_helper_says_to_create_it(self) -> None:
        with (
            FakeServer(state=None) as server,
            self.assertRaisesRegex(HomeAssistantError, "HTTP 404.*create the helper"),
        ):
            HomeAssistant(server.url, TOKEN).get_number("input_number.price")

    def test_wrong_token(self) -> None:
        with FakeServer() as server, self.assertRaisesRegex(HomeAssistantError, "HTTP 401"):
            HomeAssistant(server.url, "wrong").get_number("input_number.price")

    def test_unreachable(self) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with self.assertRaisesRegex(HomeAssistantError, "calling Home Assistant failed"):
            HomeAssistant(f"http://127.0.0.1:{port}", TOKEN, timeout=2).get_number("input_number.price")


class SetNumberTest(unittest.TestCase):
    def test_calls_the_set_value_service_of_the_entity_domain(self) -> None:
        for entity, path in (
            ("input_number.price", "/api/services/input_number/set_value"),
            ("number.price", "/api/services/number/set_value"),
        ):
            with self.subTest(entity=entity), FakeServer() as server:
                HomeAssistant(server.url, TOKEN).set_number(entity, 0.3358)
                self.assertEqual(server.writes, [{"path": path, "entity_id": entity, "value": 0.3358}])

    def test_wrong_token_writes_nothing(self) -> None:
        with FakeServer() as server, self.assertRaisesRegex(HomeAssistantError, "HTTP 401"):
            HomeAssistant(server.url, "wrong").set_number("input_number.price", 0.1)
        self.assertEqual(server.writes, [])


class ValidationTest(unittest.TestCase):
    def test_only_number_helpers_are_accepted_and_nothing_is_sent_otherwise(self) -> None:
        with FakeServer() as server:
            home = HomeAssistant(server.url, TOKEN)
            for entity in ("sensor.price", "input_number.", "input_number.a/../b", "input_number.A", "price", ""):
                with self.subTest(entity=entity), self.assertRaisesRegex(HomeAssistantError, "input_number or number"):
                    home.get_number(entity)
                with (
                    self.subTest(entity=entity, call="set"),
                    self.assertRaisesRegex(HomeAssistantError, "input_number"),
                ):
                    home.set_number(entity, 1.0)
            self.assertEqual(server.requests, [])

    def test_url_scheme(self) -> None:
        with self.assertRaisesRegex(HomeAssistantError, "must start with http"):
            HomeAssistant("ftp://homeassistant.local", TOKEN)
