"""Read the HTML tables of a page into rectangular grids of text, resolving rowspan and colspan."""

from __future__ import annotations

from html.parser import HTMLParser

from eac_fuel_price.errors import EacFuelPriceError

MAX_SPAN = 100
MAX_ROWS = 2000
MAX_COLUMNS = 200
MAX_CELLS = 100_000


class TableError(EacFuelPriceError):
    """The page's tables are cut off or larger than any real table of this kind."""


class _Cell:
    __slots__ = ("colspan", "parts", "rowspan")

    def __init__(self, rowspan: int, colspan: int) -> None:
        self.parts: list[str] = []
        self.rowspan = rowspan
        self.colspan = colspan

    @property
    def text(self) -> str:
        return " ".join("".join(self.parts).split())


def _span(attrs: list[tuple[str, str | None]], name: str) -> int:
    for key, value in attrs:
        if key == name and value is not None and value.strip().isascii() and value.strip().isdigit():
            return max(1, min(int(value), MAX_SPAN))
    return 1


class _Parser(HTMLParser):
    """Collects the cells of every outermost table; tables nested inside a cell are ignored."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[_Cell]]] = []
        self.open_tables = 0
        self._row: list[_Cell] | None = None
        self._cell: _Cell | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self.open_tables += 1
            if self.open_tables == 1:
                self.tables.append([])
        elif self.open_tables != 1:
            return
        elif tag == "tr":
            if len(self.tables[-1]) >= MAX_ROWS:
                raise TableError(f"a table has more than {MAX_ROWS} rows")
            self._row = []
            self._cell = None
            self.tables[-1].append(self._row)
        elif tag in ("td", "th") and self._row is not None:
            self._cell = _Cell(_span(attrs, "rowspan"), _span(attrs, "colspan"))
            self._row.append(self._cell)
        elif self._cell is not None:
            self._cell.parts.append(" ")  # a line break or any other tag ends a word

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            self.open_tables = max(0, self.open_tables - 1)
        elif self.open_tables != 1:
            return
        elif tag in ("td", "th"):
            self._cell = None
        elif tag == "tr":
            self._row = None
            self._cell = None
        elif self._cell is not None:
            self._cell.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self.open_tables == 1 and self._cell is not None:
            self._cell.parts.append(data)


def _expand(rows: list[list[_Cell]], budget: int) -> tuple[list[list[str]], int]:
    """Copy each cell into every grid position it covers, so that all rows line up by column."""
    grid: list[list[str]] = []
    carried: dict[int, tuple[str, int]] = {}
    for row in rows:
        out: list[str] = []
        pending = iter(row)
        while True:
            column = len(out)
            if column in carried:
                text, left = carried.pop(column)
                out.append(text)
                if left > 1:
                    carried[column] = (text, left - 1)
                continue
            cell = next(pending, None)
            if cell is None:
                break
            text = cell.text
            for offset in range(cell.colspan):
                out.append(text)
                if cell.rowspan > 1:
                    carried[column + offset] = (text, cell.rowspan - 1)
            if len(out) > MAX_COLUMNS:
                raise TableError(f"a table row is wider than {MAX_COLUMNS} columns")
        budget -= len(out)
        if budget < 0:
            raise TableError(f"the tables have more than {MAX_CELLS} cells")
        grid.append(out)
    return grid, budget


def read_tables(html: str) -> list[list[list[str]]]:
    """Every outermost table of the page as a list of rows; a cell spanning several columns or rows repeats.

    Raises TableError if a table is not closed (the page was probably cut off) or is implausibly large.
    """
    parser = _Parser()
    parser.feed(html)
    parser.close()
    if parser.open_tables:
        raise TableError("a table is not closed, the page may have been cut off")
    tables: list[list[list[str]]] = []
    budget = MAX_CELLS
    for rows in parser.tables:
        grid, budget = _expand(rows, budget)
        tables.append(grid)
    return tables
