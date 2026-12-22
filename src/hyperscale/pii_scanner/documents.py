"""Optional text extraction from Word, Excel and PDF files with a location map.

Install with ``hyperscale-pii-scanner[documents]``. Every file is treated as
untrusted input. Word and Excel files are checked before python-docx or openpyxl
sees them, and those get a copy holding only the parts that passed: see
``_packages`` and ``_workbooks``. The work of a PDF is added up as it is read:
see ``_pdfs``. A PDF is read from its text layer only: a page
with no text (a scan, say) is reported in ``pages_without_text``, never guessed
at. Error messages never hold text from the file.
"""

from __future__ import annotations

import bisect
import io
import os
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast
from typing import Final
from typing import Literal

# openpyxl uses lxml with its own entity-safe parser when lxml is present
# (python-docx installs it) and defusedxml for streaming parses when installed.
try:
    import docx
    import pypdf

    from hyperscale.pii_scanner import _pdfs
    from hyperscale.pii_scanner import _workbooks
except ImportError as exc:  # pragma: no cover - exercised only without the extra
    raise ImportError(
        "hyperscale.pii_scanner.documents needs the 'documents' extra: "
        "uv add 'hyperscale-pii-scanner[documents]'"
    ) from exc

from docx.opc.part import Part
from docx.opc.part import XmlPart
from docx.oxml.document import CT_Document
from docx.oxml.section import CT_SectPr
from docx.oxml.xmlchemy import BaseOxmlElement
from lxml import etree

from hyperscale.pii_scanner._packages import checked_parts
from hyperscale.pii_scanner._packages import PartScan
from hyperscale.pii_scanner._packages import UnreadablePackage
from hyperscale.pii_scanner._packages import zipped

MAX_BYTES = 50 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
# Read from the whole file, blank text included: one shared string can stand in
# any number of cells, and one header in any number of sections. The scanner's
# language model takes at most 1,000,000 characters at a time.
MAX_TEXT = 16 * 1024 * 1024
MAX_SEGMENTS = 1_000_000
MAX_WORD_ELEMENTS = 2_000_000
MAX_WORD_DEPTH = 256
MAX_PDF_PAGES = 1000
# Over the whole PDF, in bytes of content, counted for every page that uses it.
# Fonts, forms and strings count for more: see _pdfs.
MAX_PDF_WORK = 32 * 1024 * 1024
SEPARATOR = "\n"

Kind = Literal["docx", "xlsx", "pdf"]
_KINDS = ("docx", "xlsx", "pdf")


@dataclass(frozen=True, slots=True)
class Segment:
    start: int
    end: int
    label: str
    # Excel only: the sheet's position in the workbook, from 1 (chart sheets
    # count), and the cell's coordinate. A label holds the sheet's title, which
    # is free text from the file and need not be unique.
    sheet: int | None = None
    cell: str | None = None


@dataclass(frozen=True, slots=True)
class ExtractedText:
    text: str
    segments: tuple[Segment, ...]
    # 1-based numbers of PDF pages with no extractable text; always empty for
    # Word and Excel.
    pages_without_text: tuple[int, ...] = ()

    def locate(self, offset: int) -> str:
        """Label of the segment containing ``offset``.

        A separator offset maps to the preceding segment.
        """
        return self.segment_at(offset).label

    def segment_at(self, offset: int) -> Segment:
        """The segment containing ``offset``, as ``locate`` finds it."""
        if offset < 0 or offset > len(self.text) or not self.segments:
            raise ValueError(f"offset {offset} is outside the extracted text")
        index = bisect.bisect_right(self.segments, offset, key=_start) - 1
        if index < 0:
            raise ValueError(f"offset {offset} precedes the first segment")
        return self.segments[index]


def _start(segment: Segment) -> int:
    return segment.start


def _read_source(source: str | os.PathLike[str] | bytes) -> bytes:
    if isinstance(source, bytes):
        data = source
    else:
        path = os.fspath(source)
        if os.path.getsize(path) > MAX_BYTES:
            raise ValueError(f"file is larger than {MAX_BYTES} bytes")
        with open(path, "rb") as handle:
            data = handle.read()
    if len(data) > MAX_BYTES:
        raise ValueError(f"file is larger than {MAX_BYTES} bytes")
    return data


def _check_zip(data: bytes) -> None:
    buffer = io.BytesIO(data)
    if not zipfile.is_zipfile(buffer):
        raise UnreadablePackage("not a zip container (expected .docx or .xlsx)")
    with zipfile.ZipFile(buffer) as zf:
        declared = sum(info.file_size for info in zf.infolist())
    if declared > MAX_UNCOMPRESSED_BYTES:
        raise UnreadablePackage(
            f"declared uncompressed size {declared} exceeds "
            f"{MAX_UNCOMPRESSED_BYTES} bytes"
        )


