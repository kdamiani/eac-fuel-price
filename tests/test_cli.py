import contextlib
import datetime
import io
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eac_fuel_price import __version__, cli, eac
from eac_fuel_price.cli import main
from tests.helpers import EXAMPLE_TARIFF, FIXTURE, ROOT, TODAY, TOKEN, FakeServer, months, page, redirect_to

PAGE = FIXTURE.read_text(encoding="utf-8")
HEADER_ONLY_PAGE = b"<html><body><p>Under maintenance</p></body></html>"
PRICE = "0.3358"  # the newest LOW value of the fixture with the example tariff


class Run:
    def __init__(self, code: int, out: str, err: str) -> None:
        self.code, self.out, self.err = code, out, err


def run(
    server: FakeServer,
    *extra: str,
    token: str | None = TOKEN,
    tariff: Path = EXAMPLE_TARIFF,
    today: datetime.date = TODAY,
    environment: dict[str, str] | None = None,
) -> Run:
    argv = ["--tariff", str(tariff), "--source-url", server.url + "/fuel", *extra]
    return call(argv, token=token, today=today, environment=environment)


def call(
    argv: list[str],
    *,
    token: str | None = TOKEN,
    today: datetime.date = TODAY,
    environment: dict[str, str] | None = None,
) -> Run:
    env = ({"HA_TOKEN": token} if token is not None else {}) | (environment or {})
    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.dict(os.environ, env, clear=True),
        mock.patch.object(eac, "_today", return_value=today),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        try:
            code = main(argv)
        except SystemExit as stop:  # argparse: --version, and the usage errors (status 2)
            code = stop.code if isinstance(stop.code, int) else 1
    return Run(code, out.getvalue(), err.getvalue())


def notify_writing_to(sink: Path) -> str:
    return shlex.join([sys.executable, "-c", f"import sys; open({str(sink)!r}, 'w').write(sys.stdin.read())"])


class PrintOnlyTest(unittest.TestCase):
    def test_without_a_home_assistant_url_it_only_prints(self) -> None:
        with FakeServer() as server:
            result = run(server)
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(
            result.out,
            "monthly consumers November, bimonthly consumers December (LOW voltage): "
            f"fuel adjustment 9.6314 c/kWh, price {PRICE} EUR/kWh\n",
        )
        self.assertEqual((result.err, server.requests), ("", ["/fuel"]))

    def test_voltage_level_changes_the_price(self) -> None:
        with FakeServer() as server:
            result = run(server, "--voltage", "high")
        self.assertIn("(HIGH voltage): fuel adjustment 9.1788 c/kWh, price 0.3310 EUR/kWh", result.out)

    def test_the_page_is_read_with_todays_date(self) -> None:
        with FakeServer() as server:
            result = run(server, today=datetime.date(2027, 6, 1))
        self.assertEqual(result.code, 1)
        self.assertIn("not close to today's month", result.err)

    def test_a_page_a_little_behind_is_used_with_a_warning(self) -> None:
        with FakeServer() as server:
            fine = run(server, today=datetime.date(2027, 1, 10))  # newest value is for December: one month behind
            late = run(server, today=datetime.date(2027, 2, 10))
            later = run(server, today=datetime.date(2027, 3, 31))
        self.assertEqual((fine.code, fine.err), (0, ""))
        self.assertEqual(late.code, 0, late.err)
        self.assertEqual(
            late.err,
            "eac-fuel-price: warning: the newest value is for December, 2 months behind today; "
            "the EAC may be late with its update\n",
        )
        self.assertIn("3 months behind", later.err)
        self.assertEqual(late.out, fine.out)

    def test_the_largest_allowed_change_can_be_raised(self) -> None:
        jump = PAGE.replace("9,6314", "49,6314")  # more than five times the 9.7312 of the month before
        with FakeServer(page=jump.encode()) as server:
            refused = run(server)
            allowed = run(server, "--max-factor", "6")
        self.assertEqual(refused.code, 1)
        self.assertIn("jumped from 9.7312 to 49.6314", refused.err)
        self.assertIn("more than the allowed factor of 5; if", refused.err)
        self.assertIn("--max-factor", refused.err)
        self.assertEqual(allowed.code, 0, allowed.err)
        self.assertIn("fuel adjustment 49.6314 c/kWh", allowed.out)

    def test_a_move_through_zero_has_its_own_option_and_message(self) -> None:
        crossing = PAGE.replace("9,6314", "-0,6314")  # from 9.7312 the month before: 10.4 cent/kWh through zero
        with FakeServer(page=crossing.encode()) as server:
            refused = run(server)
            factor = run(server, "--max-factor", "1000")
            allowed = run(server, "--allow-sign-change")
        for result in (refused, factor):
            self.assertEqual(result.code, 1)
            self.assertIn("jumped from 9.7312 to -0.6314", result.err)
            self.assertIn("--allow-sign-change", result.err)
            self.assertNotIn("--max-factor", result.err)
        self.assertEqual(allowed.code, 0, allowed.err)
        self.assertIn("fuel adjustment -0.6314 c/kWh", allowed.out)

    def test_just_under_four_times_the_month_before_passes_by_default(self) -> None:
        with FakeServer(page=PAGE.replace("9,6314", "38,0314").encode()) as server:  # from 9.7312 the month before
            result = run(server)
        self.assertEqual(result.code, 0, result.err)
        self.assertIn("fuel adjustment 38.0314 c/kWh", result.out)


