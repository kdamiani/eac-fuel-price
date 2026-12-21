import datetime
import unittest
from unittest import mock

from eac_fuel_price import __version__, eac
from eac_fuel_price.eac import EacError, FuelAdjustment, fetch, latest_fuel_adjustment
from tests.helpers import FIXTURE, HEADER, SYNTHETIC_TODAY, TODAY, FakeServer, months, page, redirect_to, row

PAGE = FIXTURE.read_text(encoding="utf-8")


def run(*rows: str, today: datetime.date = SYNTHETIC_TODAY, **kwargs: float | bool) -> FuelAdjustment:
    return latest_fuel_adjustment(page(*rows), today=today, **kwargs)


class RealTableTest(unittest.TestCase):
    def test_newest_low_voltage_row_of_the_real_page(self) -> None:
        self.assertEqual(
            latest_fuel_adjustment(PAGE, today=TODAY),
            FuelAdjustment("LOW", "November", "December", 9.6314, behind_months=0, compared=True),
        )

    def test_other_voltage_levels(self) -> None:
        self.assertEqual(latest_fuel_adjustment(PAGE, "high", today=TODAY).cents_per_kwh, 9.1788)
        self.assertEqual(latest_fuel_adjustment(PAGE, "MEDIUM", today=TODAY).cents_per_kwh, 9.3946)

    def test_the_unpublished_december_row_is_skipped(self) -> None:
        self.assertIn("January 2027", PAGE)
        self.assertEqual(latest_fuel_adjustment(PAGE, today=TODAY).monthly, "November")

    def test_the_real_table_passes_on_every_day_of_the_window_and_fails_outside_it(self) -> None:
        # The newest value is for December (bimonthly label): fine from one month before until three months after.
        for day in (datetime.date(2026, 11, 30), datetime.date(2026, 12, 1), datetime.date(2027, 3, 31)):
            with self.subTest(day=day):
                self.assertEqual(latest_fuel_adjustment(PAGE, today=day).cents_per_kwh, 9.6314)
        for day in (datetime.date(2026, 10, 31), datetime.date(2027, 4, 1)):
            with self.subTest(day=day), self.assertRaisesRegex(EacError, "not close to today's month"):
                latest_fuel_adjustment(PAGE, today=day)

    def test_today_is_the_real_date(self) -> None:
        self.assertIsInstance(eac._today(), datetime.date)

    def test_the_default_for_today_is_the_current_date(self) -> None:
        with mock.patch.object(eac, "_today", return_value=TODAY) as today:
            self.assertEqual(latest_fuel_adjustment(PAGE).cents_per_kwh, 9.6314)
        today.assert_called_once_with()

    def test_the_page_cut_off_inside_the_table(self) -> None:
        cut = PAGE[: PAGE.index("January 2027")]
        with self.assertRaisesRegex(EacError, "layout changed: a table is not closed, the page may have been cut off"):
            latest_fuel_adjustment(cut, today=TODAY)


