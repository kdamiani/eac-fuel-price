"""Read the HTML tables of a page into rectangular grids of text, resolving rowspan and colspan."""

from __future__ import annotations

from html.parser import HTMLParser

MAX_SPAN = 100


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
        if key == name and value is not None and value.strip().isdigit():
            return max(1, min(int(value), MAX_SPAN))
    return 1


class _Parser(HTMLParser):
    """Collects the cells of every outermost table; tables nested inside a cell are ignored."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[_Cell]]] = []
        self._depth = 0
        self._row: list[_Cell] | None = None
        self._cell: _Cell | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self.tables.append([])
        elif self._depth != 1:
            return
        elif tag == "tr":
            self._row = []
            self._cell = None
            self.tables[-1].append(self._row)
        elif tag in ("td", "th") and self._row is not None:
            self._cell = _Cell(_span(attrs, "rowspan"), _span(attrs, "colspan"))
            self._row.append(self._cell)
        elif tag == "br" and self._cell is not None:
            self._cell.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            self._depth = max(0, self._depth - 1)
        elif self._depth != 1:
            return
        elif tag in ("td", "th"):
            self._cell = None
        elif tag == "tr":
            self._row = None
            self._cell = None

    def handle_data(self, data: str) -> None:
        if self._depth == 1 and self._cell is not None:
            self._cell.parts.append(data)


def _expand(rows: list[list[_Cell]]) -> list[list[str]]:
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
        grid.append(out)
    return grid


def read_tables(html: str) -> list[list[list[str]]]:
    """Every outermost table of the page as a list of rows; a cell spanning several columns or rows repeats."""
    parser = _Parser()
    parser.feed(html)
    parser.close()
    return [_expand(rows) for rows in parser.tables]
