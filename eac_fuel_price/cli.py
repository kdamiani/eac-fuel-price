"""Command line: read the EAC fuel adjustment, work out the price per kWh, and keep a Home Assistant helper at it."""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path

from eac_fuel_price import __version__
from eac_fuel_price.eac import DEFAULT_URL, VOLTAGES, EacError, fetch, latest_fuel_adjustment
from eac_fuel_price.homeassistant import HomeAssistant, HomeAssistantError
from eac_fuel_price.tariff import TariffError, load_tariff, price_per_kwh

DEFAULT_ENTITY = "input_number.electricity_price_kwh"
CHANGE_THRESHOLD = 0.00005


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eac-fuel-price",
        description="Read the current EAC fuel adjustment and keep a Home Assistant helper at your price per kWh. "
        "Without --ha-url it only prints the result.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--tariff", type=Path, required=True, help="TOML file with your tariff components")
    parser.add_argument("--voltage", choices=[v.lower() for v in VOLTAGES], default="low", help="default: low")
    parser.add_argument("--source-url", default=DEFAULT_URL, help="page with the fuel adjustment table (for testing)")
    parser.add_argument("--ha-url", help="Home Assistant base URL, for example http://homeassistant.local:8123")
    parser.add_argument("--ha-token-file", type=Path, help="file with a long-lived access token (or set HA_TOKEN)")
    parser.add_argument("--entity", default=DEFAULT_ENTITY, help=f"helper to keep up to date, default {DEFAULT_ENTITY}")
    parser.add_argument("--notify-command", help="command run with a short message on stdin whenever the price changes")
    parser.add_argument("--dry-run", action="store_true", help="read Home Assistant but change nothing")
    return parser


def _token(path: Path | None) -> str:
    if path is not None:
        try:
            token = path.read_text(encoding="utf-8").strip()
        except OSError as error:
            raise HomeAssistantError(f"reading {path} failed: {type(error).__name__}: {error}") from error
    else:
        token = os.environ.get("HA_TOKEN", "").strip()
    if not token:
        raise HomeAssistantError("no access token: set HA_TOKEN or pass --ha-token-file")
    return token


def _run(args: argparse.Namespace) -> int:
    tariff = load_tariff(args.tariff)
    adjustment = latest_fuel_adjustment(fetch(args.source_url), args.voltage)
    price = price_per_kwh(tariff, adjustment.cents_per_kwh)
    summary = (
        f"monthly consumers {adjustment.monthly or '-'}, bimonthly consumers {adjustment.bimonthly or '-'} "
        f"({adjustment.voltage} voltage): fuel adjustment {adjustment.cents_per_kwh:.4f} c/kWh, "
        f"price {price:.4f} EUR/kWh"
    )
    if not args.ha_url:
        print(summary)
        return 0
    home = HomeAssistant(args.ha_url, _token(args.ha_token_file))
    current = home.get_number(args.entity)
    print(f"{summary}, in Home Assistant {'unknown' if current is None else f'{current:.4f}'}")
    if args.dry_run or (current is not None and abs(price - current) < CHANGE_THRESHOLD):
        return 0
    home.set_number(args.entity, price)
    if args.notify_command:
        message = (
            f"Electricity price updated: {'unknown' if current is None else f'{current:.4f}'} -> {price:.4f} EUR/kWh\n"
            f"Fuel adjustment {adjustment.monthly or adjustment.bimonthly}: {adjustment.cents_per_kwh:.4f} c/kWh\n"
        )
        subprocess.run(shlex.split(args.notify_command), input=message, text=True, check=True, timeout=60)  # noqa: S603
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _run(args)
    except (EacError, TariffError, HomeAssistantError, OSError, subprocess.SubprocessError) as error:
        print(f"eac-fuel-price: {error}", file=sys.stderr)
        return 1