class SyntheticTableTest(unittest.TestCase):
    def test_newest_priced_row_wins(self) -> None:
        result = run(*months(["8,0000", "9,5000", ""]))
        self.assertEqual(result, FuelAdjustment("LOW", "February", "March", 9.5, behind_months=1, compared=True))

    def test_other_voltage_rows_do_not_count(self) -> None:
        high = months(["7,0000", "7,0000", "7,0000"], "HIGH")
        low = months(["8,0000", "8,5000", ""])
        self.assertEqual(run(*[x for pair in zip(high, low, strict=True) for x in pair]).cents_per_kwh, 8.5)

    def test_a_lower_case_voltage_cell_is_read(self) -> None:
        self.assertEqual(run(*months(["8,0000", "8,5000"], "low")).cents_per_kwh, 8.5)

    def test_first_group_without_a_monthly_label(self) -> None:
        result = run(row("LOW", "", "January", "9,9308"), today=datetime.date(2026, 1, 20))
        self.assertEqual((result.monthly, result.bimonthly), ("", "January"))

    def test_columns_are_found_by_their_headings_not_by_position(self) -> None:
        header = (
            "<tr><th>Revised Fuel Adjustment Price (cent/kWh)</th><th>Bimonthly Consumers</th>"
            "<th>Monthly Consumers</th><th>VOLTAGE</th></tr>"
        )
        html = page("<tr><td>6,5</td><td>Feb</td><td>Jan</td><td>LOW</td></tr>", header=header)
        # "Feb" is not a full month name: the label is refused rather than guessed
        with self.assertRaisesRegex(EacError, "unexpected month label 'Feb'"):
            latest_fuel_adjustment(html, today=datetime.date(2026, 2, 1))
        html = html.replace("Feb", "February").replace("Jan<", "January<")
        self.assertEqual(
            latest_fuel_adjustment(html, today=datetime.date(2026, 2, 1)),
            FuelAdjustment("LOW", "January", "February", 6.5, behind_months=0, compared=False),
        )

    def test_a_negative_adjustment_is_fine(self) -> None:
        self.assertEqual(run(*months(["-2,0000", "-2,5000"])).cents_per_kwh, -2.5)

    def test_a_label_with_a_year(self) -> None:
        result = run(row("LOW", "December", "January 2027", "9,0"), today=datetime.date(2026, 12, 29))
        self.assertEqual(result.bimonthly, "January 2027")


class StrictRowsTest(unittest.TestCase):
    """What the first review found: a damaged newest row must stop the run, not fall back to the month before."""

    def assert_fails(self, html: str, message: str) -> None:
        with self.assertRaisesRegex(EacError, message):
            latest_fuel_adjustment(html, today=SYNTHETIC_TODAY)

    def test_a_voltage_cell_with_an_extra_mark(self) -> None:
        low = months(["8,0000", "9,5000", "9,9000"])
        low[-1] = low[-1].replace("<td>LOW</td>", "<td>LOW*</td>", 1)
        self.assert_fails(page(*low), "unexpected voltage 'LOW\\*'")

    def test_a_newest_row_with_a_missing_cell(self) -> None:
        low = months(["8,0000", "9,5000", "9,9000"])
        low[-1] = low[-1].replace("<td>10,5</td>", "", 1)
        self.assert_fails(page(*low), "a row has 7 columns, the heading has 8")

    def test_a_stray_row_that_is_not_a_voltage_row(self) -> None:
        stray = "<tr><td>Note</td><td>*</td><td></td><td></td><td></td><td></td><td></td><td></td></tr>"
        self.assert_fails(page(*months(["8,0000", "9,5000"]), stray), "unexpected voltage 'Note'")

    def test_a_repeated_heading_line_between_the_rows_is_skipped(self) -> None:
        repeated = "<tr><td>VOLTAGE</td>" + "<td>x</td>" * 7 + "</tr>"
        html = page(*months(["8,0000"]), repeated)
        self.assertEqual(latest_fuel_adjustment(html, today=datetime.date(2026, 2, 10)).cents_per_kwh, 8.0)

    def test_no_row_of_the_requested_voltage(self) -> None:
        self.assert_fails(page(*months(["8,0000"], "HIGH")), "no LOW voltage rows")

    def test_no_row_has_a_price_yet(self) -> None:
        self.assert_fails(page(*months(["", ""])), "no LOW voltage row with a revised fuel adjustment price")

    def test_rows_newest_first(self) -> None:
        self.assert_fails(page(*reversed(months(["8,0000", "9,5000", "9,9000"]))), "month by month, oldest first")

    def test_a_month_twice(self) -> None:
        rows = months(["8,0000", "8,2000"])
        self.assert_fails(page(rows[0], rows[1], rows[1]), "month by month, oldest first")

    def test_a_heading_that_only_contains_the_word_voltage(self) -> None:
        html = page(
            *months(["8,0000"]), header=HEADER.replace('<th rowspan="2">VOLTAGE</th>', "<th>Voltage level</th>", 1)
        )
        self.assert_fails(html, "layout changed: no table")

    def test_a_voltage_cell_with_something_in_front(self) -> None:
        low = months(["8,0000", "9,5000"])
        low[-1] = low[-1].replace("<td>LOW</td>", "<td>x LOW</td>", 1)
        self.assert_fails(page(*low), "unexpected voltage 'x LOW'")

    def test_a_missing_month(self) -> None:
        rows = months(["8,0000", "8,2000", "8,4000"])
        self.assert_fails(page(rows[0], rows[2]), "month by month, oldest first")

    def test_two_tables_with_the_columns(self) -> None:
        table = page(*months(["8,0000", "9,5000"]))
        self.assert_fails(table + table, "more than one table")

    def test_no_table_at_all(self) -> None:
        self.assert_fails("<p>Maintenance</p>", "layout changed: no table")

    def test_a_table_without_the_price_column(self) -> None:
        header = "<tr><th>VOLTAGE</th><th>Monthly Consumers</th><th>Bimonthly Consumers</th></tr>"
        self.assert_fails(page(header=header), "layout changed: no table")

    def test_an_unknown_voltage_level(self) -> None:
        with self.assertRaisesRegex(EacError, "voltage must be one of"):
            latest_fuel_adjustment(PAGE, "ultra", today=TODAY)


