"""Find the newest fuel adjustment on the "Fuel price adjustment" page of the Electricity Authority of Cyprus."""

from __future__ import annotations

import math
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass

from eac_fuel_price import __version__
from eac_fuel_price.table import read_tables

DEFAULT_URL = "https://www.eac.com.cy/en/supply/for-the-house/electricity-tariffs/fuel-price-adjustment/"
VOLTAGES = ("HIGH", "MEDIUM", "LOW")
MAX_PAGE_BYTES = 2 * 1024 * 1024


class EacError(Exception):
    """The page could not be read, or it does not look like the table this tool knows."""


@dataclass(frozen=True)
class FuelAdjustment:
    voltage: str
    monthly: str
    bimonthly: str
    cents_per_kwh: float


def fetch(url: str, timeout: float = 60) -> str:
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise EacError(f"source URL must start with http:// or https://: {url!r}")
    request = urllib.request.Request(url, headers={"User-Agent": f"eac-fuel-price/{__version__}"})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            body: bytes = response.read(MAX_PAGE_BYTES + 1)
    except OSError as error:
        raise EacError(f"reading {url} failed: {type(error).__name__}: {error}") from error
    if len(body) > MAX_PAGE_BYTES:
        raise EacError(f"{url} is larger than {MAX_PAGE_BYTES} bytes")
    return body.decode("utf-8", "replace")


def _number(text: str) -> float:
    cleaned = text.replace(" ", "").replace("\u00a0", "")
    if "," in cleaned:  # EAC writes 1.234,56
        cleaned = cleaned.replace(".", "").replace(",", ".")
    try:
        value = float(cleaned)
    except ValueError as error:
        raise EacError(f"unreadable number {text!r}") from error
    if not math.isfinite(value):
        raise EacError(f"unreadable number {text!r}")
    return value


def _find(header: list[str], pattern: str) -> int | None:
    for index, cell in enumerate(header):
        if re.search(pattern, cell.lower()):
            return index
    return None


def latest_fuel_adjustment(html: str, voltage: str = "LOW") -> FuelAdjustment:
    """The newest row of the page's table that carries a revised fuel adjustment price for this voltage level."""
    voltage = voltage.upper()
    if voltage not in VOLTAGES:
        raise EacError(f"voltage must be one of {', '.join(VOLTAGES)}")
    patterns = (r"^voltage$", r"\bmonthly\b", r"\bbimonthly\b", r"revised fuel adjustment price")
    for table in read_tables(html):
        header = table[0] if table else []
        voltage_col, monthly_col, bimonthly_col, price_col = (_find(header, pattern) for pattern in patterns)
        if voltage_col is None or monthly_col is None or bimonthly_col is None or price_col is None:
            continue
        widest = max(voltage_col, monthly_col, bimonthly_col, price_col)
        found: tuple[str, str, str] | None = None
        for row in table[1:]:
            if len(row) <= widest or row[voltage_col].upper() != voltage:
                continue
            if row[price_col]:
                found = (row[monthly_col], row[bimonthly_col], row[price_col])
        if found is None:
            raise EacError(f"the table has no {voltage} voltage row with a revised fuel adjustment price")
        cents = _number(found[2])
        if not -50 < cents < 100:
            raise EacError(f"implausible fuel adjustment {cents} c/kWh")
        return FuelAdjustment(voltage, found[0], found[1], cents)
    raise EacError(
        "layout changed: no table with Voltage, Monthly, Bimonthly and Revised Fuel Adjustment Price columns"
    )