class UsageTest(unittest.TestCase):
    def assert_usage_error(self, argv: list[str], message: str) -> None:
        result = call(["--tariff", str(EXAMPLE_TARIFF), *argv])
        self.assertEqual(result.code, 2, result.err)
        self.assertIn(message, result.err)
        self.assertEqual(result.out, "")

    def test_options_for_home_assistant_need_the_home_assistant_url(self) -> None:
        for argv in (
            ["--ha-token-file", "token"],
            ["--entity", "input_number.x"],
            ["--notify-command", "true"],
            ["--notify-timeout", "5"],
            ["--dry-run"],
        ):
            with self.subTest(argv=argv):
                self.assert_usage_error(argv, f"{argv[0]} only makes sense together with --ha-url")

    def test_the_notify_time_needs_a_notify_command(self) -> None:
        self.assert_usage_error(
            ["--ha-url", "http://ha.local:8123", "--notify-timeout", "5"],
            "--notify-timeout only makes sense together with --notify-command",
        )

    def test_the_notify_time_must_be_a_whole_number_from_1_to_600(self) -> None:
        for value in ("0", "601", "-1", "1.5", "abc", ""):
            with self.subTest(value=value):
                self.assert_usage_error(
                    ["--ha-url", "http://ha.local:8123", "--notify-command", "true", "--notify-timeout", value],
                    "--notify-timeout: must be a whole number of seconds from 1 to 600",
                )
        for value in ("1", "600"):
            with self.subTest(value=value):
                result = call(
                    [
                        "--tariff",
                        str(EXAMPLE_TARIFF),
                        "--ha-url",
                        "http://ha.local:8123",
                        "--notify-command",
                        "true",
                        "--notify-timeout",
                        value,
                        "--source-url",
                        "http://127.0.0.1:9",
                    ]
                )
                self.assertNotIn("--notify-timeout", result.err)

    def test_urls_that_cannot_work_stop_before_anything_is_fetched(self) -> None:
        cases = (
            (["--ha-url", ""], "--ha-url: Home Assistant URL: the URL must start with http"),
            (["--ha-url", "ftp://ha.local"], "--ha-url: Home Assistant URL: the URL must start with http"),
            (["--ha-url", "http://user:pw@ha.local"], "must not contain a user name or password"),
            (["--ha-url", "http://ha.local:8123/?x=1"], "must not contain a ? or a #"),
            (["--ha-url", "http://ha.local:8123/#top"], "must not contain a ? or a #"),
            (["--source-url", " "], "--source-url: the URL contains a space"),
            (["--source-url", "file:///etc/hosts"], "--source-url: the URL must start with http"),
        )
        for argv, message in cases:
            with self.subTest(argv=argv), FakeServer() as server:
                result = call(["--tariff", str(EXAMPLE_TARIFF), "--source-url", server.url + "/fuel", *argv])
                self.assertEqual(result.code, 2, result.err)
                self.assertIn(message, result.err)
                self.assertNotIn("pw@", result.err)
                self.assertEqual(server.requests, [])

    def test_a_helper_that_cannot_be_an_input_number_stops_before_anything_is_fetched(self) -> None:
        for entity in ("sensor.price", "number.price", "input_number.a b", "input_number."):
            with self.subTest(entity=entity), FakeServer() as server:
                result = run(server, "--ha-url", server.url, "--entity", entity)
                self.assertEqual(result.code, 2, result.err)
                self.assertIn("--entity: entity must be an input_number helper", result.err)
                self.assertEqual(server.requests, [])

    def test_a_notify_command_that_cannot_be_parsed_stops_before_anything_is_fetched(self) -> None:
        for command, message in (
            ("'never closed", "a quote is never closed"),
            ("", "must not be empty"),
            ("  ", "must not be empty"),
        ):
            with self.subTest(command=command), FakeServer() as server:
                result = run(server, "--ha-url", server.url, "--notify-command", command)
                self.assertEqual(result.code, 2, result.err)
                self.assertIn("--notify-command: " + message, result.err)
                self.assertEqual(server.requests, [])

    def test_an_unknown_option_is_shown_without_its_value(self) -> None:
        for argv, shown in (
            (["--ha-token", "SECRET-VALUE-1"], "--ha-token"),
            (["--ha-token=SECRET-VALUE-1"], "--ha-token"),
            (
                ["--ha-token-fil", "SECRET-VALUE-1"],
                "--ha-token-fil",
            ),  # no abbreviations: it could be a typo of anything
            (["SECRET-VALUE-1"], "1 value(s)"),
        ):
            with self.subTest(argv=argv):
                result = call(["--tariff", str(EXAMPLE_TARIFF), *argv])
                self.assertEqual(result.code, 2, result.err)
                self.assertIn("unrecognized arguments: " + shown, result.err)
                self.assertNotIn("SECRET", result.err + result.out)

    def test_max_factor_must_be_a_number_above_one(self) -> None:
        for value in ("1", "0.5", "0", "-5", "nan", "inf", "abc", ""):
            with self.subTest(value=value):
                self.assert_usage_error(["--max-factor", value], "--max-factor")

    def test_the_old_option_name_is_gone(self) -> None:
        self.assert_usage_error(["--max-change", "50"], "unrecognized arguments")

    def test_unknown_voltage_and_missing_tariff(self) -> None:
        self.assert_usage_error(["--voltage", "ultra"], "invalid choice")
        result = call([])
        self.assertEqual(result.code, 2)
        self.assertIn("--tariff", result.err)

    def test_version(self) -> None:
        result = call(["--version"])
        self.assertEqual((result.code, result.out), (0, f"eac-fuel-price {__version__}\n"))

    def test_the_module_can_be_run(self) -> None:
        done = subprocess.run(
            [sys.executable, "-m", "eac_fuel_price", "--version"],
            capture_output=True,
            text=True,
            check=False,
            cwd=ROOT,
            env={"PYTHONPATH": str(ROOT)},
            timeout=30,
        )
        self.assertEqual((done.returncode, done.stdout), (0, f"eac-fuel-price {__version__}\n"), done.stderr)