class _Builder:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.segments: list[Segment] = []
        self.length = 0
        self.read = 0

    def add(
        self, text: str, label: str, sheet: int | None = None, cell: str | None = None
    ) -> None:
        self.read += len(text)
        if self.read > MAX_TEXT:
            raise UnreadablePackage("too much text")
        text = text.strip()
        if not text:
            return
        if len(self.segments) >= MAX_SEGMENTS:
            raise UnreadablePackage("too many cells or paragraphs with text")
        if self.parts:
            self.length += len(SEPARATOR)
        start = self.length
        self.parts.append(text)
        self.length += len(text)
        self.segments.append(Segment(start, self.length, label, sheet, cell))

    def build(self, pages_without_text: tuple[int, ...] = ()) -> ExtractedText:
        return ExtractedText(
            SEPARATOR.join(self.parts), tuple(self.segments), pages_without_text
        )


_W: Final = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_P: Final = _W + "p"
_R: Final = _W + "r"
_TABLE: Final = _W + "tbl"
_ROW: Final = _W + "tr"
_CELL: Final = _W + "tc"
_REL_ID: Final = (
    "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
)
# What can stand between a paragraph and its runs. Not w:del or w:moveFrom, whose
# text is no longer there.
_AROUND_RUNS: Final = tuple(
    _W + name
    for name in (
        "bdo",
        "customXml",
        "dir",
        "fldSimple",
        "hyperlink",
        "ins",
        "moveTo",
        "sdt",
        "sdtContent",
        "smartTag",
    )
)
# What python-docx takes as the text of a run. str() of each is its text.
_RUN_TEXT: Final = tuple(
    _W + name for name in ("br", "cr", "noBreakHyphen", "ptab", "t", "tab")
)


@dataclass(slots=True, eq=False)
class _Table:
    number: int = 0  # given when the first paragraph in it is found
    rows: int = 0


@dataclass(slots=True, eq=False)
class _Row:
    table: _Table | None
    number: int
    cells: int = 0


@dataclass(slots=True, eq=False)
class _Cell:
    row: _Row | None
    number: int


def _paragraph_text(p: etree._Element) -> str:  # pyright: ignore[reportPrivateUsage]
    """The text of a paragraph as it reads with tracked changes accepted.
    python-docx's ``Paragraph.text`` leaves out everything in ``_AROUND_RUNS``
    but hyperlinks, and takes time that grows with the square of the runs."""

    parts: list[str] = []
    open_ = [p.iterchildren(_R, *_AROUND_RUNS)]
    while open_:
        child = next(open_[-1], None)
        if child is None:
            open_.pop()
        elif child.tag == _R:
            parts.extend(str(item) for item in child.iterchildren(*_RUN_TEXT))
        else:
            open_.append(child.iterchildren(_R, *_AROUND_RUNS))
    return "".join(parts)


def _walk_wordml(root: BaseOxmlElement) -> Iterator[tuple[str, str | None]]:
    """The text of every paragraph under ``root`` in document order, and the
    label of the table cell it is in, or None outside tables.

    Walking the XML (rather than python-docx's block iterators) reaches
    paragraphs, rows and cells inside content controls, and nested tables. A
    paragraph is labelled by its innermost cell; merged cells appear once
    because the walk follows the XML, not the grid.

    One pass, which numbers each row and cell as it opens: the file chooses how
    many there are, so nothing here may search for one.
    """
    tables: list[_Table] = []  # open around the current element, as are these
    rows: list[_Row] = []
    cells: list[_Cell] = []
    numbered = 0
    walk = etree.iterwalk(root, events=("start", "end"), tag=(_P, _TABLE, _ROW, _CELL))
    for event, element in walk:
        tag = element.tag
        if event == "end":
            if tag == _TABLE:
                tables.pop()
            elif tag == _ROW:
                rows.pop()
            elif tag == _CELL:
                cells.pop()
        elif tag == _TABLE:
            tables.append(_Table())
        elif tag == _ROW:
            table = tables[-1] if tables else None
            if table is not None:
                table.rows += 1
            rows.append(_Row(table, table.rows if table is not None else 0))
        elif tag == _CELL:
            row = rows[-1] if rows else None
            if row is not None:
                row.cells += 1
            cells.append(_Cell(row, row.cells if row is not None else 0))
        else:
            label = None
            cell = cells[-1] if cells else None
            if cell is not None and cell.row is not None and cell.row.table is not None:
                table = cell.row.table
                if not table.number:
                    numbered += 1
                    table.number = numbered
                label = (
                    f"table {table.number}, row {cell.row.number}, cell {cell.number}"
                )
            yield _paragraph_text(element), label


def _sections(body: BaseOxmlElement) -> Iterator[CT_SectPr]:
    """The properties of each section, where python-docx looks for them."""

    for child in body.iterchildren(_P, _W + "sectPr"):
        if child.tag == _P:
            for properties in child.iterchildren(_W + "pPr"):
                for section in properties.iterchildren(_W + "sectPr"):
                    yield cast("CT_SectPr", section)
        else:
            yield cast("CT_SectPr", child)


