"""Find the newest fuel adjustment on the "Fuel price adjustment" page of the Electricity Authority of Cyprus.

The page is a hand-maintained table, so everything that could be misread is checked and any doubt ends in an EacError:
no price is better than a wrong one.
"""

from __future__ import annotations

import datetime
import itertools
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import NamedTuple

from eac_fuel_price import __version__, _http
from eac_fuel_price.errors import EacFuelPriceError
from eac_fuel_price.table import TableError, read_tables

DEFAULT_URL = "https://www.eac.com.cy/en/supply/for-the-house/electricity-tariffs/fuel-price-adjustment/"
VOLTAGES = ("HIGH", "MEDIUM", "LOW")
MAX_PAGE_BYTES = 2 * 1024 * 1024
FETCH_SECONDS = 60.0
# the real moves of 2026 were a factor of 3.1 down and 1.5 up; a shifted comma is a factor of 10
DEFAULT_MAX_FACTOR = 5.0
MIN_ALLOWED_CHANGE = 1.0  # cent/kWh, so that a small value cannot trip the factor rule
MAX_BEHIND_MONTHS = 3
MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
_MONTH_LABEL = re.compile(r"([A-Za-z]{3,9})(?: ([0-9]{4}))?")
_NUMBER = re.compile(r"-?(?:[0-9]+(?:[.,][0-9]+)?|[0-9]{1,3}(?:\.[0-9]{3})+,[0-9]+)")


class EacError(EacFuelPriceError):
    """The page could not be read, or it does not look like the table this tool knows."""


@dataclass(frozen=True)
class FuelAdjustment:
    voltage: str
    monthly: str
    bimonthly: str
    cents_per_kwh: float
    behind_months: int  # how many months the newest value is behind today's month (-1: one month ahead)
    compared: bool  # whether a month before was there to hold the value against


class _Label(NamedTuple):
    number: int  # 1 to 12
    text: str  # as shown to the user
    year: int | None


class _Row(NamedTuple):
    monthly: str
    bimonthly: str
    price: str


class _Columns(NamedTuple):
    voltage: int
    monthly: int
    bimonthly: int
    price: int


def fetch(url: str, seconds: float = FETCH_SECONDS) -> str:
    try:
        body = _http.request(
            url,
            headers={"User-Agent": f"eac-fuel-price/{__version__}"},
            seconds=seconds,
            max_bytes=MAX_PAGE_BYTES,
            follow_redirects=True,
        )
    except _http.HttpError as error:
        raise EacError(f"reading {url} failed: {error}") from None
    return body.decode("utf-8", "replace")


def _today() -> datetime.date:
    return datetime.date.today()


def _quote(text: str) -> str:
    return ascii(text[:40])


def _number(text: str) -> float:
    """A decimal number as the EAC writes it: 9,6314 (or 9.6314), with 1.234,56 for thousands."""
    if not _NUMBER.fullmatch(text):
        raise EacError(f"unreadable number {_quote(text)}")
    return float(text.replace(".", "").replace(",", ".") if "," in text else text)


def _month(label: str) -> _Label:
    """A label like "November" or "January 2027"."""
    match = _MONTH_LABEL.fullmatch(label)
    if match is None or match.group(1).lower() not in MONTHS:
        raise EacError(f"unexpected month label {_quote(label)}")
    number = MONTHS.index(match.group(1).lower()) + 1
    text = match.group(1).capitalize() + (f" {match.group(2)}" if match.group(2) else "")
    return _Label(number, text, int(match.group(2)) if match.group(2) else None)


def _find(header: list[str], pattern: str) -> int | None:
    for index, cell in enumerate(header):
        if re.search(pattern, cell.lower()):
            return index
    return None


def _columns(header: list[str]) -> _Columns | None:
    voltage = _find(header, r"^voltage$")
    monthly = _find(header, r"\bmonthly\b")
    bimonthly = _find(header, r"\bbimonthly\b")
    price = _find(header, r"revised fuel adjustment price")
    if voltage is None or monthly is None or bimonthly is None or price is None:
        return None
    return _Columns(voltage, monthly, bimonthly, price)


def _data_rows(table: list[list[str]], columns: _Columns, voltage: str) -> list[_Row]:
    """The rows of one voltage level, in page order. Every row of the table must be understood, not only these."""
    width = len(table[0])
    rows: list[_Row] = []
    for row in table[1:]:
        if len(row) != width:
            raise EacError(f"layout changed: a row has {len(row)} columns, the heading has {width}")
        level = row[columns.voltage].upper()
        if level == "VOLTAGE":  # the second line of the heading
            continue
        if level not in VOLTAGES:
            raise EacError(f"layout changed: unexpected voltage {_quote(row[columns.voltage])}")
        if level == voltage:
            rows.append(_Row(row[columns.monthly], row[columns.bimonthly], row[columns.price]))
    return rows


def _check_months(rows: list[_Row]) -> list[_Label]:
    """The rows must run month by month, oldest first: that is what makes the last priced row the newest."""
    labels = [_month(row.bimonthly) for row in rows]
    for row in rows:
        if row.monthly:
            _month(row.monthly)
    for before, after in itertools.pairwise(labels):
        if after.number != before.number % 12 + 1:
            raise EacError("layout changed: the rows no longer run month by month, oldest first")
    return labels