class HomeAssistantTest(unittest.TestCase):
    def test_a_changed_price_is_written_read_back_and_notified(self) -> None:
        with FakeServer(state="0.3000") as server, tempfile.TemporaryDirectory() as folder:
            sink = Path(folder) / "message.txt"
            result = run(server, "--ha-url", server.url, "--notify-command", notify_writing_to(sink))
            message = sink.read_text(encoding="utf-8")
        self.assertEqual(result.code, 0, result.err)
        self.assertIn("in Home Assistant 0.3000", result.out)
        self.assertTrue(result.out.endswith(f"set input_number.electricity_price_kwh to {PRICE}\n"), result.out)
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
        self.assertEqual(
            server.requests.count("/api/states/input_number.electricity_price_kwh"), 2
        )  # before and after writing
        self.assertEqual(
            message,
            f"Electricity price updated: 0.3000 -> {PRICE} EUR/kWh\nFuel adjustment November: 9.6314 c/kWh\n",
        )

    def test_the_notification_names_the_bimonthly_label_when_there_is_no_monthly_one(self) -> None:
        cell = '<td class="month" rowspan="3">November</td>'
        before, _, after = PAGE.rpartition(cell)  # the monthly label of the newest group
        self.assertTrue(before and after)
        first = before + '<td class="month" rowspan="3"></td>' + after
        with FakeServer(page=first.encode(), state="0.3000") as server, tempfile.TemporaryDirectory() as folder:
            sink = Path(folder) / "message.txt"
            result = run(server, "--ha-url", server.url, "--notify-command", notify_writing_to(sink))
            message = sink.read_text(encoding="utf-8")
        self.assertEqual(result.code, 0, result.err)
        self.assertIn("monthly consumers -, bimonthly consumers December", result.out)
        self.assertIn("Fuel adjustment December: 9.6314 c/kWh", message)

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
        with FakeServer(state=PRICE) as server, tempfile.TemporaryDirectory() as folder:
            sink = Path(folder) / "message.txt"
            result = run(server, "--ha-url", server.url, "--notify-command", notify_writing_to(sink))
            called = sink.exists()
        self.assertEqual(result.code, 0, result.err)
        self.assertTrue(result.out.endswith("unchanged\n"), result.out)
        self.assertEqual(server.writes, [])
        self.assertFalse(called)

    def test_the_difference_that_counts_as_a_change(self) -> None:
        # 0.00005 is half a unit of the fourth decimal: from there on it counts, whichever way the floats round
        cases = (
            ("0.33576", False),
            ("0.33579", False),
            ("0.33574", True),
            ("0.3357", True),
            ("0.33585", True),
            ("0.33575", True),
            ("0.335849", False),
            ("0.335751", False),
        )
        for state, written in cases:
            with self.subTest(state=state), FakeServer(state=state) as server:
                run(server, "--ha-url", server.url)
                self.assertEqual(len(server.writes), 1 if written else 0)

    def test_dry_run_reads_but_changes_nothing(self) -> None:
        with FakeServer(state="0.3000") as server, tempfile.TemporaryDirectory() as folder:
            sink = Path(folder) / "message.txt"
            result = run(server, "--ha-url", server.url, "--dry-run", "--notify-command", notify_writing_to(sink))
            called = sink.exists()
        self.assertEqual(result.code, 0, result.err)
        self.assertIn("in Home Assistant 0.3000", result.out)
        self.assertTrue(result.out.endswith("dry run, nothing written\n"), result.out)
        self.assertEqual(server.writes, [])
        self.assertFalse(called)

    def test_an_unknown_state_is_overwritten(self) -> None:
        with FakeServer(state="unknown") as server:
            result = run(server, "--ha-url", server.url)
        self.assertEqual(result.code, 0, result.err)
        self.assertIn("in Home Assistant unknown", result.out)
        self.assertEqual(len(server.writes), 1)

    def test_another_entity(self) -> None:
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url, "--entity", "input_number.other")
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(server.writes[0]["entity_id"], "input_number.other")


