"""Read the cells of an untrusted .xlsx file without letting it hold the process.

openpyxl runs regular expressions with quadratic running time on text from the
file, reads a part again for every reference to it, and hashes numbers the file
chooses. A file of a few KB can use any of these to hold the process for
minutes. It also passes over what it cannot place: a sheet whose part is
missing, a row out of order. Here that would be text nobody scanned.

openpyxl is given a copy, never the file. A part that is not XML, such as a
picture, is left out. The copy is for reading values: it has no styles but
number formats, no drawings and no charts.

This follows workbooks.py in the App Studio starter (hyperscale-consulting/
skills), which reads an import in a request. Keep the checks in step. It differs
in its limits, in reading cells from the parser rather than iter_rows, and in
refusing sheets in another namespace.

The limits follow the code of openpyxl 3.1.5, which is why pyproject.toml pins
it. Before upgrading, read again: ``Serialisable.from_tree`` (which spellings of
a field it takes), ``ExcelReader`` (which parts it reads, and how often),
``apply_stylesheet`` (what it hashes), ``is_date_format`` and
``worksheet/print_settings.py`` (the slow patterns), and ``WorkSheetParser``.
"""

from __future__ import annotations

import io
import warnings
from collections.abc import Generator
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from typing import cast
from typing import IO
from typing import NamedTuple
from xml.etree import ElementTree

import openpyxl
from openpyxl.packaging.relationship import get_rels_path  # pyright: ignore[reportUnknownVariableType]
from openpyxl.reader.excel import ExcelReader
from openpyxl.utils import get_column_letter
from openpyxl.worksheet._read_only import ReadOnlyWorksheet
from openpyxl.worksheet._reader import VALUE_TAG
from openpyxl.worksheet._reader import WorkSheetParser
from openpyxl.xml.constants import ARC_STYLE
from openpyxl.xml.constants import PKG_REL_NS
from openpyxl.xml.constants import SHEET_MAIN_NS

from hyperscale.pii_scanner._packages import checked_parts
from hyperscale.pii_scanner._packages import PartScan
from hyperscale.pii_scanner._packages import UnreadablePackage
from hyperscale.pii_scanner._packages import zipped

MAX_ELEMENTS = 2_000_000  # a cell with a value is two
# Elements other than cells and their text: up to seven times as slow to read.
MAX_OTHER_ELEMENTS = 250_000
MAX_ROWS = 1_048_576  # Excel's own limit

MAX_FORMAT_CODE = 255  # Excel's own limit
# Cell formats x the longest format code squared: about a second at the limit.
MAX_FORMAT_WORK = 1_000_000_000
MAX_PRINT_NAME = 1024  # print titles or a print area
MAX_PRINT_NAMES_TOTAL = 128 * 1024  # all of them: each is quadratic by itself
MAX_DEFINED_NAME = 8192  # Excel's own limit for a formula
MAX_PAGE_HEADER = 255  # or footer; Excel's own limit
MAX_RANGES_TEXT = 1024 * 1024  # all the cell ranges rules apply to (sqref)
MAX_DEPTH = 100
MAX_SHEETS = 1000
MAX_SHEET_NAME = 255  # Excel allows 31
# Python hashes integers modulo 2**61 - 1, so larger ones can be chosen to
# collide in the dicts openpyxl keys by them.
MAX_INTEGER = 2**32 - 1

_CELL_ELEMENTS = frozenset({"row", "c", "v", "f", "is", "si", "t"})
_KEYS = ("numFmtId", "localSheetId")
_PRINT_NAMES = ("_xlnm.Print_Titles", "_xlnm.Print_Area")  # prefixes, as openpyxl
_PAGE_HEADERS = frozenset(
    {
        "oddHeader",
        "oddFooter",
        "evenHeader",
        "evenFooter",
        "firstHeader",
        "firstFooter",
    }
)
_NO_RELATIONSHIPS = f'<Relationships xmlns="{PKG_REL_NS}"/>'.encode()


class Cell(NamedTuple):
    sheet: int  # its position in the workbook, from 1, chart sheets included
    title: str
    coordinate: str
    value: object


def read_cells(data: bytes) -> Iterator[Cell]:
    """Every cell with a value, sheet by sheet, formulas as their saved values.
    Raises ``UnreadablePackage``, or whatever openpyxl does for a damaged file."""

    # openpyxl's warnings can hold a cell's value or a name's text, and an app
    # may log them. Put first again each time, in case the app has added
    # filters since; catch_warnings is not safe with threads.
    warnings.filterwarnings("ignore", module=r"openpyxl\.")
    with _open(data) as workbook:
        for position, sheet in enumerate(cast("Any", workbook)._sheets, start=1):
            if not isinstance(sheet, ReadOnlyWorksheet):
                continue  # a chart sheet
            for column, row, value in _cells(sheet):
                coordinate = f"{get_column_letter(column)}{row}"
                yield Cell(position, sheet.title, coordinate, value)


