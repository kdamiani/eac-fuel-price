import unittest
from unittest import mock

from eac_fuel_price import eac
from eac_fuel_price.eac import EacError, FuelAdjustment, fetch, latest_fuel_adjustment
from tests.helpers import FIXTURE, FakeServer

PAGE = FIXTURE.read_text(encoding="utf-8")

HEADER = (
    '<tr><th rowspan="2">VOLTAGE</th><th rowspan="2">Fuel Adjustment<br /> Coefficient</th>'
    '<th rowspan="2">Monthly<br /> Consumers</th><th rowspan="2">Bimonthly<br /> Consumers</th>'
    '<th>Weighted Average Fuel Price</th><th colspan="2">Fuel Adjustment (cent/kWh)</th>'
    '<th rowspan="2">Revised Fuel Adjustment Price<br /> (cent/kWh)</th></tr>'
    "<tr><th>Euro</th><th>VOLTAGE</th><th>Total</th></tr>"
)


def row(voltage: str, monthly: str, bimonthly: str, revised: str) -> str:
    return (
        f"<tr><td>{voltage}</td><td>0,0002</td><td>{monthly}</td><td>{bimonthly}</td><td>700,00</td>"
        f"<td>{voltage}</td><td>10,5</td><td><strong>{revised}</strong></td></tr>"
    )


def page(*rows: str, header: str = HEADER) -> str:
    return "<html><body><table>" + header + "".join(rows) + "</table></body></html>"


class RealTableTest(unittest.TestCase):
    def test_newest_low_voltage_row_of_the_real_page(self) -> None:
        self.assertEqual(latest_fuel_adjustment(PAGE), FuelAdjustment("LOW", "November", "December", 9.6314))

    def test_other_voltage_levels(self) -> None:
        self.assertEqual(latest_fuel_adjustment(PAGE, "high").cents_per_kwh, 9.1788)
        self.assertEqual(latest_fuel_adjustment(PAGE, "MEDIUM").cents_per_kwh, 9.3946)

    def test_the_unpublished_december_rows_are_skipped(self) -> None:
        self.assertIn("December", PAGE)
        self.assertNotEqual(latest_fuel_adjustment(PAGE).monthly, "December")


class SyntheticTableTest(unittest.TestCase):
    def test_newest_row_with_a_price_wins(self) -> None:
        html = page(
            row("LOW", "May", "June", "8,0000"), row("LOW", "June", "July", "9,5000"), row("LOW", "July", "", "")
        )
        self.assertEqual(latest_fuel_adjustment(html), FuelAdjustment("LOW", "June", "July", 9.5))

    def test_other_voltage_rows_do_not_count(self) -> None:
        html = page(row("LOW", "May", "June", "8,0000"), row("HIGH", "June", "July", "7,0000"))
        self.assertEqual(latest_fuel_adjustment(html).monthly, "May")

    def test_first_group_without_a_monthly_label(self) -> None:
        html = page(row("LOW", "", "January", "9,9308"))
        adjustment = latest_fuel_adjustment(html)
        self.assertEqual((adjustment.monthly, adjustment.bimonthly), ("", "January"))

    def test_columns_are_found_by_their_headings_not_by_position(self) -> None:
        header = (
            "<tr><th>Revised Fuel Adjustment Price</th><th>Bimonthly Consumers</th><th>Monthly Consumers</th>"
            "<th>VOLTAGE</th></tr>"
        )
        html = page("<tr><td>6,5</td><td>Feb</td><td>Jan</td><td>LOW</td></tr>", header=header)
        self.assertEqual(latest_fuel_adjustment(html), FuelAdjustment("LOW", "Jan", "Feb", 6.5))

    def test_a_row_shorter_than_the_header_is_ignored(self) -> None:
        html = page(row("LOW", "May", "June", "8,0000"), "<tr><td>LOW</td><td>x</td></tr>")
        self.assertEqual(latest_fuel_adjustment(html).monthly, "May")

    def test_decimal_point_and_thousands_separators(self) -> None:
        self.assertEqual(latest_fuel_adjustment(page(row("LOW", "May", "June", "9.5"))).cents_per_kwh, 9.5)
        self.assertEqual(latest_fuel_adjustment(page(row("LOW", "May", "June", "-1.2,5"))).cents_per_kwh, -12.5)

    def test_a_negative_adjustment_is_fine(self) -> None:
        self.assertEqual(latest_fuel_adjustment(page(row("LOW", "May", "June", "-2,5"))).cents_per_kwh, -2.5)


class FailureTest(unittest.TestCase):
    def assert_fails(self, html: str, message: str, voltage: str = "LOW") -> None:
        with self.assertRaisesRegex(EacError, message):
            latest_fuel_adjustment(html, voltage)

    def test_page_without_a_table(self) -> None:
        self.assert_fails("<p>Maintenance</p>", "layout changed")

    def test_table_without_the_price_column(self) -> None:
        header = "<tr><th>VOLTAGE</th><th>Monthly Consumers</th><th>Bimonthly Consumers</th></tr>"
        self.assert_fails(page(header=header), "layout changed")

    def test_no_row_with_a_price(self) -> None:
        self.assert_fails(page(row("LOW", "December", "", "")), "no LOW voltage row")

    def test_unreadable_number(self) -> None:
        self.assert_fails(page(row("LOW", "May", "June", "n/a")), "unreadable number 'n/a'")
        self.assert_fails(page(row("LOW", "May", "June", "nan")), "unreadable number 'nan'")

    def test_implausible_number(self) -> None:
        self.assert_fails(page(row("LOW", "May", "June", "999,0")), "implausible")
        self.assert_fails(page(row("LOW", "May", "June", "-80,0")), "implausible")

    def test_unknown_voltage_level(self) -> None:
        self.assert_fails(PAGE, "voltage must be one of", voltage="ultra")


class FetchTest(unittest.TestCase):
    def test_reads_the_page(self) -> None:
        with FakeServer() as server:
            self.assertEqual(fetch(server.url + "/fuel"), PAGE)

    def test_http_error_becomes_eac_error(self) -> None:
        with FakeServer() as server, self.assertRaisesRegex(EacError, "reading .* failed: HTTPError"):
            fetch(server.url + "/missing")

    def test_unreachable_server(self) -> None:
        with FakeServer() as server:
            url = server.url + "/fuel"
        with self.assertRaisesRegex(EacError, "failed"):
            fetch(url, timeout=2)

    def test_only_http_and_https(self) -> None:
        with self.assertRaisesRegex(EacError, "must start with http"):
            fetch("file:///etc/hosts")

    def test_a_page_over_the_size_limit(self) -> None:
        with (
            FakeServer() as server,
            mock.patch.object(eac, "MAX_PAGE_BYTES", 100),
            self.assertRaisesRegex(EacError, "larger than 100 bytes"),
        ):
            fetch(server.url + "/fuel")