class ValueChecksTest(unittest.TestCase):
    def assert_fails(self, html: str, message: str, **kwargs: float) -> None:
        with self.assertRaisesRegex(EacError, message):
            latest_fuel_adjustment(html, today=SYNTHETIC_TODAY, **kwargs)

    def test_a_placeholder_zero_in_the_newest_row(self) -> None:
        self.assert_fails(page(*months(["9,7312", "9,6000", "0,00"])), "jumped from 9.6 to 0.0")

    def test_a_shifted_decimal_comma(self) -> None:
        self.assert_fails(page(*months(["9,7312", "9,6000", "96,314"])), "jumped from 9.6 to 96.314")

    def test_a_heading_that_changed_its_unit(self) -> None:
        html = page(*months(["9,7312", "0,096314"])).replace("(cent/kWh)", "(EUR/kWh)")
        self.assert_fails(html, "no longer in cent/kWh")

    def test_the_largest_allowed_change_passes_and_one_step_more_does_not(self) -> None:
        # a factor of 5: 10 may become 50 or 2, but not 50.1 or 1.9
        self.assertEqual(run(*months(["10,0", "50,0"])).cents_per_kwh, 50.0)
        self.assert_fails(page(*months(["10,0", "50,1"])), "jumped from 10.0 to 50.1")
        self.assertEqual(run(*months(["10,0", "2,0"])).cents_per_kwh, 2.0)
        self.assert_fails(page(*months(["10,0", "1,9"])), "jumped from 10.0 to 1.9")

    def test_the_real_moves_of_2026_pass_and_a_shifted_comma_does_not(self) -> None:
        # May 2026 (7.4165 to 2.3796) and June 2026 (2.3796 to 3.6074) are in the EAC table
        self.assertEqual(run(*months(["7,4165", "2,3796"])).cents_per_kwh, 2.3796)
        self.assertEqual(run(*months(["2,3796", "3,6074"])).cents_per_kwh, 3.6074)
        self.assert_fails(page(*months(["9,7312", "0,97312"])), "jumped from 9.7312 to 0.97312")
        self.assert_fails(page(*months(["9,7312", "97,312"])), "jumped from 9.7312 to 97.312")

    def test_the_allowed_change_of_a_negative_value_is_measured_by_its_size(self) -> None:
        self.assertEqual(run(*months(["-9,0", "-45,0"])).cents_per_kwh, -45.0)
        self.assert_fails(page(*months(["-9,0", "-45,1"])), "jumped from -9.0 to -45.1")
        self.assertEqual(run(*months(["-10,0", "-2,0"])).cents_per_kwh, -2.0)
        self.assert_fails(page(*months(["-10,0", "-1,9"])), "jumped from -10.0 to -1.9")

    def test_a_change_of_sign_is_refused_unless_it_is_allowed(self) -> None:
        self.assert_fails(page(*months(["3,0", "-3,0"])), "jumped from 3.0 to -3.0.*run again with --allow-sign-change")
        self.assert_fails(page(*months(["-3,0", "3,0"])), "jumped from -3.0 to 3.0.*run again with --allow-sign-change")
        self.assertEqual(run(*months(["3,0", "-3,0"]), allow_sign_change=True).cents_per_kwh, -3.0)
        self.assertEqual(run(*months(["-3,0", "3,0"]), allow_sign_change=True).cents_per_kwh, 3.0)

    def test_a_move_to_or_from_zero_is_refused_unless_it_is_allowed(self) -> None:
        self.assert_fails(page(*months(["9,7312", "9,6000", "0,00"])), "to 0.0.*--allow-sign-change")
        self.assert_fails(page(*months(["0,00", "3,0"])), "from 0.0 to 3.0.*--allow-sign-change")
        self.assertEqual(run(*months(["0,00", "3,0"]), allow_sign_change=True).cents_per_kwh, 3.0)
        self.assertEqual(run(*months(["3,0", "0,00"]), allow_sign_change=True).cents_per_kwh, 0.0)

    def test_the_plausible_range_still_applies_when_a_sign_change_is_allowed(self) -> None:
        with self.assertRaisesRegex(EacError, "implausible fuel adjustment 100.0"):
            run(*months(["-3,0", "100,0"]), allow_sign_change=True)

    def test_small_values_may_change_by_one_cent(self) -> None:
        self.assertEqual(run(*months(["0,5", "1,5"])).cents_per_kwh, 1.5)
        self.assertEqual(run(*months(["-0,5", "0,5"])).cents_per_kwh, 0.5)
        self.assert_fails(page(*months(["0,2", "1,3"])), "jumped")
        self.assert_fails(page(*months(["-0,5", "0,6"])), "jumped")

    def test_the_allowed_change_can_be_set(self) -> None:
        html = page(*months(["10,0", "60,0"]))
        self.assert_fails(html, "run again with --max-factor")
        self.assertEqual(run(*months(["10,0", "60,0"]), max_factor=6).cents_per_kwh, 60.0)
        self.assert_fails(html, "jumped", max_factor=5.9)

    def test_a_factor_that_is_not_a_factor_is_an_error_of_the_caller(self) -> None:
        html = page(*months(["10,0", "20,0"]))
        for factor in (1, 0.5, 0, -5, float("nan"), float("inf")):
            with self.subTest(factor=factor), self.assertRaisesRegex(ValueError, "max_factor must be"):
                latest_fuel_adjustment(html, today=SYNTHETIC_TODAY, max_factor=factor)
        with self.assertRaisesRegex(ValueError, "max_factor must be"):  # also with a single row to compare
            latest_fuel_adjustment(page(*months(["10,0"])), today=SYNTHETIC_TODAY, max_factor=1)

    def test_a_single_row_has_nothing_to_compare_with_but_must_be_plausible(self) -> None:
        self.assertEqual(run(*months(["7,5"])).cents_per_kwh, 7.5)
        self.assertEqual(run(*months(["99,9"])).cents_per_kwh, 99.9)
        self.assertEqual(run(*months(["-49,9"])).cents_per_kwh, -49.9)
        self.assert_fails(page(*months(["100,0"])), "implausible fuel adjustment 100.0")
        self.assert_fails(page(*months(["-50,0"])), "implausible fuel adjustment -50.0")

    def test_a_footnote_mark_or_hidden_text_inside_the_value(self) -> None:
        self.assert_fails(page(*months(["9,6<sup>1</sup>"])), "unreadable number '9,6 1'")
        self.assert_fails(page(*months(["<span hidden>1</span>9,6"])), "unreadable number '1 9,6'")

    def test_label_text_with_control_characters_is_never_shown_raw(self) -> None:
        html = page(row("LOW", "May", "Jun\x1b[31me", "9,0"))
        with self.assertRaises(EacError) as caught:
            latest_fuel_adjustment(html, today=SYNTHETIC_TODAY)
        self.assertNotIn("\x1b", str(caught.exception))
        self.assertIn("\\x1b", str(caught.exception))

    def test_a_label_that_is_not_a_month(self) -> None:
        self.assert_fails(page(row("LOW", "May", "Smarch", "9,0")), "unexpected month label 'Smarch'")
        self.assert_fails(page(row("LOW", "May", "June 99", "9,0")), "unexpected month label 'June 99'")
        self.assert_fails(page(row("LOW", "Foo", "June", "9,0")), "unexpected month label 'Foo'")


