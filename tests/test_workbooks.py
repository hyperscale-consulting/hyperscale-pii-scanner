# pyright: reportPrivateUsage=false
"""extract_text on Excel files: a file made to hold the process is refused
before openpyxl reads it, no text is left out in silence, and ordinary files
still read. A refusal is asserted by load_workbook never being called, not by
timing. The limits and most cases come from the App Studio starter's
workbooks.py."""

import datetime
import io
import logging
import traceback
import warnings
import zipfile
from collections.abc import Callable
from typing import Any
from typing import cast

import openpyxl
import pytest
from openpyxl.chart import BarChart
from openpyxl.chart import Reference
from openpyxl.styles import Font
from openpyxl.styles import NamedStyle
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.worksheet import Worksheet

from hyperscale.pii_scanner.documents import extract_text
from tests.packages import BOOK
from tests.packages import book
from tests.packages import BOOK_RELATIONSHIPS
from tests.packages import BOOK_RELS
from tests.packages import defined_name
from tests.packages import edited
from tests.packages import FIRST
from tests.packages import MAIN
from tests.packages import number_format
from tests.packages import Parts
from tests.packages import relationship
from tests.packages import relationships
from tests.packages import SECOND
from tests.packages import SHEET
from tests.packages import sheet
from tests.packages import STRINGS
from tests.packages import STYLES
from tests.packages import styles
from tests.packages import text_cell
from tests.packages import TYPES
from tests.packages import xlsx
from tests.packages import zipped

IMAGE = "xl/media/image1.png"
PNG = b"\x89PNG\r\n\x1a\n"
TITLES = "_xlnm.Print_Titles"
AREA = "_xlnm.Print_Area"
COLLIDING = 2**61 - 1  # Python gives every multiple of it the same hash
LIMITS = "hyperscale.pii_scanner._workbooks"
PACKAGE_LIMITS = "hyperscale.pii_scanner._packages"


def _read(data: bytes) -> list[tuple[str, str]]:
    """(label, text) of every cell."""

    doc = extract_text(data, kind="xlsx")
    return [(s.label, doc.text[s.start : s.end]) for s in doc.segments]


ORDINARY = [("sheet One, cell A1", "first"), ("sheet Two, cell A1", "second")]

Refused = Callable[[bytes], None]


@pytest.fixture
def refused(monkeypatch: pytest.MonkeyPatch) -> Refused:
    """Asserts that a file is refused without openpyxl reading it."""

    calls: list[int] = []

    def load_workbook(*args: Any, **kwargs: Any) -> None:
        calls.append(1)
        raise AssertionError("load_workbook was called")

    monkeypatch.setattr(openpyxl, "load_workbook", load_workbook)

    def check(data: bytes) -> None:
        with pytest.raises(ValueError, match="could not parse xlsx document"):
            extract_text(data, kind="xlsx")
        assert calls == []

    return check


def _saved(workbook: openpyxl.Workbook) -> bytes:
    out = io.BytesIO()
    workbook.save(out)
    return out.getvalue()


def _new_book() -> tuple[openpyxl.Workbook, Worksheet]:
    workbook = openpyxl.Workbook()
    first = workbook.active
    assert isinstance(first, Worksheet)
    return workbook, first


def test_the_plain_workbook_these_tests_change_reads():
    assert _read(xlsx()) == ORDINARY


# --- text openpyxl matches with slow regular expressions ---

LONG_TITLE = {BOOK: book(defined_name(TITLES, "a" * 2_000))}


def _header(text: str) -> str:
    return f"<headerFooter><oddHeader>{text}</oddHeader></headerFooter>"


@pytest.mark.parametrize(
    "parts",
    [
        pytest.param({STYLES: styles(number_format("[" * 2_000))}, id="number format"),
        pytest.param(LONG_TITLE, id="print title"),
        pytest.param({BOOK: book(defined_name(AREA, "a" * 2_000))}, id="print area"),
        # openpyxl matches a prefix, so this is a print title too.
        pytest.param(
            {BOOK: book(defined_name(f"{TITLES}2", "a" * 1_025))}, id="suffix"
        ),
        pytest.param({SHEET: sheet(after=_header("a" * 2_000))}, id="page header"),
        pytest.param(
            {
                BOOK: book(
                    "".join(defined_name(f"{AREA}{n}", "a" * 1_024) for n in range(200))
                )
            },
            id="many print areas",
        ),
        pytest.param(
            {
                STYLES: styles(
                    number_format("[" * 255), xfs='<xf numFmtId="164"/>' * 20_000
                )
            },
            id="long format on many cell formats",
        ),
    ],
)
def test_text_that_is_slow_to_match_is_refused(parts: Parts, refused: Refused):
    refused(xlsx(parts))