class SingleMonthTest(unittest.TestCase):
    """A table with one priced month has nothing to compare with, so the price Home Assistant holds is the yardstick."""

    FEBRUARY = datetime.date(2026, 2, 10)

    def single(self, price: str, state: str | None, *extra: str) -> tuple[Run, FakeServer]:
        html = page(*months([price])).encode()  # one month, newest label February
        with FakeServer(page=html, state=state) as server:
            result = run(server, "--ha-url", server.url, *extra, today=self.FEBRUARY)
        return result, server

    def test_a_plausible_value_is_written(self) -> None:
        result, server = self.single("9,9", "0.3358")
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(len(server.writes), 1)

    def test_a_value_that_is_far_from_what_home_assistant_holds_is_refused(self) -> None:
        for price in ("96,314", "0,00", "0,096314", "49,9"):
            with self.subTest(price=price):
                result, server = self.single(price, "0.3358")
                self.assertEqual(result.code, 1, result.out)
                self.assertRegex(
                    result.err, r"jumped from 9\.63\d* to .* c/kWh \(the table has no earlier month; the price now in"
                )
                self.assertIn("--allow-sign-change" if price == "0,00" else "--max-factor", result.err)
                self.assertEqual(server.writes, [])

    def test_a_move_through_zero_from_what_home_assistant_holds_can_be_allowed(self) -> None:
        result, server = self.single("0,00", "0.3358", "--allow-sign-change")
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(len(server.writes), 1)

    def test_the_limit_can_be_raised(self) -> None:
        result, server = self.single("49,9", "0.3358", "--max-factor", "6")
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(len(server.writes), 1)

    def test_a_helper_that_holds_nothing_yet_takes_the_value(self) -> None:
        for state in ("unknown", "unavailable"):
            with self.subTest(state=state):
                result, server = self.single("96,314", state)
                self.assertEqual(result.code, 0, result.err)
                self.assertEqual(len(server.writes), 1)

    def test_a_dry_run_checks_as_well(self) -> None:
        result, server = self.single("96,314", "0.3358", "--dry-run")
        self.assertEqual(result.code, 1)
        self.assertEqual(server.writes, [])

    def test_with_an_earlier_month_the_table_decides_and_home_assistant_is_not_asked_to_agree(self) -> None:
        # 9,7312 -> 9,6314 passes whatever Home Assistant holds: the month before is the yardstick
        with FakeServer(state="0.0100") as server:
            result = run(server, "--ha-url", server.url)
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(len(server.writes), 1)


