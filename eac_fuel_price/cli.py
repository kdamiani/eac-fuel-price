"""Command line: read the EAC fuel adjustment, work out the price per kWh, and keep a Home Assistant helper at it."""

from __future__ import annotations

import argparse
import math
import os
import shlex
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

from eac_fuel_price import __version__, _http
from eac_fuel_price.eac import (
    DEFAULT_MAX_FACTOR,
    DEFAULT_URL,
    VOLTAGES,
    EacError,
    check_change,
    fetch,
    latest_fuel_adjustment,
)
from eac_fuel_price.errors import EacFuelPriceError
from eac_fuel_price.homeassistant import HomeAssistant, HomeAssistantError, check_base_url, check_entity
from eac_fuel_price.tariff import fuel_cents_in, load_tariff, price_per_kwh

DEFAULT_ENTITY = "input_number.electricity_price_kwh"
CHANGE_THRESHOLD = Decimal("0.00005")
NOTIFY_SECONDS = 60
MAX_NOTIFY_SECONDS = 600
WARN_BEHIND_MONTHS = 2


class CliError(EacFuelPriceError):
    """The price was written, but the notification command did not do its job."""


def _source_url(text: str) -> str:
    try:
        _http.check_url(text)
    except _http.HttpError as error:
        raise argparse.ArgumentTypeError(str(error)) from None
    return text


def _ha_url(text: str) -> str:
    try:
        check_base_url(text)
    except HomeAssistantError as error:
        raise argparse.ArgumentTypeError(str(error)) from None
    return text


def _entity(text: str) -> str:
    try:
        check_entity(text)
    except HomeAssistantError as error:
        raise argparse.ArgumentTypeError(str(error)) from None
    return text