class CheckChangeTest(unittest.TestCase):
    def test_a_change_of_exactly_one_cent_is_allowed_whatever_the_floats_say(self) -> None:
        # as floats, 2.2 - 1.2 is 1.0000000000000002, and with a limit of 1.5 times the move is not covered by the
        # factor either (2.2 / 1.2 is 1.83), so only the exact subtraction lets it through
        self.assertGreater(abs(2.2 - 1.2), 1.0)
        self.assertGreater(2.2, 1.5 * 1.2)
        eac.check_change(1.2, 2.2, 1.5)
        eac.check_change(2.2, 1.2, 1.5)
        eac.check_change(0.1, 1.1, 1.5)
        eac.check_change(1.1, 0.1, 1.5)
        with self.assertRaisesRegex(EacError, "jumped from 0.4 to 1.5 c/kWh"):
            eac.check_change(0.4, 1.5, 2)

    def test_a_change_of_exactly_the_factor_is_allowed_whatever_the_floats_say(self) -> None:
        # as floats, 1.284 / 0.2568 is 5.000000000000001, which would be refused at a factor of 5
        self.assertGreater(1.284 / 0.2568, 5)
        eac.check_change(0.2568, 1.284, 5)
        eac.check_change(1.284, 0.2568, 5)
        with self.assertRaises(EacError):
            eac.check_change(0.2568, 1.2841, 5)
        with self.assertRaises(EacError):
            eac.check_change(1.2841, 0.2568, 5)

    def test_a_move_through_zero_is_refused_whatever_the_factor(self) -> None:
        for before, after in ((1.5, -0.6), (2.0, -1.5), (-3.0, 2.0), (0.0, 3.0), (3.0, 0.0), (-3.0, 0.0), (0.0, -3.0)):
            with self.subTest(before=before, after=after):
                with self.assertRaisesRegex(EacError, "through zero.*--allow-sign-change") as caught:
                    eac.check_change(before, after, 1e300)
                self.assertNotIn("--max-factor", str(caught.exception))
                eac.check_change(before, after, 5, allow_sign_change=True)

    def test_allowing_a_sign_change_does_not_lift_the_factor_for_the_same_sign(self) -> None:
        with self.assertRaisesRegex(EacError, "factor of 5"):
            eac.check_change(10.0, 51.0, 5, allow_sign_change=True)
        with self.assertRaisesRegex(EacError, "factor of 5"):
            eac.check_change(-10.0, -51.0, 5, allow_sign_change=True)

    def test_a_factor_that_is_not_a_factor_is_refused(self) -> None:
        for factor in (1, 0.5, 0, -5, float("nan"), float("inf")):
            with self.subTest(factor=factor), self.assertRaisesRegex(ValueError, "max_factor must be"):
                eac.check_change(10.0, 20.0, factor)

    def test_the_factor_limit_applies_above_one_cent(self) -> None:
        eac.check_change(10.0, 50.0, 5)
        eac.check_change(50.0, 10.0, 5)
        eac.check_change(10.0, 2.0, 5)
        eac.check_change(2.0, 10.0, 5)
        for before, after in ((10.0, 50.1), (50.1, 10.0), (10.0, 1.9), (1.9, 10.0)):
            with (
                self.subTest(before=before, after=after),
                self.assertRaisesRegex(EacError, f"jumped from {before} to {after} c/kWh"),
            ):
                eac.check_change(before, after, 5)

    def test_the_factor_can_be_a_fraction(self) -> None:
        eac.check_change(10.0, 25.0, 2.5)
        with self.assertRaises(EacError):
            eac.check_change(10.0, 25.1, 2.5)

    def test_the_message_says_what_was_compared(self) -> None:
        with self.assertRaisesRegex(
            EacError, r"\(the month before\), more than the allowed factor of 5; if.*--max-factor"
        ):
            eac.check_change(1.0, 9.0, 5)
        with self.assertRaisesRegex(EacError, r"\(what Home Assistant holds\)"):
            eac.check_change(1.0, 9.0, 5, "what Home Assistant holds")