class TokenTest(unittest.TestCase):
    def with_token_file(self, content: bytes, *, env: str | None = None) -> tuple[Run, FakeServer]:
        with FakeServer() as server, tempfile.TemporaryDirectory() as folder:
            token_file = Path(folder) / "token"
            token_file.write_bytes(content)
            result = run(server, "--ha-url", server.url, "--ha-token-file", str(token_file), token=env)
        return result, server

    def test_token_from_a_file_with_a_trailing_newline_and_a_byte_order_mark(self) -> None:
        for content in (TOKEN.encode() + b"\n", b"\xef\xbb\xbf" + TOKEN.encode() + b"\r\n", b"  " + TOKEN.encode()):
            with self.subTest(content=content):
                result, server = self.with_token_file(content)
                self.assertEqual(result.code, 0, result.err)
                self.assertEqual(len(server.writes), 1)

    def test_the_file_wins_over_the_environment(self) -> None:
        result, server = self.with_token_file(TOKEN.encode(), env="from-the-environment")
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(len(server.writes), 1)

    def test_the_environment_is_used_without_a_file(self) -> None:
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url, token=TOKEN)
        self.assertEqual(result.code, 0, result.err)

    def test_missing_token(self) -> None:
        for env in (None, "", "   "):
            with self.subTest(env=env), FakeServer() as server:
                result = run(server, "--ha-url", server.url, token=env)
                self.assertEqual(result.code, 1)
                self.assertIn("no access token", result.err)
                self.assertEqual(server.writes, [])

    def test_unreadable_token_file(self) -> None:
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url, "--ha-token-file", "/nonexistent/token", token=None)
        self.assertEqual(result.code, 1)
        self.assertIn("reading /nonexistent/token failed: FileNotFoundError", result.err)

    def test_a_token_file_that_is_not_text_does_not_end_in_a_traceback(self) -> None:
        result, _ = self.with_token_file(b"\xff\xfe\x00secret")
        self.assertEqual(result.code, 1)
        self.assertIn("failed: UnicodeDecodeError", result.err)
        self.assertNotIn("Traceback", result.err)
        self.assertNotIn("secret", result.err)

    def test_a_token_with_a_space_or_a_line_break_inside(self) -> None:
        for content in (b"abc def", b"abc\ndef", "t\u00f6ken".encode()):
            with self.subTest(content=content):
                result, server = self.with_token_file(content)
                self.assertEqual(result.code, 1)
                self.assertIn("characters a token cannot have", result.err)
                self.assertNotIn("abc", result.err + result.out)
                self.assertEqual(server.requests, ["/fuel"])

    def test_a_wrong_token_is_never_printed(self) -> None:
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url, token="wrong-token-value")
        self.assertEqual(result.code, 1)
        self.assertIn("HTTP 401", result.err)
        self.assertNotIn("wrong-token-value", result.err + result.out)