def _headers_and_footers(
    section: CT_SectPr, *, even: bool
) -> Iterator[tuple[str, str]]:
    """(name, relationship id) of each header and footer this section defines.
    One it does not define repeats the previous section's."""

    defined: dict[tuple[str, str | None], str] = {}
    for kind in ("header", "footer"):
        for reference in section.iterchildren(f"{_W}{kind}Reference"):
            # The first, if there are two of one type.
            defined.setdefault(
                (kind, reference.get(_W + "type")), reference.get(_REL_ID, "")
            )
    types = [("default", "")]
    if section.titlePg_val:
        types.append(("first", "first-page "))
    if even:
        types.append(("even", "even-page "))
    for type_, prefix in types:
        for kind in ("header", "footer"):
            if (kind, type_) in defined:
                yield prefix + kind, defined[kind, type_]


def _extract_docx(data: bytes) -> ExtractedText:
    scan = PartScan(max_elements=MAX_WORD_ELEMENTS, max_depth=MAX_WORD_DEPTH)
    # A part that is not XML is emptied, not left out: python-docx reads every
    # part a relationship names, and nothing here needs a picture.
    parts = {name: part or b"" for name, part in checked_parts(data, scan).items()}
    document = docx.Document(zipped(parts))
    body = cast("CT_Document", document.element).body
    builder = _Builder()

    number = 0
    for text, cell in _walk_wordml(body):
        if cell is None:
            number += 1
        builder.add(text, cell or f"paragraph {number}")

    even = document.settings.odd_and_even_pages_header_footer
    # Sections can share a part, under one relationship or several, so each part
    # is walked once.
    walked: dict[Part, list[tuple[str, str | None]]] = {}
    for section_number, section in enumerate(_sections(body), start=1):
        for name, rel_id in _headers_and_footers(section, even=even):
            part = document.part.related_parts[rel_id]
            if part not in walked:
                walked[part] = [
                    (text, cell)
                    for text, cell in _walk_wordml(cast("XmlPart", part).element)
                    if text.strip()
                ]
            label = f"{name} {section_number}"
            for text, cell in walked[part]:
                builder.add(text, label if cell is None else f"{label}, {cell}")
    return builder.build()


def _extract_xlsx(data: bytes) -> ExtractedText:
    builder = _Builder()
    for sheet, title, cell, value in _workbooks.read_cells(data):
        builder.add(str(value), f"sheet {title}, cell {cell}", sheet, cell)
    return builder.build()


def _open_pdf(data: bytes) -> pypdf.PdfReader:
    if not data.startswith(b"%PDF-"):
        raise ValueError("file is not a PDF")
    _pdfs.silence_log()
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        locked = reader.is_encrypted and not reader.decrypt("")
        count = 0 if locked else len(reader.pages)
    except Exception as exc:
        raise _unreadable("pdf", exc) from None
    if locked:
        raise ValueError("encrypted PDF: it needs a password to open")
    if count > MAX_PDF_PAGES:
        raise ValueError(f"PDF has {count} pages; at most {MAX_PDF_PAGES} are read")
    return reader


def _extract_pdf(reader: pypdf.PdfReader) -> ExtractedText:
    builder = _Builder()
    without_text: list[int] = []
    for number, text in enumerate(_pdfs.page_texts(reader, MAX_PDF_WORK), start=1):
        # A page with no letter or digit (blank, dots, control characters from
        # an unmapped font) has nothing readable: a scan, as far as we know.
        if not any(c.isalnum() for c in text):
            without_text.append(number)
            continue
        builder.add(text, f"page {number}")
    return builder.build(tuple(without_text))


def _unreadable(kind: Kind, exc: Exception) -> ValueError:
    """The error to raise for ``exc``, from None: the parsers put text from the
    file in their messages, and a traceback in a log would show it."""

    reason = str(exc) if isinstance(exc, UnreadablePackage) else type(exc).__name__
    return ValueError(f"could not parse {kind} document: {reason}")


def extract_text(source: str | os.PathLike[str] | bytes, kind: Kind) -> ExtractedText:
    """Extract plain text and a location map from a .docx, .xlsx or .pdf file."""
    if kind not in _KINDS:
        raise ValueError(f"unsupported kind {kind!r}; expected 'docx', 'xlsx' or 'pdf'")
    data = _read_source(source)
    if kind == "pdf":
        reader = _open_pdf(data)
        try:
            return _extract_pdf(reader)
        except Exception as exc:
            raise _unreadable("pdf", exc) from None
    try:
        _check_zip(data)
        return _extract_docx(data) if kind == "docx" else _extract_xlsx(data)
    except Exception as exc:
        raise _unreadable(kind, exc) from None