class CalendarTest(unittest.TestCase):
    """The last label of the real page names a year ("January 2027"): with it a page a whole year old is caught."""

    def test_a_page_a_year_old_or_a_year_ahead_is_not_current(self) -> None:
        for day in (datetime.date(2027, 12, 21), datetime.date(2025, 12, 21)):
            with self.subTest(day=day), self.assertRaisesRegex(EacError, "not close to today's month"):
                latest_fuel_adjustment(PAGE, today=day)

    def test_how_far_behind_the_newest_value_is(self) -> None:
        for day, behind in (
            (datetime.date(2026, 11, 30), -1),
            (datetime.date(2026, 12, 1), 0),
            (datetime.date(2027, 1, 31), 1),
            (datetime.date(2027, 3, 31), 3),
        ):
            with self.subTest(day=day):
                self.assertEqual(latest_fuel_adjustment(PAGE, today=day).behind_months, behind)

    def test_a_year_in_the_first_row_fixes_all_rows(self) -> None:
        rows = [row("LOW", "", "December 2026", "8,0"), row("LOW", "December", "January", "8,1")]
        self.assertEqual(run(*rows, today=datetime.date(2027, 1, 15)).behind_months, 0)
        with self.assertRaisesRegex(EacError, "not close to today's month"):
            run(*rows, today=datetime.date(2027, 5, 1))

    def test_years_that_do_not_fit_the_order_of_the_rows(self) -> None:
        rows = [row("LOW", "November", "December 2026", "8,0"), row("LOW", "December", "January 2026", "8,1")]
        with self.assertRaisesRegex(EacError, "years in the month labels do not fit"):
            run(*rows, today=datetime.date(2027, 1, 15))

    def test_without_a_year_only_the_month_is_compared(self) -> None:
        rows = months(["8,0", "8,5"])  # the newest value is for March
        for day, behind in (
            (datetime.date(2026, 2, 10), -1),
            (datetime.date(2026, 4, 10), 1),
            (datetime.date(2026, 6, 10), 3),
        ):
            with self.subTest(day=day):
                self.assertEqual(run(*rows, today=day).behind_months, behind)
        for day in (datetime.date(2026, 1, 10), datetime.date(2026, 7, 10), datetime.date(2026, 12, 10)):
            with self.subTest(day=day), self.assertRaisesRegex(EacError, "not close to today's month"):
                run(*rows, today=day)

    def test_the_window_wraps_around_the_new_year_without_a_year(self) -> None:
        december = [row("LOW", "November", "December", "8,0"), row("LOW", "December", "January", "8,1")]
        for day, behind in (
            (datetime.date(2026, 12, 20), -1),
            (datetime.date(2027, 1, 20), 0),
            (datetime.date(2027, 4, 20), 3),
        ):
            with self.subTest(day=day):  # the newest value is for January
                self.assertEqual(run(*december, today=day).behind_months, behind)


