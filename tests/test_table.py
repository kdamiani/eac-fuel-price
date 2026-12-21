import unittest

from eac_fuel_price.table import read_tables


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