class FailureTest(unittest.TestCase):
    def assert_failed_cleanly(self, result: Run, message: str) -> None:
        self.assertEqual(result.code, 1, result.out)
        self.assertTrue(result.err.startswith("eac-fuel-price: "), result.err)
        self.assertIn(message, result.err)
        self.assertNotIn("Traceback", result.err)
        self.assertEqual(result.err.count("\n"), 1)

    def test_changed_page_layout_fails_loudly_and_never_reaches_home_assistant(self) -> None:
        with FakeServer(page=HEADER_ONLY_PAGE) as server:
            result = run(server, "--ha-url", server.url)
        self.assert_failed_cleanly(result, "layout changed")
        self.assertEqual((server.writes, server.requests), ([], ["/fuel"]))

    def test_the_page_cannot_be_read(self) -> None:
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url)
            url = server.url
        self.assertEqual(result.code, 0)
        done = call(["--tariff", str(EXAMPLE_TARIFF), "--source-url", url + "/fuel"])
        self.assert_failed_cleanly(done, "reading ")

    def test_missing_helper(self) -> None:
        with FakeServer(state=None) as server:
            result = run(server, "--ha-url", server.url)
        self.assert_failed_cleanly(result, "the helper does not exist")

    def test_broken_tariff(self) -> None:
        with FakeServer() as server, tempfile.TemporaryDirectory() as folder:
            tariff = Path(folder) / "tariff.toml"
            tariff.write_text("vat = 5\n", encoding="utf-8")
            result = run(server, tariff=tariff)
        self.assert_failed_cleanly(result, "vat must be a rate")
        self.assertEqual(server.requests, [])

    def test_a_tariff_file_that_is_not_text(self) -> None:
        with FakeServer() as server, tempfile.TemporaryDirectory() as folder:
            tariff = Path(folder) / "tariff.toml"
            tariff.write_bytes(b"\xff\xfe\x00vat")
            result = run(server, tariff=tariff)
        self.assert_failed_cleanly(result, "is not a UTF-8 text file")

    def test_a_tariff_file_with_a_byte_order_mark(self) -> None:
        with FakeServer() as server, tempfile.TemporaryDirectory() as folder:
            tariff = Path(folder) / "tariff.toml"
            tariff.write_bytes(b"\xef\xbb\xbf" + EXAMPLE_TARIFF.read_bytes())
            result = run(server, tariff=tariff)
        self.assertEqual(result.code, 0, result.err)

    def test_a_redirected_write_is_a_failure_and_the_token_goes_nowhere(self) -> None:
        with FakeServer() as target, FakeServer(state="0.3000") as server:
            server.on_post = redirect_to(target.url, 302)
            result = run(server, "--ha-url", server.url)
        self.assert_failed_cleanly(result, "redirects are not followed")
        self.assertEqual((server.writes, target.requests, target.headers), ([], [], []))

    def test_a_helper_that_does_not_keep_the_value_is_a_failure(self) -> None:
        for stored in ("0.3000", "unknown", "0.5"):
            with (
                self.subTest(stored=stored),
                FakeServer(state="0.3000") as server,
                tempfile.TemporaryDirectory() as folder,
            ):
                server.store = lambda _value, stored=stored: stored
                sink = Path(folder) / "message.txt"
                result = run(server, "--ha-url", server.url, "--notify-command", notify_writing_to(sink))
                self.assert_failed_cleanly(result, f"after writing {PRICE} the helper holds ")
                self.assertIn("min, max and step", result.err)
                self.assertNotIn("set input_number", result.out)
                self.assertFalse(sink.exists())


