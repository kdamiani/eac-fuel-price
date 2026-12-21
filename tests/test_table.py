import unittest

from eac_fuel_price import table
from eac_fuel_price.table import TableError, read_tables


class ReadTablesTest(unittest.TestCase):
    def test_rowspan_and_colspan_repeat_the_cell_in_every_covered_position(self) -> None:
        html = (
            '<table><tr><th rowspan="2">A</th><th colspan="2">B</th></tr>'
            "<tr><td>b1</td><td>b2</td></tr>"
            "<tr><td>x</td><td>y</td><td>z</td></tr></table>"
        )
        self.assertEqual(read_tables(html), [[["A", "B", "B"], ["A", "b1", "b2"], ["x", "y", "z"]]])

    def test_a_cell_spanning_rows_in_the_middle_pushes_later_cells_to_the_right(self) -> None:
        html = '<table><tr><td>a</td><td rowspan="2">m</td><td>c</td></tr><tr><td>d</td><td>e</td></tr></table>'
        self.assertEqual(read_tables(html), [[["a", "m", "c"], ["d", "m", "e"]]])

    def test_line_breaks_and_whitespace_inside_a_cell_become_single_spaces(self) -> None:
        html = "<table><tr><th>Monthly<br /> Consumers</th><td>  a \n b </td></tr></table>"
        self.assertEqual(read_tables(html), [[["Monthly Consumers", "a b"]]])

    def test_a_line_break_without_surrounding_whitespace_separates_words(self) -> None:
        self.assertEqual(
            read_tables("<table><tr><th>Monthly<br />Consumers</th></tr></table>"), [[["Monthly Consumers"]]]
        )

    def test_html_entities_are_decoded_and_a_non_breaking_space_counts_as_a_space(self) -> None:
        self.assertEqual(read_tables("<table><tr><td>A&amp;B&nbsp;C</td></tr></table>"), [[["A&B C"]]])

    def test_cells_and_rows_without_closing_tags(self) -> None:
        html = "<table><tr><td>a<td>b<tr><td>c<td>d</table>"
        self.assertEqual(read_tables(html), [[["a", "b"], ["c", "d"]]])

    def test_two_tables_stay_separate(self) -> None:
        html = "<table><tr><td>1</td></tr></table><p>x</p><table><tr><td>2</td></tr></table>"
        self.assertEqual(read_tables(html), [[["1"]], [["2"]]])

    def test_a_table_inside_a_cell_is_ignored(self) -> None:
        html = "<table><tr><td>outer<table><tr><td>inner</td></tr></table></td><td>next</td></tr></table>"
        tables = read_tables(html)
        self.assertEqual(len(tables), 1)
        self.assertEqual(tables[0], [["outer", "next"]])

    def test_a_huge_span_is_capped(self) -> None:
        tables = read_tables('<table><tr><td colspan="999999999">x</td></tr></table>')
        self.assertEqual(len(tables[0][0]), 100)

    def test_a_page_without_tables(self) -> None:
        self.assertEqual(read_tables("<p>nothing here</p>"), [])


class MarkupInsideCellsTest(unittest.TestCase):
    def test_every_tag_inside_a_cell_ends_a_word(self) -> None:
        for html, text in (
            ("<td>9,6<sup>1</sup></td>", "9,6 1"),
            ("<td>a<b>b</b>c</td>", "a b c"),
            ("<td><span hidden>1</span>9,6</td>", "1 9,6"),
            ("<td>x<br>y</td>", "x y"),
        ):
            with self.subTest(html=html):
                self.assertEqual(read_tables(f"<table><tr>{html}</tr></table>"), [[[text]]])

    def test_text_outside_cells_and_cells_outside_rows_are_dropped(self) -> None:
        self.assertEqual(read_tables("<table>stray<td>lost</td><tr><td>kept</td></tr></table>"), [[["kept"]]])