def test_a_renamed_workbook_part_is_checked(refused: Refused):
    """openpyxl finds the workbook by its content type."""

    def moved(data: bytes) -> bytes:
        with zipfile.ZipFile(io.BytesIO(data)) as source:
            parts = {name: source.read(name) for name in source.namelist()}
        parts["xl/x.bin"] = parts.pop(BOOK)
        parts["xl/_rels/x.bin.rels"] = parts.pop(BOOK_RELS)
        parts[TYPES] = parts[TYPES].replace(BOOK.encode(), b"xl/x.bin")
        return zipped(parts)

    refused(moved(xlsx(LONG_TITLE)))


# openpyxl takes a field from an attribute or a child element, whatever the
# schema says, and reads "-" in an attribute's name as "_".
@pytest.mark.parametrize(
    "parts",
    [
        pytest.param(
            {
                STYLES: styles(
                    '<numFmt numFmtId="164"><formatCode>0</formatCode></numFmt>'
                )
            },
            id="format code as an element",
        ),
        pytest.param(
            {STYLES: styles(xfs="<xf><numFmtId>14</numFmtId></xf>")},
            id="numFmtId as an element",
        ),
        pytest.param(
            {
                BOOK: book(
                    f'<definedName localSheetId="0">{"a" * 1_025}'
                    f"<name>{TITLES}</name></definedName>"
                )
            },
            id="name as an element",
        ),
        pytest.param(
            {
                BOOK: book(
                    defined_name(TITLES, "", 'localSheetId="0" attr_text="a!$1:1"')
                )
            },
            id="attr_text",
        ),
        pytest.param(
            {
                BOOK: book(
                    defined_name(TITLES, "", 'localSheetId="0" attr-text="a!$1:1"')
                )
            },
            id="attr-text",
        ),
        pytest.param(
            {BOOK: book(defined_name(TITLES, "a" * 600 + "<!-- -->" + "a" * 600))},
            id="text split by a comment",
        ),
        pytest.param(
            {
                STYLES: styles(number_format("[" * 256))
                .replace("<", "<x:")
                .replace("<x:/", "</x:")
                .replace("xmlns=", "xmlns:x=")
            },
            id="prefixed elements",
        ),
    ],
)
def test_other_spellings_are_refused(parts: Parts, refused: Refused):
    refused(xlsx(parts))


def _title(length: int) -> str:
    """A valid print title of ``length`` characters."""

    return "a" * (length - 5) + "!$1:1"


@pytest.mark.parametrize(
    ("at_limit", "over"),
    [
        pytest.param(
            {STYLES: styles(number_format("0" * 255))},
            {STYLES: styles(number_format("0" * 256))},
            id="number format",
        ),
        pytest.param(
            {BOOK: book(defined_name(TITLES, _title(1_024)))},
            {BOOK: book(defined_name(TITLES, _title(1_025)))},
            id="print title",
        ),
        pytest.param(
            {BOOK: book(defined_name("Rates", "a" * 8_192))},
            {BOOK: book(defined_name("Rates", "a" * 8_193))},
            id="other name",
        ),
        pytest.param(
            {SHEET: sheet(after=_header("&amp;L" + "a" * 253))},
            {SHEET: sheet(after=_header("&amp;L" + "a" * 254))},
            id="page header",
        ),
        pytest.param(
            {SHEET: sheet(after="<b>" * 99 + "</b>" * 99)},
            {SHEET: sheet(after="<b>" * 100 + "</b>" * 100)},
            id="nesting",
        ),
        pytest.param(
            {SHEET: sheet(attributes=f' xmlns:z="{"u" * 255}"')},
            {SHEET: sheet(attributes=f' xmlns:z="{"u" * 256}"')},
            id="namespace",
        ),
    ],
)
def test_limits(at_limit: Parts, over: Parts):
    assert _read(xlsx(at_limit)) == ORDINARY
    with pytest.raises(ValueError, match="could not parse"):
        _read(xlsx(over))


