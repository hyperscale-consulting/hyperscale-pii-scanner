import io
import zipfile
from pathlib import Path
from typing import Literal

import docx
import openpyxl
import pytest

from hyperscale.pii_scanner import HitKind
from hyperscale.pii_scanner import scan
from hyperscale.pii_scanner.documents import extract_text
from hyperscale.pii_scanner.documents import ExtractedText
from hyperscale.pii_scanner.documents import Segment
from hyperscale.pii_scanner.testing import pdf_bytes


def _docx(
    paragraphs: list[str],
    table: list[list[str]] | None = None,
    header: str | None = None,
) -> bytes:
    document = docx.Document()
    for p in paragraphs:
        document.add_paragraph(p)
    if table:
        t = document.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, value in enumerate(row):
                t.cell(r, c).text = value
    if header is not None:
        document.sections[0].header.paragraphs[0].text = header
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _xlsx(cells: dict[str, dict[str, str | int]]) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for sheet, values in cells.items():
        ws = wb.active if first else wb.create_sheet()
        assert ws is not None
        ws.title = sheet
        first = False
        for ref, value in values.items():
            ws[ref] = value
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_docx_paragraphs_tables_and_headers_get_labels():
    data = _docx(
        ["Intro.", "", "Jane Smith attended."],
        table=[["Name", "Town"], ["Bob Jones", "Leeds"]],
        header="Case ZC24C50123",
    )
    doc = extract_text(data, kind="docx")
    assert doc.locate(doc.text.index("Jane Smith")) == "paragraph 3"
    assert doc.locate(doc.text.index("Bob Jones")) == "table 1, row 2, cell 1"
    assert doc.locate(doc.text.index("Leeds")) == "table 1, row 2, cell 2"
    assert doc.locate(doc.text.index("ZC24C50123")) == "header 1"
    assert "\n\n" not in doc.text  # empty paragraphs are skipped


def test_xlsx_cells_get_sheet_and_coordinate_labels():
    data = _xlsx(
        {
            "Results": {"A1": "Patient", "B20": "Jane Smith", "C3": 42},
            "Notes": {"A1": "Harrogate"},
        }
    )
    doc = extract_text(data, kind="xlsx")
    assert doc.locate(doc.text.index("Jane Smith")) == "sheet Results, cell B20"
    assert doc.locate(doc.text.index("42")) == "sheet Results, cell C3"
    assert doc.locate(doc.text.index("Harrogate")) == "sheet Notes, cell A1"


def test_hits_map_back_to_locations():
    doc = extract_text(
        _docx(["Nothing here.", "NHS number 943 476 5919."]), kind="docx"
    )
    hits = scan(doc.text)
    nhs = next(h for h in hits if h.kind == HitKind.NHS_NUMBER)
    assert doc.locate(nhs.start) == "paragraph 2"


def test_extract_handles_empty_documents():
    assert extract_text(_docx([]), kind="docx") == ExtractedText(text="", segments=())
    header_only = extract_text(_docx([], header="only header"), kind="docx")
    assert header_only.segments == (Segment(0, 11, "header 1"),)
    assert extract_text(_xlsx({"Empty": {}}), kind="xlsx") == ExtractedText(
        text="", segments=()
    )


def test_locate_separator_offset_maps_to_preceding_segment_and_rejects_out_of_range():
    doc = extract_text(_docx(["One", "Two"]), kind="docx")
    assert doc.text == "One\nTwo"
    assert doc.locate(3) == "paragraph 1"
    with pytest.raises(ValueError):
        doc.locate(99)
    with pytest.raises(ValueError):
        doc.locate(-1)


def test_path_input(tmp_path: Path):
    path = tmp_path / "x.docx"
    path.write_bytes(_docx(["Hello"]))
    assert extract_text(path, kind="docx").text == "Hello"
    assert extract_text(str(path), kind="docx").text == "Hello"


def test_rejects_unknown_kind_and_non_zip_and_oversize(monkeypatch: pytest.MonkeyPatch):
    with pytest.raises(ValueError, match="kind"):
        extract_text(b"x", kind="odt")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="zip"):
        extract_text(b"not a zip file", kind="docx")
    monkeypatch.setattr("hyperscale.pii_scanner.documents.MAX_BYTES", 10)
    with pytest.raises(ValueError, match="larger"):
        extract_text(_docx(["Hello"]), kind="docx")


def test_rejects_zip_bombs_by_declared_size(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("hyperscale.pii_scanner.documents.MAX_UNCOMPRESSED_BYTES", 100)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "0" * 10_000)
    with pytest.raises(ValueError, match="uncompressed"):
        extract_text(buf.getvalue(), kind="docx")


def test_corrupt_document_raises_value_error():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("hello.txt", "not a document")
    with pytest.raises(ValueError, match="could not parse"):
        extract_text(buf.getvalue(), kind="docx")
    with pytest.raises(ValueError, match="could not parse"):
        extract_text(buf.getvalue(), kind="xlsx")


@pytest.mark.parametrize("kind", ["docx", "xlsx"])
def test_a_zip_with_a_damaged_directory_raises_value_error(
    kind: Literal["docx", "xlsx"],
):
    data = _docx(["Hello"]).replace(b"PK\x01\x02", b"PK\x00\x00")
    with pytest.raises(ValueError, match="could not parse"):
        extract_text(data, kind=kind)