class SpanValueTest(unittest.TestCase):
    def width(self, attribute: str) -> int:
        return len(read_tables(f"<table><tr><td {attribute}>x</td></tr></table>")[0][0])

    def test_plain_values(self) -> None:
        self.assertEqual(
            (self.width('colspan="3"'), self.width('colspan=" 3 "'), self.width('colspan="100"')), (3, 3, 100)
        )

    def test_values_that_are_not_a_positive_ascii_number_count_as_one(self) -> None:
        for value in ("", "0", "-2", "2.5", "two", "\u00b2", "\u0663", "1e2", "+2"):
            with self.subTest(value=value):
                self.assertEqual(self.width(f'colspan="{value}"'), 1)
        self.assertEqual(self.width("colspan"), 1)

    def test_the_span_is_capped(self) -> None:
        self.assertEqual(self.width('colspan="101"'), table.MAX_SPAN)
        self.assertEqual(self.width('colspan="99999999999999999999"'), table.MAX_SPAN)


class SizeLimitTest(unittest.TestCase):
    """A small page must not be able to ask for a huge grid."""

    def test_rows(self) -> None:
        rows = "<tr><td>x</td></tr>"
        self.assertEqual(len(read_tables(f"<table>{rows * table.MAX_ROWS}</table>")[0]), table.MAX_ROWS)
        with self.assertRaisesRegex(TableError, "more than 2000 rows"):
            read_tables(f"<table>{rows * (table.MAX_ROWS + 1)}</table>")

    def test_columns(self) -> None:
        wide = '<td colspan="100">x</td>'
        self.assertEqual(len(read_tables(f"<table><tr>{wide * 2}</tr></table>")[0][0]), table.MAX_COLUMNS)
        with self.assertRaisesRegex(TableError, "wider than 200 columns"):
            read_tables(f"<table><tr>{wide * 2}<td>x</td></tr></table>")

    def test_cells_in_total(self) -> None:
        full_row = '<tr><td colspan="100">x</td><td colspan="100">x</td></tr>'  # 200 grid cells from 48 bytes
        self.assertEqual(len(read_tables(f"<table>{full_row * 500}</table>")[0]), 500)  # exactly MAX_CELLS
        with self.assertRaisesRegex(TableError, "more than 100000 cells"):
            read_tables(f"<table>{full_row * 501}</table>")
        with self.assertRaisesRegex(TableError, "more than 100000 cells"):  # one cell too many
            read_tables(f"<table>{full_row * 500}<tr><td>x</td></tr></table>")

    def test_a_cell_spanning_rows_is_counted_in_every_row_it_covers(self) -> None:
        tall = '<tr><td rowspan="100">x</td></tr>'  # about 190000 grid cells from 2000 short rows
        with self.assertRaisesRegex(TableError, "more than 100000 cells"):
            read_tables(f"<table>{tall * table.MAX_ROWS}</table>")

    def test_a_cell_spanning_rows_and_columns_runs_into_the_column_limit(self) -> None:
        big = '<tr><td rowspan="100" colspan="100">x</td></tr>'
        with self.assertRaisesRegex(TableError, "wider than 200 columns"):
            read_tables(f"<table>{big * 400}</table>")

    def test_the_budget_is_shared_by_all_tables_of_the_page(self) -> None:
        row = '<tr><td colspan="100">x</td><td colspan="100">x</td></tr>'
        one = f"<table>{row * 300}</table>"  # 60000 grid cells
        self.assertEqual(len(read_tables(one)[0]), 300)
        with self.assertRaisesRegex(TableError, "more than 100000 cells"):
            read_tables(one + one)


class CutOffPageTest(unittest.TestCase):
    def test_a_table_that_is_not_closed(self) -> None:
        for html in (
            "<table><tr><td>a",
            "<table><tr><td>a</td></tr>",
            "<p>x</p><table><tr><td>1</td></tr></table><table>",
        ):
            with self.subTest(html=html), self.assertRaisesRegex(TableError, "not closed"):
                read_tables(html)

    def test_a_stray_closing_tag_is_harmless(self) -> None:
        self.assertEqual(read_tables("</table><table><tr><td>a</td></tr></table></table>"), [[["a"]]])

    def test_a_nested_table_that_is_not_closed_still_counts_as_open(self) -> None:
        with self.assertRaisesRegex(TableError, "not closed"):
            read_tables("<table><tr><td><table><tr><td>a</td></tr></td></tr></table>")