# --- the package ---


@pytest.mark.parametrize("name", [STYLES, IMAGE])
def test_duplicate_parts_are_refused(name: str, refused: Refused):
    out = io.BytesIO(xlsx({name: "<a/>"}))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile's own "Duplicate name"
        with zipfile.ZipFile(out, "a") as archive:
            archive.writestr(name, "<a/>")
    refused(out.getvalue())


def test_a_doctype_in_a_part_openpyxl_needs_is_refused(refused: Refused):
    refused(xlsx({STYLES: '<!DOCTYPE a [<!ENTITY b "c">]>' + styles()}))


def test_a_drawing_with_a_doctype_is_left_out(monkeypatch: pytest.MonkeyPatch):
    """Illustrator writes one in every SVG file."""

    data = xlsx({"xl/media/image1.svg": '<!DOCTYPE svg [<!ENTITY b "c">]><svg/>'})
    assert "xl/media/image1.svg" not in _given_to_openpyxl(data, monkeypatch)


@pytest.mark.parametrize(
    ("limit", "value", "parts"),
    [
        pytest.param(
            f"{LIMITS}.MAX_ELEMENTS",
            1_000,
            {SHEET: sheet("<row>" + "<c/>" * 1_000 + "</row>")},
            id="cells",
        ),
        # Slower for openpyxl to read than cells are.
        pytest.param(
            f"{LIMITS}.MAX_OTHER_ELEMENTS",
            1_000,
            {STYLES: styles(xfs="<xf/>" * 1_000)},
            id="other markup",
        ),
        pytest.param(
            f"{PACKAGE_LIMITS}.MAX_XML_BYTES",
            10_000,
            {"xl/a.xml": f"<a>{'x' * 10_000}</a>"},
            id="unpacked XML",
        ),
        pytest.param(
            f"{PACKAGE_LIMITS}.MAX_PARTS",
            20,
            {f"xl/{n}.bin": b"" for n in range(20)},
            id="parts",
        ),
    ],
)
def test_the_size_of_the_package_is_limited(
    limit: str,
    value: int,
    parts: Parts,
    refused: Refused,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(limit, value)
    refused(xlsx(parts))


def test_pictures_do_not_count_towards_the_xml_limit(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(f"{PACKAGE_LIMITS}.MAX_XML_BYTES", 10_000)
    assert _read(xlsx({IMAGE: PNG + b"\0" * 1_000_000})) == ORDINARY


def _validation(ranges: str) -> str:
    return f'<dataValidation sqref="{ranges}"/>'


@pytest.mark.parametrize(
    "validations",
    [
        pytest.param(_validation("A1 " * 400_000), id="one attribute"),
        pytest.param(_validation("A1 " * 4_000) * 100, id="many attributes"),
        pytest.param(
            f"<dataValidation><sqref>{'A1 ' * 400_000}</sqref></dataValidation>",
            id="an element",
        ),
    ],
)
def test_the_number_of_ranges_is_limited(validations: str, refused: Refused):
    """openpyxl makes an object of each range, though nothing here reads them."""

    after = f"<dataValidations>{validations}</dataValidations>"
    refused(xlsx({SHEET: sheet(after=after)}))


# --- steps repeated for every reference ---


@pytest.mark.parametrize(
    "parts",
    [
        pytest.param({BOOK: book(sheets=FIRST * 2)}, id="same relationship"),
        pytest.param(
            {
                BOOK_RELS: relationships(BOOK_RELATIONSHIPS).replace(
                    "worksheets/sheet2.xml", "./worksheets/../worksheets/sheet1.xml"
                )
            },
            id="two relationships",
        ),
        pytest.param(
            {
                BOOK: book(
                    sheets=FIRST + '<other name="B" sheetId="2"><id>rId1</id></other>'
                )
            },
            id="id as an element",
        ),
        pytest.param(
            {
                BOOK: book(
                    sheets="".join(
                        f'<sheet name="{n}" sheetId="{n}" r:id="r{n}"/>'
                        for n in range(1_001)
                    )
                ),
                BOOK_RELS: relationships(
                    "".join(
                        relationship(f"r{n}", "worksheet", f"s{n}.xml")
                        for n in range(1_001)
                    )
                ),
                **{f"xl/s{n}.xml": f'<a xmlns="{MAIN}"/>' for n in range(1_001)},
            },
            id="more than 1,000 sheets",
        ),
        # A chart sheet's title is compared with every other sheet's.
        pytest.param(
            {BOOK: book(sheets=FIRST.replace("One", "n" * 256))}, id="long name"
        ),
    ],
)
def test_sheets_that_repeat_work_are_refused(parts: Parts, refused: Refused):
    refused(xlsx(parts))


@pytest.mark.parametrize(
    "parts",
    [
        pytest.param({STYLES: styles(number_format("0", COLLIDING))}, id="numFmtId"),
        pytest.param(
            {BOOK: book(defined_name("a", "1", f'localSheetId="{COLLIDING}"'))},
            id="localSheetId",
        ),
        pytest.param(
            {BOOK: book(defined_name("a", "1", f'localSheetId=" {COLLIDING}"'))},
            id="with a space",
        ),
    ],
)
def test_integers_that_can_collide_are_refused(parts: Parts, refused: Refused):
    refused(xlsx(parts))


def _given_to_openpyxl(data: bytes, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The parts openpyxl is given to read, by name."""

    given: dict[str, str] = {}
    real = openpyxl.load_workbook

    def load_workbook(file: io.BytesIO, **kwargs: Any) -> Any:
        with zipfile.ZipFile(io.BytesIO(file.getvalue())) as archive:
            for name in archive.namelist():
                given[name] = archive.read(name).decode()
        return real(file, **kwargs)

    monkeypatch.setattr(openpyxl, "load_workbook", load_workbook)
    _read(data)
    return given


@pytest.mark.parametrize(
    "stylesheet",
    [
        pytest.param(
            styles(fonts=f'<font><charset val="{COLLIDING}"/></font>'), id="charset"
        ),
        # A size can be chosen to collide with small integers beside it.
        pytest.param(styles(fonts='<font><sz val="1.5e40"/></font>'), id="size"),
        pytest.param(styles(xfs=f'<xf xfId="{COLLIDING}"/>'), id="xfId"),
        pytest.param(styles(xfs='<xf><alignment indent="77"/></xf>'), id="alignment"),
        pytest.param(
            styles(cell_styles='<cellStyle name="Mine" xfId="0"/>' * 2),
            id="named styles",
        ),
    ],
)
def test_openpyxl_is_given_only_the_number_formats_of_a_stylesheet(
    stylesheet: str, monkeypatch: pytest.MonkeyPatch
):
    """Everything else in one is hashed, and its numbers can be chosen so that
    every hash is the same; or is looked up once per named style."""

    given = _given_to_openpyxl(xlsx({STYLES: stylesheet}), monkeypatch)[STYLES]

    for text in (str(COLLIDING), "1.5e40", "77", "Mine"):
        assert text not in given


def _with_chart_sheet() -> bytes:
    workbook, first = _new_book()
    first.append(["Item", "Units"])
    first.append(["Box", 3])
    chart = BarChart()
    cast("Any", chart).add_data(Reference(first, min_col=2, min_row=1, max_row=2))
    cast("Any", workbook.create_chartsheet("Chart", 0)).add_chart(chart)
    return _saved(workbook)


def test_openpyxl_is_not_given_what_a_chart_sheet_shows(
    monkeypatch: pytest.MonkeyPatch,
):
    """It would read a chart again each time the drawing names it."""

    given = _given_to_openpyxl(_with_chart_sheet(), monkeypatch)

    assert "drawing" not in given["xl/chartsheets/_rels/sheet1.xml.rels"]


def test_external_links_are_not_read():
    """openpyxl would read a link's part again for every reference to it, and
    raise for this one."""

    link = '<externalReferences><externalReference r:id="gone"/></externalReferences>'
    assert _read(xlsx({BOOK: book(extra=link)})) == ORDINARY


# --- no text is left out in silence ---


@pytest.mark.parametrize("body", ["<worksheet><sheetData>", "not XML", ""])
@pytest.mark.parametrize("part", [SHEET, STYLES])
def test_a_damaged_sheet_or_stylesheet_is_refused(
    part: str, body: str, refused: Refused
):
    refused(xlsx({part: body}))


def test_a_sheet_whose_part_is_not_in_the_file_is_refused(refused: Refused):
    """openpyxl passes over it."""

    rels = relationships(BOOK_RELATIONSHIPS).replace("sheet1.xml", "gone.xml")
    refused(xlsx({BOOK_RELS: rels}))


def test_a_sheet_in_another_namespace_is_refused(refused: Refused):
    """Excel's "Strict Open XML" format, whose cells openpyxl does not see."""

    strict = "http://purl.oclc.org/ooxml/spreadsheetml/main"
    refused(xlsx({SHEET: sheet().replace(MAIN, strict)}))


def test_cells_outside_a_forged_dimension_are_read():
    hidden = sheet(
        f"<row><c/>{text_cell('hidden')}</row>", before='<dimension ref="A1:A1"/>'
    )
    assert _read(xlsx({SHEET: hidden}))[1] == ("sheet One, cell B2", "hidden")


def test_a_forged_dimension_adds_nothing():
    forged = sheet(before='<dimension ref="A1:XFD1048576"/>')
    assert _read(xlsx({SHEET: forged})) == ORDINARY


def test_rows_and_cells_out_of_order_or_repeated_are_read():
    """openpyxl's iter_rows drops a row whose number is not above the last one,
    and all but the last of the cells with one coordinate."""

    rows = (
        f'<row r="5">{text_cell("a", 'r="B5"')}{text_cell("b", 'r="A5"')}'
        f"{text_cell('c', 'r="A5"')}</row>"
        f'<row r="3">{text_cell("d", 'r="A3"')}</row>'
    )
    assert _read(xlsx({SHEET: sheet(rows)}))[1:-1] == [
        ("sheet One, cell A5", "b"),
        ("sheet One, cell A5", "c"),
        ("sheet One, cell B5", "a"),
        ("sheet One, cell A3", "d"),
    ]


def test_a_row_number_past_the_last_row_of_excel_is_refused():
    last = f'<row r="1048576">{text_cell("last")}</row>'
    assert _read(xlsx({SHEET: sheet(last)}))[1][0] == "sheet One, cell A1048576"
    past = last.replace("1048576", "1048577")
    with pytest.raises(ValueError, match="could not parse"):
        _read(xlsx({SHEET: sheet(past)}))


# --- limits across the workbook ---


def _shared(text: str, cells: int) -> Parts:
    """Two sheets, each with ``cells`` cells holding one shared string."""

    shared = "<row>" + '<c t="s"><v>0</v></c>' * cells + "</row>"
    string = f'<si><t xml:space="preserve">{text}</t></si>'
    return {
        STRINGS: f'<sst xmlns="{MAIN}">{string}</sst>',
        SHEET: sheet(shared),
        "xl/worksheets/sheet2.xml": sheet(shared),
    }


@pytest.mark.parametrize("text", ["x" * 100, " " * 100])
def test_the_text_read_is_limited_across_the_workbook(
    text: str, monkeypatch: pytest.MonkeyPatch
):
    """One long shared string can stand in any number of cells, on any number
    of sheets."""

    data = xlsx(_shared(text, 50))
    total = 2 * (50 * 100 + len("first"))
    monkeypatch.setattr("hyperscale.pii_scanner.documents.MAX_TEXT", total)
    extract_text(data, kind="xlsx")
    monkeypatch.setattr("hyperscale.pii_scanner.documents.MAX_TEXT", total - 1)
    with pytest.raises(ValueError, match="text"):
        extract_text(data, kind="xlsx")


def test_the_number_of_cells_read_is_limited_across_the_workbook(
    monkeypatch: pytest.MonkeyPatch,
):
    data = xlsx(_shared("x", 50))
    monkeypatch.setattr("hyperscale.pii_scanner.documents.MAX_SEGMENTS", 102)
    extract_text(data, kind="xlsx")
    monkeypatch.setattr("hyperscale.pii_scanner.documents.MAX_SEGMENTS", 101)
    with pytest.raises(ValueError, match="cells"):
        extract_text(data, kind="xlsx")


# --- text from the file stays out of messages and logs ---


@pytest.mark.parametrize(
    "parts",
    [
        pytest.param({SHEET: sheet("<row><c><v>JANE</v></c></row>")}, id="number"),
        pytest.param(
            {SHEET: sheet('<row><c t="d"><v>JANE</v></c></row>')}, id="ISO date"
        ),
        pytest.param({BOOK: book(defined_name(TITLES, "JANE"))}, id="print title"),
        pytest.param(
            {BOOK: book(sheets='<sheet name="A" sheetId="1" r:id="JANE"/>')},
            id="relationship",
        ),
        pytest.param({SHEET: "<JANE>"}, id="XML"),
    ],
)
def test_an_error_holds_no_text_from_the_file(parts: Parts):
    with pytest.raises(ValueError, match="could not parse xlsx") as caught:
        extract_text(xlsx(parts), kind="xlsx")
    assert "JANE" not in "".join(traceback.format_exception(caught.value))


def test_warnings_do_not_reach_the_logs(caplog: pytest.LogCaptureFixture):
    """openpyxl's warning for a date out of range holds the cell's value."""

    dates = styles(xfs='<xf numFmtId="0"/><xf numFmtId="14"/>')
    data = xlsx(
        {
            STYLES: dates,
            SHEET: sheet('<row><c r="A2" s="1"><v>9434765919</v></c></row>'),
            BOOK: book(defined_name(AREA, "JANE!A1:B")),
        }
    )
    logging.captureWarnings(True)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("always")
            assert _read(data)[1] == ("sheet One, cell A2", "9434765919")
    finally:
        logging.captureWarnings(False)
    assert caplog.records == []


# --- ordinary workbooks still read ---


def test_labels_with_blank_rows_blank_leading_cells_and_several_sheets():
    workbook, first = _new_book()
    first.title = "Q1 'Data', cell & more"
    first["C4"] = "Jane Smith"
    first["AB4"] = "Leeds"
    first["B9"] = 42
    workbook.create_sheet("Empty")
    workbook.create_sheet("Notes")["D2"] = "Harrogate"
    title = "sheet Q1 'Data', cell & more"
    assert _read(_saved(workbook)) == [
        (f"{title}, cell C4", "Jane Smith"),
        (f"{title}, cell AB4", "Leeds"),
        (f"{title}, cell B9", "42"),
        ("sheet Notes, cell D2", "Harrogate"),
    ]


def test_labels_when_rows_and_cells_carry_no_coordinates():
    rows = f"<row/><row><c/>{text_cell('x')}</row>"
    assert _read(xlsx({SHEET: sheet(rows)}))[1] == ("sheet One, cell B3", "x")


def test_dates_and_formats_read():
    workbook, first = _new_book()
    day = datetime.datetime(2026, 12, 22)
    codes = (
        "dd/mm/yyyy",
        "[$-F800]dddd, mmmm dd, yyyy",
        '_-[$£-809]* #,##0.00_-;[Red]-[$£-809]* #,##0.00_-;_-"-"??_-;_-@_-',
        '[>=1000]#,##0.0," t";0.00" kg"',
        "[h]:mm",
    )
    first.append([day, day, 12.5, 1000, datetime.timedelta(hours=30)])
    for one, code in zip(first[1], codes, strict=True):
        one.number_format = code
        one.font = Font(bold=True)
    workbook.add_named_style(NamedStyle(name="Heading X", font=Font(italic=True)))
    first["A2"] = "Total"
    first["A2"].style = "Heading X"

    assert [text for _, text in _read(_saved(workbook))] == [
        "2026-12-22 00:00:00",
        "2026-12-22 00:00:00",
        "12.5",
        "1000",
        "1 day, 6:00:00",
        "Total",
    ]


def test_named_ranges_print_titles_and_filters_read():
    workbook, first = _new_book()
    first.append(["Item", "Units"])
    first.print_title_rows = "1:1"
    first.print_title_cols = "A:B"
    first.print_area = "A1:P20"
    assert first.oddHeader is not None
    first.oddHeader.center.text = "Packaging &P of &N"
    first.auto_filter.ref = "A1:B2"
    first.merge_cells("C1:D2")
    workbook.defined_names["Rates"] = DefinedName("Rates", attr_text="Notes!$A$1:$A$9")
    workbook.create_sheet("Notes").append(["Anything"])
    assert _read(_saved(workbook)) == [
        ("sheet Sheet, cell A1", "Item"),
        ("sheet Sheet, cell B1", "Units"),
        ("sheet Notes, cell A1", "Anything"),
    ]


def test_ranges_written_as_elements_read():
    """Excel's own extensions write them so."""

    extension = '<extLst><ext uri="x"><x><sqref>A1:B2 C3</sqref></x></ext></extLst>'
    assert _read(xlsx({SHEET: sheet(after=extension)})) == ORDINARY


def test_a_picture_and_parts_that_are_not_xml_are_ignored():
    drawing = relationship("rId1", "drawing", "../drawings/drawing1.xml")
    parts = {
        SHEET: sheet(after='<drawing xmlns:r="x" r:id="rId1"/>'),
        "xl/worksheets/_rels/sheet1.xml.rels": relationships(drawing),
        "xl/drawings/drawing1.xml": "<wsDr/>",
        IMAGE: PNG,
        "xl/a.vml": "<xml><br></xml>",
    }
    assert _read(xlsx(parts)) == ORDINARY


def test_the_worksheet_beside_a_chart_sheet_reads():
    data = _with_chart_sheet()
    cells = [
        ("sheet Sheet, cell A1", "Item"),
        ("sheet Sheet, cell B1", "Units"),
        ("sheet Sheet, cell A2", "Box"),
        ("sheet Sheet, cell B2", "3"),
    ]
    assert _read(data) == cells
    showing_a_picture = edited(
        data,
        "xl/drawings/_rels/drawing1.xml.rels",
        lambda xml: xml.replace("charts/chart1.xml", "media/image1.png").replace(
            "/chart", "/image"
        ),
    )
    assert _read(showing_a_picture) == cells


# --- which sheet a segment is from ---


def test_a_segment_carries_the_position_of_its_sheet():
    """Titles can repeat and are free text, so a label cannot be turned back
    into a sheet. Chart sheets count, as they do in Excel's tabs."""

    doc = extract_text(_with_chart_sheet(), kind="xlsx")
    assert {s.sheet for s in doc.segments} == {2}
    same_title = xlsx({BOOK: book(sheets=FIRST + SECOND.replace("Two", "One"))})
    doc = extract_text(same_title, kind="xlsx")
    assert [s.sheet for s in doc.segments] == [1, 2]
    found = doc.segment_at(doc.text.index("second"))
    assert (found.sheet, found.cell) == (2, "A1")


@pytest.mark.parametrize("format_", ["dd/mm/yyyy", "[h]:mm"])
@pytest.mark.parametrize("number", ["9434765919", "-9434765919"])
def test_a_number_that_cannot_be_a_date_is_read_as_the_number(
    format_: str, number: str
):
    """openpyxl gives "#VALUE!" for one in a cell formatted as a date."""

    data = xlsx(
        {
            STYLES: styles(
                number_format(format_), xfs='<xf numFmtId="0"/><xf numFmtId="164"/>'
            ),
            SHEET: sheet(
                f'<row><c s="1"><v>{number}</v></c><c s="1"><v>45000</v></c>'
                '<c t="e"><v>#VALUE!</v></c></row>'
            ),
        }
    )
    values = [text for _, text in _read(data)]
    assert values[1] == number
    assert values[2] in ("2023-03-15 00:00:00", "45000 days, 0:00:00")
    assert values[3] == "#VALUE!"


# --- upgrading ---


def test_openpyxl_is_the_version_the_limits_were_written_for():
    """The limits follow openpyxl's internals. Read the code _workbooks.py names
    again, and time the largest files the limits let through, before changing
    this and the pin in pyproject.toml."""

    assert openpyxl.__version__ == "3.1.5"