class ComparedTest(unittest.TestCase):
    def test_with_two_priced_months_the_value_was_held_against_the_month_before(self) -> None:
        self.assertTrue(run(*months(["7,5", "8,0"])).compared)

    def test_one_priced_month_is_not_compared(self) -> None:
        self.assertFalse(run(*months(["7,5"])).compared)

    def test_an_unpublished_month_before_is_not_compared_either(self) -> None:
        self.assertFalse(run(*months(["", "8,0"])).compared)


class NumberTest(unittest.TestCase):
    def test_formats_the_eac_uses(self) -> None:
        for text, value in (
            ("9,6314", 9.6314),
            ("9.6314", 9.6314),
            ("-2,5", -2.5),
            ("10", 10.0),
            ("1.234,56", 1234.56),
        ):
            with self.subTest(text=text):
                self.assertEqual(eac._number(text), value)

    def test_everything_else_is_refused(self) -> None:
        for text in (
            "",
            " ",
            "1_0",
            "1e1",
            "9,6 3",
            "1,234.56",
            "nan",
            "inf",
            "\u0663,\u0665",
            "\u0663",
            "9,",
            ",5",
            "--1",
            "+1",
            "1,2,3",
            "1.234.567",
            "9,6%",
            "n/a",
        ):
            with self.subTest(text=text), self.assertRaisesRegex(EacError, "unreadable number"):
                eac._number(text)

    def test_a_long_garbage_value_is_shortened_in_the_message(self) -> None:
        with self.assertRaises(EacError) as caught:
            eac._number("x" * 500)
        self.assertLess(len(str(caught.exception)), 80)