@contextmanager
def _open(data: bytes) -> Generator[openpyxl.Workbook]:
    workbook = openpyxl.load_workbook(
        _checked_copy(data),
        read_only=True,
        data_only=True,
        keep_links=False,  # else a link's part is read for every reference
    )
    try:
        yield workbook
    finally:
        workbook.close()


def _cells(sheet: Any) -> Iterator[tuple[int, int, object]]:
    """(column, row, value) of each cell with a value. ``iter_rows`` uses this
    parser, but drops rows out of order, repeated cells and cells outside the
    size the sheet declares, and pads each row to its last column."""

    workbook = sheet.parent
    with sheet._get_source() as source:
        parser = _Parser(
            source,
            sheet._shared_strings,
            data_only=True,
            epoch=workbook.epoch,
            date_formats=workbook._date_formats,
            timedelta_formats=workbook._timedelta_formats,
        )
        for _, row in parser.parse():
            row.sort(key=_column)
            for cell in row:
                if cell["value"] is None:
                    continue
                if not 0 < cell["row"] <= MAX_ROWS:
                    raise UnreadablePackage("a row Excel does not have")
                yield cell["column"], cell["row"], cell["value"]


class _Parser(WorkSheetParser):
    """Reads a number too large to be a date as the number. openpyxl gives
    "#VALUE!" if its cell is formatted as a date, and an NHS number is one."""

    def parse_cell(self, element: Any) -> dict[str, Any]:
        cell = cast("Any", super()).parse_cell(element)
        if cell["data_type"] == "e" and element.get("t", "n") == "n":
            cell["value"] = element.findtext(VALUE_TAG)
        return cell


def _column(cell: dict[str, Any]) -> int:
    return cell["column"]


def _checked_copy(data: bytes) -> io.BytesIO:
    scan = _WorkbookScan()
    checked = checked_parts(data, scan)
    if ARC_STYLE in checked and checked[ARC_STYLE] is None:
        # openpyxl does without one: dates would be read as numbers.
        raise UnreadablePackage("a damaged stylesheet")
    parts = {name: content for name, content in checked.items() if content is not None}
    if ARC_STYLE in parts:
        parts[ARC_STYLE] = _number_formats_only(parts[ARC_STYLE])
    for sheet in _sheet_parts(zipped(parts)):
        if sheet not in parts:
            # openpyxl passes over it.
            raise UnreadablePackage("a damaged or missing sheet")
        if sheet not in scan.in_main_namespace:
            # openpyxl finds no cells in it.
            raise UnreadablePackage("a sheet in another format")
        # A chart sheet's drawing, charts and pictures are read even when
        # read-only, again for every reference. Nothing here shows them.
        parts[get_rels_path(sheet)] = _NO_RELATIONSHIPS
    return zipped(parts)


