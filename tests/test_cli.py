import contextlib
import io
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eac_fuel_price.cli import main
from tests.helpers import EXAMPLE_TARIFF, TOKEN, FakeServer

HEADER_ONLY_PAGE = b"<html><body><p>Under maintenance</p></body></html>"


class Run:
    def __init__(self, code: int, out: str, err: str) -> None:
        self.code, self.out, self.err = code, out, err


def run(server: FakeServer, *extra: str, token: str | None = TOKEN, tariff: Path = EXAMPLE_TARIFF) -> Run:
    argv = ["--tariff", str(tariff), "--source-url", server.url + "/fuel", *extra]
    env = {"HA_TOKEN": token} if token is not None else {}
    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.dict(os.environ, env, clear=True),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        code = main(argv)
    return Run(code, out.getvalue(), err.getvalue())


class PrintOnlyTest(unittest.TestCase):
    def test_without_a_home_assistant_url_it_only_prints(self) -> None:
        with FakeServer() as server:
            result = run(server)
        self.assertEqual(result.code, 0)
        self.assertIn("monthly consumers November, bimonthly consumers December (LOW voltage)", result.out)
        self.assertIn("fuel adjustment 9.6314 c/kWh, price 0.3358 EUR/kWh", result.out)
        self.assertEqual(server.requests, ["/fuel"])

    def test_voltage_level_changes_the_price(self) -> None:
        with FakeServer() as server:
            result = run(server, "--voltage", "high")
        self.assertIn("(HIGH voltage): fuel adjustment 9.1788 c/kWh, price 0.3310 EUR/kWh", result.out)


class HomeAssistantTest(unittest.TestCase):
    def test_a_changed_price_is_written_and_notified(self) -> None:
        with FakeServer(state="0.3000") as server, tempfile.TemporaryDirectory() as folder:
            sink = Path(folder) / "message.txt"
            notify = shlex.join([sys.executable, "-c", f"import sys; open({str(sink)!r}, 'w').write(sys.stdin.read())"])
            result = run(server, "--ha-url", server.url, "--notify-command", notify)
            message = sink.read_text(encoding="utf-8")
        self.assertEqual(result.code, 0, result.err)
        self.assertIn("in Home Assistant 0.3000", result.out)
        self.assertEqual(
            server.writes,
            [
                {
                    "path": "/api/services/input_number/set_value",
                    "entity_id": "input_number.electricity_price_kwh",
                    "value": 0.3358,
                }
            ],
        )
        self.assertIn("Electricity price updated: 0.3000 -> 0.3358 EUR/kWh", message)
        self.assertIn("Fuel adjustment November: 9.6314 c/kWh", message)

    def test_the_notify_command_is_not_run_through_a_shell(self) -> None:
        with FakeServer(state="0.3000") as server, tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "shell-ran-this"
            first = shlex.join([sys.executable, "-c", "pass"])
            second = shlex.join([sys.executable, "-c", f"open({str(marker)!r}, 'w').write('x')"])
            result = run(server, "--ha-url", server.url, "--notify-command", f"{first} ; {second}")
            shell_ran_it = marker.exists()
        self.assertEqual(result.code, 0, result.err)
        self.assertFalse(shell_ran_it)

    def test_an_unchanged_price_writes_and_notifies_nothing(self) -> None:
        with FakeServer(state="0.3358") as server, tempfile.TemporaryDirectory() as folder:
            sink = Path(folder) / "message.txt"
            notify = shlex.join([sys.executable, "-c", f"open({str(sink)!r}, 'w').write('called')"])
            result = run(server, "--ha-url", server.url, "--notify-command", notify)
            called = sink.exists()
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(server.writes, [])
        self.assertFalse(called)

    def test_dry_run_reads_but_changes_nothing(self) -> None:
        with FakeServer(state="0.3000") as server:
            result = run(server, "--ha-url", server.url, "--dry-run")
        self.assertEqual(result.code, 0, result.err)
        self.assertIn("in Home Assistant 0.3000", result.out)
        self.assertEqual(server.writes, [])

    def test_an_unknown_state_is_overwritten(self) -> None:
        with FakeServer(state="unknown") as server:
            result = run(server, "--ha-url", server.url)
        self.assertEqual(result.code, 0, result.err)
        self.assertIn("in Home Assistant unknown", result.out)
        self.assertEqual(len(server.writes), 1)

    def test_another_entity(self) -> None:
        with FakeServer() as server:
            run(server, "--ha-url", server.url, "--entity", "input_number.other")
        self.assertEqual(server.writes[0]["entity_id"], "input_number.other")

    def test_token_from_a_file_with_a_trailing_newline(self) -> None:
        with FakeServer() as server, tempfile.TemporaryDirectory() as folder:
            token_file = Path(folder) / "token"
            token_file.write_text(TOKEN + "\n", encoding="utf-8")
            result = run(server, "--ha-url", server.url, "--ha-token-file", str(token_file), token=None)
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(len(server.writes), 1)


class FailureTest(unittest.TestCase):
    def test_changed_page_layout_fails_loudly_and_changes_nothing(self) -> None:
        with FakeServer(page=HEADER_ONLY_PAGE) as server:
            result = run(server, "--ha-url", server.url)
        self.assertEqual(result.code, 1)
        self.assertIn("eac-fuel-price: layout changed", result.err)
        self.assertEqual(server.writes, [])

    def test_missing_token(self) -> None:
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url, token=None)
        self.assertEqual(result.code, 1)
        self.assertIn("no access token", result.err)
        self.assertEqual(server.writes, [])

    def test_missing_helper(self) -> None:
        with FakeServer(state=None) as server:
            result = run(server, "--ha-url", server.url)
        self.assertEqual(result.code, 1)
        self.assertIn("create the helper first", result.err)

    def test_unreadable_token_file(self) -> None:
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url, "--ha-token-file", "/nonexistent/token", token=None)
        self.assertEqual(result.code, 1)
        self.assertIn("reading /nonexistent/token failed", result.err)

    def test_broken_tariff(self) -> None:
        with FakeServer() as server, tempfile.TemporaryDirectory() as folder:
            tariff = Path(folder) / "tariff.toml"
            tariff.write_text("vat = 5\n", encoding="utf-8")
            result = run(server, tariff=tariff)
        self.assertEqual(result.code, 1)
        self.assertIn("vat must be a rate", result.err)

    def test_failing_notify_command_fails_the_run_after_the_price_was_written(self) -> None:
        notify = shlex.join([sys.executable, "-c", "raise SystemExit(3)"])
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url, "--notify-command", notify)
        self.assertEqual(result.code, 1)
        self.assertEqual(len(server.writes), 1)

    def test_missing_notify_program(self) -> None:
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url, "--notify-command", "/nonexistent/notify")
        self.assertEqual(result.code, 1)
        self.assertEqual(len(server.writes), 1)