class LimitsTest(unittest.TestCase):
    """The README names these limits: the numbers there and here must stay the same."""

    def test_the_limits_the_readme_names(self) -> None:
        self.assertEqual(eac.MAX_PAGE_BYTES, 2 * 1024 * 1024)
        self.assertEqual(eac.FETCH_SECONDS, 60)
        self.assertEqual(eac.DEFAULT_MAX_FACTOR, 5)
        self.assertEqual(eac.MIN_ALLOWED_CHANGE, 1.0)
        self.assertEqual(eac.MAX_BEHIND_MONTHS, 3)


class FetchTest(unittest.TestCase):
    def test_reads_the_page(self) -> None:
        with FakeServer() as server:
            self.assertEqual(fetch(server.url + "/fuel"), PAGE)

    def test_identifies_itself(self) -> None:
        with FakeServer() as server:
            fetch(server.url + "/fuel")
        self.assertEqual(server.headers[0]["user-agent"], f"eac-fuel-price/{__version__}")

    def test_a_page_that_is_not_valid_utf8_is_still_read(self) -> None:
        with FakeServer(page=PAGE.encode() + b"\xff\xfe") as server:
            text = fetch(server.url + "/fuel")
        self.assertEqual(latest_fuel_adjustment(text, today=TODAY).cents_per_kwh, 9.6314)
        self.assertTrue(text.endswith("\ufffd\ufffd"))

    def test_follows_a_redirect(self) -> None:
        with FakeServer() as target, FakeServer() as server:
            server.on_get = redirect_to(target.url)
            self.assertEqual(fetch(server.url + "/fuel"), PAGE)

    def test_http_error_becomes_eac_error(self) -> None:
        with FakeServer() as server, self.assertRaisesRegex(EacError, "reading .* failed: HTTP 404"):
            fetch(server.url + "/missing")

    def test_unreachable_server(self) -> None:
        with FakeServer() as server:
            url = server.url + "/fuel"
        with self.assertRaisesRegex(EacError, "reading .* failed"):
            fetch(url, seconds=2)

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