def _calendar(labels: list[_Label]) -> list[int] | None:
    """The calendar month of every row as year * 12 + month - 1, if a label names a year (the last one does, as in
    "January 2027"); the rows run month by month, so one year fixes all of them. None if no label has a year."""
    named = [
        (index, label.year * 12 + label.number - 1) for index, label in enumerate(labels) if label.year is not None
    ]
    if not named:
        return None
    start = named[0][1] - named[0][0]
    calendar = [start + index for index in range(len(labels))]
    if any(calendar[index] != month for index, month in named):
        raise EacError("layout changed: the years in the month labels do not fit the order of the rows")
    return calendar


def _require_factor(max_factor: float) -> None:
    if not math.isfinite(max_factor) or max_factor <= 1:
        raise ValueError(f"max_factor must be a finite number above 1, not {max_factor!r}")


def check_change(
    before: float,
    after: float,
    max_factor: float,
    reference: str = "the month before",
    *,
    allow_sign_change: bool = False,
) -> None:
    """Refuse a move to more than `max_factor` times, or less than one over `max_factor` times, the earlier value.

    A move through zero, or to or from it, has no factor and is refused unless `allow_sign_change` says it is
    wanted; then it is taken whatever its size, and the range check of the caller is all that is left. None of
    this applies to a move of no more than 1 cent/kWh. A factor and not a percentage, because a percentage cannot
    say both "up to five times" and "down to a fifth": a drop is never more than 100 percent, so a limit that lets
    the real moves through would not catch a comma shifted to the left.

    Decimal, because the values are decimal numbers and the limits are exact: a move of 1.0 and a factor of
    exactly `max_factor` are allowed, which the float quotient of 0.2568 and 1.284 (5.000000000000001) would
    refuse.
    """
    _require_factor(max_factor)
    old, new = Decimal(repr(before)), Decimal(repr(after))
    if abs(new - old) <= Decimal(repr(MIN_ALLOWED_CHANGE)):
        return
    moved = f"fuel adjustment jumped from {before} to {after} c/kWh ({reference})"
    if old * new <= 0:
        if not allow_sign_change:
            raise EacError(
                f"{moved}; a move through zero, or to or from it, is refused; if the EAC really did that, "
                "run again with --allow-sign-change"
            )
        return
    factor = Decimal(repr(max_factor))
    if abs(new) > factor * abs(old) or abs(old) > factor * abs(new):
        raise EacError(
            f"{moved}, more than the allowed factor of {max_factor:g}; "
            "if the EAC really changed it that much, run again with --max-factor"
        )


def latest_fuel_adjustment(
    html: str,
    voltage: str = "LOW",
    *,
    today: datetime.date | None = None,
    max_factor: float = DEFAULT_MAX_FACTOR,
    allow_sign_change: bool = False,
) -> FuelAdjustment:
    """The newest value of the page's table for one voltage level, in cent/kWh.

    It must fit what the table has looked like so far: every row complete, the rows month by month, the value in
    cent/kWh, no jump of more than the factor `max_factor` (but at least 1 cent/kWh) from the month before, no move
    through zero or to or from it unless `allow_sign_change`, and the newest month no more than three months behind
    `today` (default: the current date). If the table has only one month with a value there is nothing to compare
    with: `compared` is then False, and the caller should compare the value with what it used before.
    """
    _require_factor(max_factor)
    voltage = voltage.upper()
    if voltage not in VOLTAGES:
        raise EacError(f"voltage must be one of {', '.join(VOLTAGES)}")
    today = today or _today()
    try:
        tables = read_tables(html)
    except TableError as error:
        raise EacError(f"layout changed: {error}") from None
    matching = [(table, columns) for table in tables if table and (columns := _columns(table[0]))]
    if not matching:
        raise EacError(
            "layout changed: no table with Voltage, Monthly, Bimonthly and Revised Fuel Adjustment Price columns"
        )
    if len(matching) > 1:
        raise EacError("layout changed: more than one table has the fuel adjustment columns")
    table, columns = matching[0]
    if "cent/kwh" not in table[0][columns.price].lower():
        raise EacError("layout changed: the price column is no longer in cent/kWh")
    rows = _data_rows(table, columns, voltage)
    if not rows:
        raise EacError(f"layout changed: the table has no {voltage} voltage rows")
    labels = _check_months(rows)
    priced = [index for index, row in enumerate(rows) if row.price]
    if not priced:
        raise EacError(f"the table has no {voltage} voltage row with a revised fuel adjustment price")
    index = priced[-1]
    newest = rows[index]
    cents = _number(newest.price)
    if not -50 < cents < 100:
        raise EacError(f"implausible fuel adjustment {cents} c/kWh")
    if compared := len(priced) > 1:
        check_change(_number(rows[priced[-2]].price), cents, max_factor, allow_sign_change=allow_sign_change)
    calendar = _calendar(labels)
    if calendar is not None:
        behind = today.year * 12 + today.month - 1 - calendar[index]
    else:  # no year anywhere in the labels: only the month can be compared
        behind = (today.month - labels[index].number + 6) % 12 - 6
    if not -1 <= behind <= MAX_BEHIND_MONTHS:
        raise EacError(
            f"the newest value is for {labels[index].text}, which is not close to today's month; "
            "the page may be out of date"
        )
    monthly = _month(newest.monthly).text if newest.monthly else ""
    return FuelAdjustment(voltage, monthly, labels[index].text, cents, behind, compared)