class NotifyTest(unittest.TestCase):
    def test_the_command_has_a_minute(self) -> None:
        self.assertEqual(cli.NOTIFY_SECONDS, 60)
        self.assertEqual(cli.MAX_NOTIFY_SECONDS, 600)

    def test_the_time_for_the_command_can_be_raised(self) -> None:
        notify = shlex.join([sys.executable, "-c", "import time; time.sleep(1.5)"])
        with FakeServer() as server, mock.patch.object(cli, "NOTIFY_SECONDS", 0.5):
            short = run(server, "--ha-url", server.url, "--notify-command", notify)
        with FakeServer() as server, mock.patch.object(cli, "NOTIFY_SECONDS", 0.5):
            longer = run(server, "--ha-url", server.url, "--notify-command", notify, "--notify-timeout", "5")
        self.assertEqual(short.code, 1)
        self.assertIn("did not finish within 0.5 seconds", short.err)
        self.assertEqual(longer.code, 0, longer.err)

    def test_the_time_for_the_command_can_be_lowered(self) -> None:
        notify = shlex.join([sys.executable, "-c", "import time; time.sleep(30)"])
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url, "--notify-command", notify, "--notify-timeout", "1")
        self.assertEqual(result.code, 1)
        self.assertIn("did not finish within 1 seconds", result.err)

    def test_a_failing_command_fails_the_run_after_the_price_was_written(self) -> None:
        notify = shlex.join([sys.executable, "-c", "raise SystemExit(3)", "--password=hunter2"])
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url, "--notify-command", notify)
        self.assertEqual(result.code, 1)
        self.assertEqual(len(server.writes), 1)
        self.assertIn("the price was written, but the notify command", result.err)
        self.assertIn("exit status 3", result.err)
        self.assertNotIn("hunter2", result.err + result.out)

    def test_a_missing_program(self) -> None:
        with FakeServer() as server:
            result = run(server, "--ha-url", server.url, "--notify-command", "/nonexistent/notify --token=hunter2")
        self.assertEqual(result.code, 1)
        self.assertEqual(len(server.writes), 1)
        self.assertIn("could not be started (FileNotFoundError)", result.err)
        self.assertNotIn("hunter2", result.err + result.out)

    def test_a_command_that_hangs_is_stopped(self) -> None:
        notify = shlex.join([sys.executable, "-c", "import time; time.sleep(30)"])
        with FakeServer() as server, mock.patch.object(cli, "NOTIFY_SECONDS", 0.5):
            result = run(server, "--ha-url", server.url, "--notify-command", notify)
        self.assertEqual(result.code, 1)
        self.assertIn("did not finish within 0.5 seconds", result.err)

    def test_the_command_does_not_get_the_token(self) -> None:
        script = (
            "import os, sys; "
            "open(sys.argv[1], 'w').write(repr((os.environ.get('HA_TOKEN'), os.environ.get('KEPT')))); "
            "sys.stdin.read()"
        )
        with FakeServer() as server, tempfile.TemporaryDirectory() as folder:
            sink = Path(folder) / "environment.txt"
            notify = shlex.join([sys.executable, "-c", script, str(sink)])
            result = run(server, "--ha-url", server.url, "--notify-command", notify, environment={"KEPT": "yes"})
            seen = sink.read_text(encoding="utf-8")
        self.assertEqual(result.code, 0, result.err)
        self.assertEqual(seen, "(None, 'yes')")  # the token is gone, everything else is still there
