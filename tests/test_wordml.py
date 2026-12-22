"""extract_text on Word files: the work grows no faster than the file, a file
made to hold the process is refused before python-docx reads it, and labels
stay as they were. Work is counted, not timed."""

import io
import traceback
from collections.abc import Callable
from typing import Any

import docx
import pytest
from docx.oxml.xmlchemy import BaseOxmlElement
from docx.parts.document import DocumentPart

from hyperscale.pii_scanner.documents import extract_text
from tests import packages
from tests.packages import control
from tests.packages import header_reference
from tests.packages import paragraph
from tests.packages import row
from tests.packages import section
from tests.packages import table

LIMITS = "hyperscale.pii_scanner.documents"
PACKAGE_LIMITS = "hyperscale.pii_scanner._packages"


def _read(data: bytes) -> list[tuple[str, str]]:
    doc = extract_text(data, kind="docx")
    return [(s.label, doc.text[s.start : s.end]) for s in doc.segments]


# --- the work grows no faster than the file ---


def _elements_visited(data: bytes, monkeypatch: pytest.MonkeyPatch) -> int:
    """How many times an element was handed from lxml to Python: lxml calls
    ``_init`` on each. A list of a table's rows is one for each row."""

    visited = 0

    def count(self: BaseOxmlElement) -> None:
        nonlocal visited
        visited += 1

    with monkeypatch.context() as patch:
        patch.setattr(BaseOxmlElement, "_init", count, raising=False)
        extract_text(data, kind="docx")
    return visited


def _nested(depth: int) -> str:
    body = paragraph()
    for _ in range(depth):
        body = table(row(body + paragraph()))
    return body