def _command(text: str) -> list[str]:
    try:
        argv = shlex.split(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a quote is never closed") from None
    if not argv:
        raise argparse.ArgumentTypeError("must not be empty")
    return argv


def _seconds(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a whole number of seconds from 1 to {MAX_NOTIFY_SECONDS}") from None
    if not 1 <= value <= MAX_NOTIFY_SECONDS:
        raise argparse.ArgumentTypeError(f"must be a whole number of seconds from 1 to {MAX_NOTIFY_SECONDS}")
    return value


def _factor(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number") from None
    if not math.isfinite(value) or value <= 1:
        raise argparse.ArgumentTypeError("must be a number above 1")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eac-fuel-price",
        description="Read the current EAC fuel adjustment and keep a Home Assistant helper at your price per kWh. "
        "Without --ha-url it only prints the result.",
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--tariff", type=Path, required=True, help="TOML file with your tariff components")
    parser.add_argument("--voltage", choices=[v.lower() for v in VOLTAGES], default="low", help="default: low")
    parser.add_argument("--source-url", type=_source_url, default=DEFAULT_URL, help="page with the table (for testing)")
    parser.add_argument(
        "--max-factor",
        type=_factor,
        default=DEFAULT_MAX_FACTOR,
        metavar="FACTOR",
        help="refuse a fuel adjustment that is more than this many times, or less than one over this many times, "
        f"the month before (default {DEFAULT_MAX_FACTOR:g})",
    )
    parser.add_argument(
        "--allow-sign-change",
        action="store_true",
        help="also accept a move through zero, or to or from it, which is refused by default "
        "(a value of 1 cent/kWh or less from the month before is always accepted)",
    )
    parser.add_argument(
        "--ha-url", type=_ha_url, help="Home Assistant base URL, for example http://homeassistant.local:8123"
    )
    parser.add_argument("--ha-token-file", type=Path, help="file with a long-lived access token (or set HA_TOKEN)")
    parser.add_argument(
        "--entity", type=_entity, help=f"input_number helper to keep up to date, default {DEFAULT_ENTITY}"
    )
    parser.add_argument(
        "--notify-command",
        type=_command,
        help="command run with a short message on stdin whenever the price changes",
    )
    parser.add_argument(
        "--notify-timeout",
        type=_seconds,
        metavar="SECONDS",
        help=f"how long the notify command may run (default {NOTIFY_SECONDS}, at most {MAX_NOTIFY_SECONDS})",
    )
    parser.add_argument("--dry-run", action="store_true", help="read Home Assistant but change nothing")
    return parser


def _parse(parser: argparse.ArgumentParser, argv: list[str] | None) -> argparse.Namespace:
    """parse_args, except that an argument that is not known is not repeated: a secret typed as an option value
    (--ha-token abc) would land in the error text and from there in a terminal history or a log. Only the names of
    unknown options are shown."""
    parsed, unknown = parser.parse_known_args(argv)
    if unknown:
        options = [name for item in unknown if (name := item.split("=", 1)[0]).startswith("--") and name.isascii()]
        parser.error("unrecognized arguments: " + (" ".join(options[:5]) or f"{len(unknown)} value(s)"))
    return parsed


def _token(path: Path | None) -> str:
    if path is not None:
        try:
            token = path.read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeError) as error:
            raise HomeAssistantError(f"reading {path} failed: {type(error).__name__}") from None
    else:
        token = os.environ.get("HA_TOKEN", "").strip()
    if not token:
        raise HomeAssistantError("no access token: set HA_TOKEN or pass --ha-token-file")
    return token


def _notify(argv: list[str], message: str, seconds: float) -> None:
    program = argv[0]
    # The command gets everything but the token: a notify script that logs its environment must not leak it.
    environment = {name: value for name, value in os.environ.items() if name != "HA_TOKEN"}
    try:
        subprocess.run(argv, input=message, text=True, check=True, timeout=seconds, env=environment)  # noqa: S603
    except subprocess.CalledProcessError as error:
        raise CliError(
            f"the price was written, but the notify command {program!r} failed with exit status {error.returncode}"
        ) from None
    except subprocess.TimeoutExpired:
        raise CliError(
            f"the price was written, but the notify command {program!r} did not finish within {seconds:g} seconds"
        ) from None
    except OSError as error:
        raise CliError(
            f"the price was written, but the notify command {program!r} could not be started ({type(error).__name__})"
        ) from None


def _text(value: float | None) -> str:
    return "unknown" if value is None else f"{value:.4f}"


def _differs(price: float, current: float) -> bool:
    """Whether the helper has to be written: the two differ by 0.00005 or more (compared as decimals, not floats)."""
    return abs(Decimal(repr(price)) - Decimal(repr(current))) >= CHANGE_THRESHOLD


def _run(args: argparse.Namespace) -> int:
    tariff = load_tariff(args.tariff)
    adjustment = latest_fuel_adjustment(
        fetch(args.source_url),
        args.voltage,
        max_factor=args.max_factor,
        allow_sign_change=args.allow_sign_change,
    )
    if adjustment.behind_months >= WARN_BEHIND_MONTHS:
        print(
            f"eac-fuel-price: warning: the newest value is for {adjustment.bimonthly}, "
            f"{adjustment.behind_months} months behind today; the EAC may be late with its update",
            file=sys.stderr,
        )
    price = price_per_kwh(tariff, adjustment.cents_per_kwh)
    summary = (
        f"monthly consumers {adjustment.monthly or '-'}, bimonthly consumers {adjustment.bimonthly} "
        f"({adjustment.voltage} voltage): fuel adjustment {adjustment.cents_per_kwh:.4f} c/kWh, "
        f"price {price:.4f} EUR/kWh"
    )
    if not args.ha_url:
        print(summary)
        return 0
    entity = args.entity or DEFAULT_ENTITY
    home = HomeAssistant(args.ha_url, _token(args.ha_token_file))
    current = home.get_number(entity)
    print(f"{summary}, in Home Assistant {_text(current)}")
    if not adjustment.compared and current is not None:
        # One month with a value is nothing to hold the new one against, so use the price Home Assistant has now.
        implied = fuel_cents_in(tariff, current)
        try:
            check_change(
                implied,
                adjustment.cents_per_kwh,
                args.max_factor,
                f"the table has no earlier month; the price now in Home Assistant stands for {implied:.4f}",
                allow_sign_change=args.allow_sign_change,
            )
        except EacError as error:
            raise EacError(
                f"{error} (or, if the helper never held a real price, set it to a recent one first)"
            ) from None
    if current is not None and not _differs(price, current):
        print("unchanged")
        return 0
    if args.dry_run:
        print("dry run, nothing written")
        return 0
    home.set_number(entity, price)
    stored = home.get_number(entity)
    if stored is None or _differs(price, stored):
        raise HomeAssistantError(
            f"after writing {price:.4f} the helper holds {_text(stored)}; check its min, max and step settings"
        )
    print(f"set {entity} to {price:.4f}")
    if args.notify_command:
        label = adjustment.monthly or adjustment.bimonthly
        _notify(
            args.notify_command,
            f"Electricity price updated: {_text(current)} -> {price:.4f} EUR/kWh\n"
            f"Fuel adjustment {label}: {adjustment.cents_per_kwh:.4f} c/kWh\n",
            NOTIFY_SECONDS if args.notify_timeout is None else args.notify_timeout,
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = _parse(parser, argv)
    if args.ha_url is None:
        for flag, given in (
            ("--ha-token-file", args.ha_token_file is not None),
            ("--entity", args.entity is not None),
            ("--notify-command", args.notify_command is not None),
            ("--notify-timeout", args.notify_timeout is not None),
            ("--dry-run", args.dry_run),
        ):
            if given:
                parser.error(f"{flag} only makes sense together with --ha-url")
    if args.notify_timeout is not None and args.notify_command is None:
        parser.error("--notify-timeout only makes sense together with --notify-command")
    try:
        return _run(args)
    except EacFuelPriceError as error:
        print(f"eac-fuel-price: {error}", file=sys.stderr)
        return 1