class _WorkbookScan(PartScan):
    """Follows what openpyxl accepts, not the schema: it ignores namespaces,
    and takes a field from an attribute or from a child element."""

    def __init__(self) -> None:
        super().__init__(max_elements=MAX_ELEMENTS, max_depth=MAX_DEPTH)
        self.in_main_namespace: set[str] = set()  # parts, by their root element
        self._other_elements = 0
        self._cell_formats = 0
        self._longest_format = 0
        self._print_text = 0
        self._ranges_text = 0
        self._root = ""
        self._leaf = False  # inside an element that may not have children
        self._limit = 0  # of the text being read
        self._length = 0

    def read(self, part: IO[bytes]) -> bytes | None:
        self._root = ""
        self._leaf = False
        content = super().read(part)
        if self._cell_formats * self._longest_format**2 > MAX_FORMAT_WORK:
            raise UnreadablePackage("too many cell formats for their length")
        if self._root.startswith(SHEET_MAIN_NS + "}"):
            self.in_main_namespace.add(part.name)
        return content

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        name = tag.rpartition("}")[2]
        if self._leaf or name in _KEYS:
            raise UnreadablePackage("a field written as an element")
        super().start(tag, attributes)
        self._root = self._root or tag
        if name not in _CELL_ELEMENTS:
            self._other_elements += 1
            if self._other_elements > MAX_OTHER_ELEMENTS:
                raise UnreadablePackage("too many elements")
        for key in _KEYS:
            if key in attributes:
                _check_integer(attributes[key])
        if "sqref" in attributes:
            self._count_ranges(attributes["sqref"])
        if name == "xf":
            self._cell_formats += 1
        elif name == "numFmt":
            length = len(attributes.get("formatCode", ""))
            if length > MAX_FORMAT_CODE:
                raise UnreadablePackage("a long number format")
            self._longest_format = max(self._longest_format, length)
            self._leaf = True
        elif name == "definedName":
            if "attr_text" in attributes or "attr-text" in attributes:
                raise UnreadablePackage("a name's text written as an attribute")
            printed = attributes.get("name", "").startswith(_PRINT_NAMES)
            self._read_text(MAX_PRINT_NAME if printed else MAX_DEFINED_NAME)
        elif name in _PAGE_HEADERS:
            self._read_text(MAX_PAGE_HEADER)
        elif name == "sqref":  # as Excel's extensions write it
            self._leaf = True
            self._parser.CharacterDataHandler = self._count_ranges

    def end(self, tag: str) -> None:
        super().end(tag)
        if self._leaf:
            self._leaf = False
            self._parser.CharacterDataHandler = None

    def _count_ranges(self, text: str) -> None:
        self._ranges_text += len(text)
        if self._ranges_text > MAX_RANGES_TEXT:
            raise UnreadablePackage("too many cell ranges")

    def _read_text(self, limit: int) -> None:
        self._leaf = True
        self._limit = limit
        self._length = 0
        self._parser.CharacterDataHandler = self._text

    def _text(self, text: str) -> None:
        self._length += len(text)
        if self._length > self._limit:
            raise UnreadablePackage("a long name or page header")
        if self._limit == MAX_PRINT_NAME:
            self._print_text += len(text)
            if self._print_text > MAX_PRINT_NAMES_TOTAL:
                raise UnreadablePackage("too much print title and print area text")


def _check_integer(value: str) -> None:
    try:
        number = int(value)  # as openpyxl converts it
    except ValueError:
        return
    if abs(number) > MAX_INTEGER:
        raise UnreadablePackage("a very large integer")


def _number_formats_only(content: bytes) -> bytes:
    """A stylesheet with the same number formats, and the same cell formats in
    the same order, each with nothing but its number format. That is all
    openpyxl needs to tell a date from a number. The rest it hashes, and sizes,
    colours and ids can be chosen so that every hash is the same."""

    formats = cells = None
    for child in ElementTree.fromstring(content):
        # The last one if there are two, as openpyxl takes it.
        if _local_name(child) == "numFmts":
            formats = child
        elif _local_name(child) == "cellXfs":
            cells = child
    root = ElementTree.fromstring(
        f'<styleSheet xmlns="{SHEET_MAIN_NS}"><numFmts/><fonts><font/></fonts>'
        "<fills><fill><patternFill/></fill></fills><borders><border/></borders>"
        "<cellStyleXfs><xf/></cellStyleXfs><cellXfs/><cellStyles>"
        '<cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
    )
    for source, target, tag, keys in (
        (formats, "numFmts", "numFmt", ("numFmtId", "formatCode")),
        (cells, "cellXfs", "xf", ("numFmtId",)),
    ):
        parent = root.find(f"{{{SHEET_MAIN_NS}}}{target}")
        assert parent is not None
        for item in source if source is not None else ():
            if _local_name(item) == tag:
                kept = {key: item.attrib[key] for key in keys if key in item.attrib}
                ElementTree.SubElement(parent, f"{{{SHEET_MAIN_NS}}}{tag}", kept)
    return ElementTree.tostring(root)


def _local_name(element: ElementTree.Element) -> str:
    return element.tag.rpartition("}")[2]


def _sheet_parts(copy: io.BytesIO) -> list[str]:
    """The part of each sheet the workbook lists, as openpyxl finds them. Every
    sheet must have its own: openpyxl reads it again for each that names it."""

    reader = ExcelReader(copy, read_only=True, data_only=True, keep_links=False)
    with reader.archive:
        reader.read_manifest()
        reader.read_workbook()
        sheets = list(reader.parser.find_sheets())
    if len(sheets) > MAX_SHEETS:
        raise UnreadablePackage("too many sheets")
    if any(len(sheet.name) > MAX_SHEET_NAME for sheet, _ in sheets):
        # A chart sheet's title is compared with every other sheet's.
        raise UnreadablePackage("a long sheet name")
    targets = [cast("str", cast("Any", rel).target) for _, rel in sheets]
    if len(set(targets)) != len(targets):
        raise UnreadablePackage("two sheets in one part")
    return targets
