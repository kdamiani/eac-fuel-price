import unittest

from eac_fuel_price import _http, cli, eac, homeassistant, table, tariff
from eac_fuel_price.errors import EacFuelPriceError


class ErrorsTest(unittest.TestCase):
    def test_every_error_of_the_tool_can_be_caught_as_one(self) -> None:
        self.assertTrue(issubclass(EacFuelPriceError, Exception))
        for error in (
            _http.HttpError,
            table.TableError,
            tariff.TariffError,
            homeassistant.HomeAssistantError,
            eac.EacError,
            cli.CliError,
        ):
            with self.subTest(error=error.__name__):
                self.assertTrue(issubclass(error, EacFuelPriceError))
