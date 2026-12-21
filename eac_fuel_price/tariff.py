"""The parts of the price per kWh that do not change from month to month, read from a TOML file."""

from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eac_fuel_price.errors import EacFuelPriceError


class TariffError(EacFuelPriceError):
    """The tariff file is missing, unreadable or inconsistent."""


@dataclass(frozen=True)
class Tariff:
    vat: float
    taxable: dict[str, float]
    untaxed: dict[str, float]


def _components(data: dict[str, Any], section: str, *, required: bool) -> dict[str, float]:
    raw = data.get(section, {})
    if not isinstance(raw, dict):
        raise TariffError(f"[{section}] must be a table of names and EUR/kWh values")
    out: dict[str, float] = {}
    for name, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise TariffError(f"[{section}] {name} must be a number of at least 0 (EUR/kWh)")
        out[str(name)] = float(value)
    if required and not out:
        raise TariffError(f"[{section}] needs at least one component")
    return out


def load_tariff(path: Path) -> Tariff:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as error:
        raise TariffError(f"{path}: {error}") from error
    except OSError as error:
        raise TariffError(f"reading {path} failed: {type(error).__name__}: {error}") from error
    except UnicodeError:
        raise TariffError(f"{path} is not a UTF-8 text file") from None
    unknown = set(data) - {"vat", "taxable", "untaxed"}
    if unknown:
        raise TariffError(f"{path}: unknown keys {', '.join(sorted(unknown))}")
    vat = data.get("vat")
    if isinstance(vat, bool) or not isinstance(vat, (int, float)) or not 0 <= vat < 1:
        raise TariffError(f"{path}: vat must be a rate between 0 and 1, for example 0.05 for 5 %")
    return Tariff(
        vat=float(vat),
        taxable=_components(data, "taxable", required=True),
        untaxed=_components(data, "untaxed", required=False),
    )


def fuel_cents_in(tariff: Tariff, price: float) -> float:
    """The fuel adjustment (cent/kWh) that leads to this price: price_per_kwh() the other way, without rounding."""
    return ((price - sum(tariff.untaxed.values())) / (1 + tariff.vat) - sum(tariff.taxable.values())) * 100


def price_per_kwh(tariff: Tariff, fuel_cents_per_kwh: float) -> float:
    """EUR/kWh: VAT applies to the taxable components plus the fuel adjustment, untaxed ones come on top."""
    price = (sum(tariff.taxable.values()) + fuel_cents_per_kwh / 100) * (1 + tariff.vat) + sum(tariff.untaxed.values())
    if not 0 < price < 5:
        raise TariffError(f"implausible price {price:.4f} EUR/kWh, check the tariff file")
    return round(price, 4)