SHAPES: dict[str, Callable[[int], bytes]] = {
    "rows": lambda n: packages.docx(table(row(paragraph()) * n)),
    "cells": lambda n: packages.docx(table(row(*[paragraph()] * n))),
    "tables": lambda n: packages.docx(table(row(paragraph())) * n),
    "paragraphs in a cell": lambda n: packages.docx(table(row(paragraph() * n))),
    "nested tables": lambda n: packages.docx(_nested(n // 8)),
    "deep nesting": lambda n: packages.docx(
        "<w:hyperlink>" * (n // 4) + paragraph() * n + "</w:hyperlink>" * (n // 4)
    ),
    "runs in content controls": lambda n: packages.docx(
        f"<w:p>{control('<w:r><w:t>x</w:t></w:r>') * n}</w:p>"
    ),
    "nested content controls": lambda n: packages.docx(
        "<w:p>" + "<w:smartTag>" * (n // 4) + "</w:smartTag>" * (n // 4) + "</w:p>"
    ),
    "sections": lambda n: packages.docx(section() * n),
    "sections sharing a header": lambda n: packages.docx(
        section(header_reference("h1")) * n, headers={"h1": paragraph("") * n}
    ),
    "relationships sharing a header": lambda n: packages.docx(
        "".join(section(header_reference(f"r{i}")) for i in range(n)),
        headers={"h1": paragraph("") * n},
        extra_relationships="".join(
            packages.relationship(f"r{i}", "header", "h1.xml") for i in range(n)
        ),
    ),
}


@pytest.mark.parametrize("shape", SHAPES)
def test_four_times_the_file_is_four_times_the_work(
    shape: str, monkeypatch: pytest.MonkeyPatch
):
    small = _elements_visited(SHAPES[shape](100), monkeypatch)
    large = _elements_visited(SHAPES[shape](400), monkeypatch)
    assert small > 0
    assert large < 5 * small


def test_the_document_settings_are_looked_up_once(monkeypatch: pytest.MonkeyPatch):
    """Each lookup searches every relationship the document has."""

    lookups = 0
    real = DocumentPart.part_related_by

    def part_related_by(self: DocumentPart, reltype: str) -> Any:
        nonlocal lookups
        lookups += 1
        return real(self, reltype)

    monkeypatch.setattr(DocumentPart, "part_related_by", part_related_by)
    extract_text(packages.docx(section() * 50), kind="docx")
    assert lookups <= 1


# --- limits ---


@pytest.fixture
def refused(monkeypatch: pytest.MonkeyPatch) -> Callable[[bytes], None]:
    """Asserts that a file is refused without python-docx reading it."""

    calls: list[int] = []

    def document(*args: Any, **kwargs: Any) -> None:
        calls.append(1)
        raise AssertionError("docx.Document was called")

    monkeypatch.setattr(docx, "Document", document)

    def check(data: bytes) -> None:
        with pytest.raises(ValueError, match="could not parse docx document"):
            extract_text(data, kind="docx")
        assert calls == []

    return check


Refused = Callable[[bytes], None]


@pytest.mark.parametrize(
    ("limit", "value", "data"),
    [
        pytest.param(
            f"{LIMITS}.MAX_WORD_ELEMENTS",
            1_000,
            packages.docx("<w:p/>" * 1_000),
            id="elements",
        ),
        pytest.param(
            f"{PACKAGE_LIMITS}.MAX_XML_BYTES",
            10_000,
            packages.docx(paragraph("x" * 10_000)),
            id="unpacked XML",
        ),
        pytest.param(
            f"{PACKAGE_LIMITS}.MAX_PARTS",
            20,
            packages.docx("", parts={f"word/{n}.bin": b"" for n in range(20)}),
            id="parts",
        ),
        # python-docx searches a list of the parts for each relationship.
        pytest.param(
            f"{PACKAGE_LIMITS}.MAX_RELATIONSHIP_WORK",
            1_000,
            packages.docx(
                "",
                extra_relationships=packages.relationship("a", "b", "document.xml")
                * 300,
            ),
            id="relationships",
        ),
        # python-docx keeps about 1 KB for each, used or not.
        pytest.param(
            f"{PACKAGE_LIMITS}.MAX_PACKAGE_ENTRIES",
            100,
            packages.docx(
                "",
                extra_relationships='<Relationship Id="a" TargetMode="External"/>'
                * 100,
            ),
            id="package entries",
        ),
        pytest.param(
            f"{LIMITS}.MAX_WORD_DEPTH",
            100,
            packages.docx("<w:sdt>" * 100 + "</w:sdt>" * 100),
            id="nesting",
        ),
    ],
)
def test_the_size_of_the_package_is_limited(
    limit: str,
    value: int,
    data: bytes,
    refused: Refused,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(limit, value)
    refused(data)


def test_external_relationships_are_not_counted_as_work(
    monkeypatch: pytest.MonkeyPatch,
):
    """A document can hold thousands of links to web pages."""

    monkeypatch.setattr(f"{PACKAGE_LIMITS}.MAX_RELATIONSHIP_WORK", 1_000)
    links = "".join(
        f'<Relationship Id="l{n}" Type="t" Target="u" TargetMode="External"/>'
        for n in range(300)
    )
    data = packages.docx(paragraph(), extra_relationships=links)
    assert _read(data) == [("paragraph 1", "x")]


def test_a_doctype_in_a_part_python_docx_needs_is_refused():
    data = packages.edited(
        packages.docx(paragraph()),
        "word/document.xml",
        lambda xml: '<!DOCTYPE a [<!ENTITY b "c">]>' + xml,
    )
    with pytest.raises(ValueError, match="could not parse docx document"):
        extract_text(data, kind="docx")


def test_the_text_of_a_shared_header_is_limited(monkeypatch: pytest.MonkeyPatch):
    data = packages.docx(
        section(header_reference("h1")) * 10, headers={"h1": paragraph("x" * 100)}
    )
    monkeypatch.setattr(f"{LIMITS}.MAX_TEXT", 1_000)
    assert len(_read(data)) == 10
    monkeypatch.setattr(f"{LIMITS}.MAX_TEXT", 999)
    with pytest.raises(ValueError, match="text"):
        extract_text(data, kind="docx")


# --- text from the file stays out of messages ---


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(
            packages.docx(
                "", extra_relationships=packages.relationship("a", "b", "JANE.bin")
            ),
            id="part name",
        ),
        pytest.param(packages.docx("<w:JANE>"), id="XML"),
        pytest.param(
            packages.docx(section('<w:titlePg w:val="JANE"/>')), id="attribute"
        ),
        pytest.param(
            packages.docx(section(header_reference("JANE"))), id="relationship"
        ),
    ],
)
def test_an_error_holds_no_text_from_the_file(data: bytes):
    with pytest.raises(ValueError, match="could not parse docx") as caught:
        extract_text(data, kind="docx")
    assert "JANE" not in "".join(traceback.format_exception(caught.value))


# --- labels ---


def test_tables_are_numbered_by_the_first_paragraph_found_in_them():
    """So a table that opens the first cell of another comes before it."""

    inner = table(row(paragraph("inner")))
    body = (
        paragraph("before")
        + table(row(inner + paragraph("outer")), row(paragraph("a"), paragraph("b")))
        + paragraph("after")
        + table(row(paragraph("last")))
    )
    assert _read(packages.docx(body)) == [
        ("paragraph 1", "before"),
        ("table 1, row 1, cell 1", "inner"),
        ("table 2, row 1, cell 1", "outer"),
        ("table 2, row 2, cell 1", "a"),
        ("table 2, row 2, cell 2", "b"),
        ("paragraph 2", "after"),
        ("table 3, row 1, cell 1", "last"),
    ]


def test_empty_cells_rows_and_tables_count():
    empty = table(row(paragraph("")))
    body = empty + table(row(paragraph("")), row(paragraph(""), paragraph("x")))
    assert _read(packages.docx(body)) == [("table 2, row 2, cell 2", "x")]


def test_rows_and_cells_in_content_controls_read():
    """A repeating section holds whole rows. This refused the document."""

    body = table(
        row(paragraph("a")),
        control(row(paragraph("b")) + row(paragraph("c"))),
        f"<w:tr>{control(packages.cell(paragraph('d')))}"
        f"{packages.cell(paragraph('e'))}</w:tr>",
    )
    assert _read(packages.docx(body)) == [
        ("table 1, row 1, cell 1", "a"),
        ("table 1, row 2, cell 1", "b"),
        ("table 1, row 3, cell 1", "c"),
        ("table 1, row 4, cell 1", "d"),
        ("table 1, row 4, cell 2", "e"),
    ]


def test_every_kind_of_header_and_a_shared_one():
    body = (
        section(header_reference("h1") + header_reference("h2", "first"))
        + section(header_reference("h1") + "<w:titlePg/>")
        + section("<w:titlePg/>" + header_reference("h2", "first"))
        + "<w:sectPr/>"
    )
    headers = {
        "h1": paragraph("one") + table(row(paragraph("cell"))),
        "h2": paragraph("two"),
    }
    assert _read(packages.docx(body, headers=headers)) == [
        ("header 1", "one"),
        ("header 1, table 1, row 1, cell 1", "cell"),
        ("header 2", "one"),
        ("header 2, table 1, row 1, cell 1", "cell"),
        ("first-page header 3", "two"),
    ]


def test_footers_and_even_pages():
    document = docx.Document()
    document.settings.odd_and_even_pages_header_footer = True
    first = document.sections[0]
    first.different_first_page_header_footer = True
    for name in ("header", "footer"):
        getattr(first, name).paragraphs[0].text = name
        for kind in ("first_page", "even_page"):
            part = getattr(first, f"{kind}_{name}")
            part.paragraphs[0].text = f"{kind} {name}"
    out = io.BytesIO()
    document.save(out)
    assert _read(out.getvalue()) == [
        ("header 1", "header"),
        ("footer 1", "footer"),
        ("first-page header 1", "first_page header"),
        ("first-page footer 1", "first_page footer"),
        ("even-page header 1", "even_page header"),
        ("even-page footer 1", "even_page footer"),
    ]


def test_everything_python_docx_reads_as_text_is_read():
    """The walk reads runs itself, as python-docx's own search is quadratic."""

    run = (
        '<w:r><w:rPr><w:b/></w:rPr><w:t>a</w:t><w:tab/><w:t xml:space="preserve"> b'
        '</w:t><w:br/><w:t>c</w:t><w:br w:type="page"/><w:cr/><w:t>d</w:t>'
        "<w:noBreakHyphen/><w:t/><w:ptab/><w:t>e</w:t><w:instrText>no</w:instrText>"
        "</w:r>"
    )
    body = f"<w:p>{run}<w:hyperlink>{run}{run}</w:hyperlink>{run}</w:p>"
    data = packages.docx(body)
    expected = docx.Document(io.BytesIO(data)).paragraphs[0].text
    assert expected.count("a\t b\nc\nd-\te") == 4
    assert _read(data) == [("paragraph 1", expected)]


def _run(text: str) -> str:
    return f"<w:r><w:t>{text}</w:t></w:r>"


@pytest.mark.parametrize(
    "wrapped",
    [
        f'<w:ins w:id="1" w:author="A">{_run("943 476")}</w:ins>',
        f'<w:moveTo w:id="1" w:author="A">{_run("943 476")}</w:moveTo>',
        control(_run("943 476")),
        control(f"<w:hyperlink>{_run('943 476')}</w:hyperlink>"),
        f"<w:hyperlink><w:ins>{_run('943')}</w:ins>{_run(' 476')}</w:hyperlink>",
        f'<w:smartTag w:element="place">{_run("943 476")}</w:smartTag>',
        f'<w:customXml w:element="x">{_run("943 476")}</w:customXml>',
        f'<w:fldSimple w:instr="AUTHOR">{_run("943 476")}</w:fldSimple>',
        f'<w:dir w:val="ltr"><w:bdo w:val="ltr">{_run("943 476")}</w:bdo></w:dir>',
    ],
)
def test_text_python_docx_passes_over_in_a_paragraph_is_read(wrapped: str):
    data = packages.docx(f"<w:p>{_run('NHS ')}{wrapped}{_run(' 5919')}</w:p>")
    assert _read(data) == [("paragraph 1", "NHS 943 476 5919")]


def test_deleted_and_moved_away_text_is_not_read():
    deleted = '<w:del w:id="1"><w:r><w:delText>old</w:delText></w:r></w:del>'
    moved = f'<w:moveFrom w:id="2">{_run("gone")}</w:moveFrom>'
    data = packages.docx(f"<w:p>{_run('a')}{deleted}{moved}{_run('b')}</w:p>")
    assert _read(data) == [("paragraph 1", "ab")]


def test_a_text_box_in_a_control_is_read_once():
    box = (
        f"<w:r><w:pict><w:txbxContent>{paragraph('box')}</w:txbxContent></w:pict></w:r>"
    )
    data = packages.docx(f"<w:p>{_run('a')}{control(box)}</w:p>")
    assert _read(data) == [("paragraph 1", "a"), ("paragraph 2", "box")]


def test_a_picture_reads():
    out = io.BytesIO()
    document = docx.Document()
    document.add_paragraph("Before.")
    pixel = bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
        "0000000c49444154789c63606060000000040001f61738550000000049454e44ae426082"
    )
    document.add_picture(io.BytesIO(pixel))
    document.add_paragraph("After.")
    document.save(out)
    assert _read(out.getvalue()) == [
        ("paragraph 1", "Before."),
        ("paragraph 3", "After."),
    ]
