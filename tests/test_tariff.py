import tempfile
import unittest
from pathlib import Path

from eac_fuel_price.tariff import Tariff, TariffError, load_tariff, price_per_kwh
from tests.helpers import EXAMPLE_TARIFF

VALID = """
vat = 0.05
[taxable]
generation = 0.1789
network = 0.0393
public_service_obligations = 0.00051
[untaxed]
res_and_es_fund = 0.005
"""


class LoadTariffTest(unittest.TestCase):
    def load(self, text: str) -> Tariff:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tariff.toml"
            path.write_text(text, encoding="utf-8")
            return load_tariff(path)

    def assert_rejected(self, text: str, message: str) -> None:
        with self.assertRaisesRegex(TariffError, message):
            self.load(text)

    def test_valid_file(self) -> None:
        tariff = self.load(VALID)
        self.assertEqual(tariff.vat, 0.05)
        self.assertEqual(
            tariff.taxable, {"generation": 0.1789, "network": 0.0393, "public_service_obligations": 0.00051}
        )
        self.assertEqual(tariff.untaxed, {"res_and_es_fund": 0.005})

    def test_the_shipped_example_loads_and_gives_the_documented_price(self) -> None:
        self.assertEqual(price_per_kwh(load_tariff(EXAMPLE_TARIFF), 9.6314), 0.3358)

    def test_untaxed_section_is_optional_and_integers_are_numbers(self) -> None:
        tariff = self.load("vat = 0\n[taxable]\nenergy = 1\n")
        self.assertEqual((tariff.vat, tariff.taxable, tariff.untaxed), (0.0, {"energy": 1.0}, {}))

    def test_a_component_of_zero_is_fine(self) -> None:
        # a charge that does not apply to you is a 0, not a reason to delete the line
        tariff = self.load("vat = 0.05\n[taxable]\nenergy = 0.2\npso = 0\n[untaxed]\nfund = 0.0\n")
        self.assertEqual((tariff.taxable, tariff.untaxed), ({"energy": 0.2, "pso": 0.0}, {"fund": 0.0}))

    def test_vat_must_be_a_rate_not_a_percentage(self) -> None:
        self.assert_rejected("vat = 5\n[taxable]\na = 0.1\n", "vat must be a rate between 0 and 1")

    def test_vat_is_required(self) -> None:
        self.assert_rejected("[taxable]\na = 0.1\n", "vat must be a rate")

    def test_taxable_needs_a_component(self) -> None:
        self.assert_rejected("vat = 0.05\n", r"\[taxable\] needs at least one component")

    def test_components_must_be_plain_non_negative_numbers(self) -> None:
        self.assert_rejected('vat = 0.05\n[taxable]\na = "0.1"\n', "a must be a number")
        self.assert_rejected("vat = 0.05\n[taxable]\na = -0.1\n", "a must be a number")
        self.assert_rejected("vat = 0.05\n[taxable]\na = true\n", "a must be a number")
        self.assert_rejected("vat = 0.05\n[taxable]\na = nan\n", "a must be a number")

    def test_a_section_must_be_a_table(self) -> None:
        self.assert_rejected("vat = 0.05\ntaxable = 3\n", "must be a table")

    def test_unknown_keys_are_rejected_so_typos_do_not_pass_silently(self) -> None:
        self.assert_rejected(VALID + "\n[untaxxed]\nx = 1\n", "unknown keys untaxxed")

    def test_broken_toml(self) -> None:
        self.assert_rejected("vat = [", "tariff.toml")

    def test_vat_boundaries(self) -> None:
        for vat in ("1", "-0.1", "nan", '"0.05"', "true", "false"):
            with self.subTest(vat=vat):
                self.assert_rejected(f"vat = {vat}\n[taxable]\na = 0.1\n", "vat must be a rate")

    def test_a_byte_order_mark_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tariff.toml"
            path.write_bytes(b"\xef\xbb\xbf" + VALID.encode())
            self.assertEqual(load_tariff(path).vat, 0.05)

    def test_a_file_that_is_not_utf8_text(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tariff.toml"
            path.write_bytes(b"\xff\xfevat = 0.05")
            with self.assertRaisesRegex(TariffError, "is not a UTF-8 text file"):
                load_tariff(path)

    def test_missing_file(self) -> None:
        with self.assertRaisesRegex(TariffError, "reading .* failed: FileNotFoundError"):
            load_tariff(Path("/nonexistent/tariff.toml"))


class PriceTest(unittest.TestCase):
    TARIFF = Tariff(vat=0.05, taxable={"g": 0.1789, "n": 0.0393, "p": 0.00051}, untaxed={"f": 0.005})

    def test_vat_covers_the_taxable_components_and_the_fuel_adjustment_but_not_the_untaxed_ones(self) -> None:
        # (0.1789 + 0.0393 + 0.00051 + 0.096314) * 1.05 + 0.005
        self.assertEqual(price_per_kwh(self.TARIFF, 9.6314), 0.3358)
        self.assertEqual(price_per_kwh(self.TARIFF, 9.1788), 0.3310)

    def test_a_negative_fuel_adjustment_lowers_the_price(self) -> None:
        self.assertLess(price_per_kwh(self.TARIFF, -2.0), price_per_kwh(self.TARIFF, 0.0))

    def test_result_is_rounded_to_four_decimals(self) -> None:
        self.assertEqual(price_per_kwh(Tariff(0.0, {"a": 0.123456}, {}), 0.0), 0.1235)

    def test_implausible_prices_are_refused(self) -> None:
        with self.assertRaisesRegex(TariffError, "implausible price"):
            price_per_kwh(Tariff(0.0, {"a": 0.0}, {}), 0.0)
        with self.assertRaisesRegex(TariffError, "implausible price"):
            price_per_kwh(Tariff(0.0, {"a": 7.0}, {}), 0.0)
        with self.assertRaisesRegex(TariffError, "implausible price"):
            price_per_kwh(Tariff(0.0, {"a": 5.0}, {}), 0.0)
        self.assertEqual(price_per_kwh(Tariff(0.0, {"a": 4.9}, {}), 0.0), 4.9)
        self.assertEqual(price_per_kwh(Tariff(0.0, {"a": 0.0001}, {}), 0.0), 0.0001)