def test_openpyxl_uses_defusedxml():
    import openpyxl.xml

    assert openpyxl.xml.DEFUSEDXML is True


def test_docx_first_page_header_header_table_content_control_and_nested_table():
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    from docx.oxml.ns import qn
    from docx.shared import Inches

    document = docx.Document()
    document.add_paragraph("Body one.")
    section = document.sections[0]
    section.different_first_page_header_footer = True
    section.first_page_header.paragraphs[0].text = "Patient: Jane Smith"
    header_table = section.header.add_table(rows=1, cols=1, width=Inches(2))
    header_table.cell(0, 0).text = "Letterhead: Bob Jones"
    outer = document.add_table(rows=1, cols=1)
    inner = outer.cell(0, 0).add_table(rows=1, cols=1)
    inner.cell(0, 0).text = "Nested: Priya Nair"
    sdt = parse_xml(
        f"<w:sdt {nsdecls('w')}><w:sdtContent><w:p><w:r><w:t>"
        "Control: Tom Reed</w:t></w:r></w:p></w:sdtContent></w:sdt>"
    )
    body = document.element.find(qn("w:body"))
    assert body is not None
    body.insert(len(body) - 1, sdt)
    buf = io.BytesIO()
    document.save(buf)
    doc = extract_text(buf.getvalue(), kind="docx")
    assert doc.locate(doc.text.index("Jane Smith")) == "first-page header 1"
    assert doc.locate(doc.text.index("Bob Jones")) == "header 1, table 1, row 1, cell 1"
    assert "Priya Nair" in doc.text
    assert doc.locate(doc.text.index("Tom Reed")) == "paragraph 2"


def test_docx_linked_headers_and_merged_cells_are_not_duplicated():
    document = docx.Document()
    document.sections[0].header.paragraphs[0].text = "Shared header Jane Smith"
    document.add_paragraph("First section.")
    document.add_section()
    document.add_paragraph("Second section.")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "Merged Bob Jones"
    buf = io.BytesIO()
    document.save(buf)
    doc = extract_text(buf.getvalue(), kind="docx")
    assert doc.text.count("Jane Smith") == 1
    assert doc.text.count("Bob Jones") == 1


def test_pdf_pages_get_page_labels():
    doc = extract_text(
        pdf_bytes(["Intro.", "Jane Smith attended.", "Bob Jones, Leeds"]), kind="pdf"
    )
    assert doc.locate(doc.text.index("Jane Smith")) == "page 2"
    assert doc.locate(doc.text.index("Leeds")) == "page 3"
    assert doc.pages_without_text == ()


def test_pdf_reports_pages_without_text_and_skips_them_in_segments():
    doc = extract_text(pdf_bytes(["Report.", None, "   ", "End."]), kind="pdf")
    assert doc.pages_without_text == (2, 3)
    assert [s.label for s in doc.segments] == ["page 1", "page 4"]


def test_pdf_all_pages_without_text():
    doc = extract_text(pdf_bytes([None, None]), kind="pdf")
    assert doc.text == ""
    assert doc.pages_without_text == (1, 2)


def test_pdf_hits_map_back_to_pages():
    doc = extract_text(pdf_bytes(["Cover.", "NHS number 943 476 5919"]), kind="pdf")
    nhs = next(h for h in scan(doc.text) if h.kind == HitKind.NHS_NUMBER)
    assert doc.locate(nhs.start) == "page 2"


def test_pdf_rejects_non_pdf_bytes_encrypted_and_too_many_pages(
    monkeypatch: pytest.MonkeyPatch,
):
    with pytest.raises(ValueError, match="not a PDF"):
        extract_text(_docx(["x"]), kind="pdf")
    with pytest.raises(ValueError, match="encrypted"):
        extract_text(pdf_bytes(["x"], password="p"), kind="pdf")
    monkeypatch.setattr("hyperscale.pii_scanner.documents.MAX_PDF_PAGES", 2)
    with pytest.raises(ValueError, match="pages"):
        extract_text(pdf_bytes(["a", "b", "c"]), kind="pdf")


def test_docx_and_xlsx_have_no_pages_without_text():
    assert extract_text(_docx(["x"]), kind="docx").pages_without_text == ()
    assert extract_text(_xlsx({"S": {"A1": "x"}}), kind="xlsx").pages_without_text == ()


def _aes_pdf(user_password: str) -> bytes:
    from pypdf import PdfReader
    from pypdf import PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_bytes(["Jane Smith"]))))
    writer.encrypt(user_password=user_password, owner_password="o", algorithm="AES-256")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_pdf_aes_with_empty_user_password_is_read():
    doc = extract_text(_aes_pdf(""), kind="pdf")
    assert "Jane Smith" in doc.text


def test_pdf_aes_with_password_is_refused_as_encrypted():
    with pytest.raises(ValueError, match="encrypted"):
        extract_text(_aes_pdf("secret"), kind="pdf")


def test_pdf_page_with_no_letters_or_digits_counts_as_without_text():
    doc = extract_text(pdf_bytes(["Report.", "...", "- -"]), kind="pdf")
    assert doc.pages_without_text == (2, 3)


def test_pdf_content_budget_bounds_the_work(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("hyperscale.pii_scanner.documents.MAX_PDF_CONTENT_BYTES", 100)
    with pytest.raises(ValueError, match="content"):
        extract_text(pdf_bytes(["a" * 40, "b" * 40, "c" * 40]), kind="pdf")
