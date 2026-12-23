"""What a crafted PDF can make pypdf do, and what its log may hold."""

import gc
import importlib.metadata
import logging

import pytest
from pypdf.generic._font import Font

from hyperscale.pii_scanner import documents
from hyperscale.pii_scanner.documents import extract_text
from tests import pdfs

HELVETICA = f"/Font << /F1 {pdfs.HELVETICA} >>"
WIDE_MAP = "beginbfrange\n<0000> <EA60> <0000>\nendbfrange"


def _nested_forms(depth: int, times: int) -> bytes:
    """``times`` to the power of ``depth`` forms on one page."""

    objects = [pdfs.form(pdfs.show("a"), HELVETICA)]
    for i in range(depth - 1):
        objects.append(
            pdfs.form("/X Do " * times, f"/XObject << /X {10 + i} 0 R >>"),
        )
    return pdfs.pdf(["/X Do " * times], f"/XObject << /X {9 + depth} 0 R >>", objects)


def _mapped(entries: str, *, pages: int = 1, names: int = 1, text: str = "ab") -> bytes:
    fonts = " ".join(f"/F{i} 11 0 R" for i in range(1, names + 1))
    return pdfs.pdf(
        [pdfs.show(text)] * pages,
        f"/Font << {fonts} >>",
        [pdfs.character_map(entries), pdfs.mapped_font(10)],
    )


def _simple_font(entries: str, text: str = "a") -> bytes:
    font = f"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica {entries} >>"
    return pdfs.pdf([pdfs.show(text)], f"/Font << /F1 {font} >>")


CRAFTED = {
    "forms in forms": _nested_forms(3, 12),
    "a large form drawn often": pdfs.pdf(
        ["/X Do " * 50],
        "/XObject << /X 10 0 R >>",
        [pdfs.form("0 0 Td\n" * 1_000 + pdfs.show("a"), HELVETICA)],
    ),
    "a large map on many pages": _mapped(WIDE_MAP, pages=3),
    "a large map under many names": _mapped(WIDE_MAP, names=3),
    "a map of lines that do not parse": _mapped(
        "beginbfchar\n" + "<zz>\n" * 50_000 + "endbfchar"
    ),
    "a map past pypdf's limit": _mapped(
        "beginbfrange\n<000000> <0FFFFF> <0000>\nendbfrange"
    ),
    "one character that maps to many": _mapped(
        f"beginbfchar\n<6162> <{'0061' * 250}>\nendbfchar", text="ab" * 2_000
    ),
    "a long glyph name": _simple_font(
        f"/Encoding << /Differences [97 /{'x' * 2_000}] >>", "a" * 1_000
    ),
    "many short strings": pdfs.pdf(
        ["BT /F1 9 Tf " + "()'" * 10_000 + " ET"], HELVETICA
    ),
    "many fonts": pdfs.pdf(
        [pdfs.show("a")],
        "/Font << " + " ".join(f"/F{i} {pdfs.HELVETICA}" for i in range(2_000)) + " >>",
    ),
}


@pytest.mark.parametrize("shape", CRAFTED)
def test_the_work_of_a_pdf_is_limited(shape: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(documents, "MAX_PDF_WORK", 100_000, raising=False)
    with pytest.raises(ValueError, match="too much work"):
        extract_text(CRAFTED[shape], kind="pdf")


def test_the_work_limit_covers_the_whole_file(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(documents, "MAX_PDF_WORK", 100_000, raising=False)
    page = "BT /F1 9 Tf " + "(a) Tj " * 1_000 + "ET"
    assert extract_text(pdfs.pdf([page], HELVETICA), kind="pdf").text
    with pytest.raises(ValueError, match="too much work"):
        extract_text(pdfs.pdf([page] * 10, HELVETICA), kind="pdf")


def test_a_font_naming_one_descendant_many_times_is_refused():
    font = (
        "<< /Type /Font /Subtype /Type0 /BaseFont /X /Encoding /Identity-H "
        f"/DescendantFonts [{'10 0 R ' * 50}] >>"
    )
    widths = "<< /Type /Font /Subtype /CIDFontType2 /W [0 60000 500] >>"
    data = pdfs.pdf([pdfs.show("ab")], f"/Font << /F1 {font} >>", [widths])
    with pytest.raises(ValueError, match="more than one descendant"):
        extract_text(data, kind="pdf")


def test_a_refusal_inside_a_form_is_not_lost():
    """pypdf catches whatever a form raises, and goes on without its text."""

    font = (
        "<< /Type /Font /Subtype /Type0 /BaseFont /X /Encoding /Identity-H "
        "/DescendantFonts [<< >> << >>] >>"
    )
    data = pdfs.pdf(
        [f"{pdfs.show('page')} /X Do"],
        f"{HELVETICA} /XObject << /X 10 0 R >>",
        [pdfs.form(pdfs.show("ab"), f"/Font << /F1 {font} >>")],
    )
    with pytest.raises(ValueError, match="more than one descendant"):
        extract_text(data, kind="pdf")


def test_the_fonts_a_page_holds_at_once_are_limited():
    # Each name of a font gets its own copy of the map, of about 10 MB here.
    with pytest.raises(ValueError, match="too many large fonts"):
        extract_text(_mapped(WIDE_MAP, names=20), kind="pdf")


def test_the_fonts_of_earlier_pages_are_let_go():
    """pypdf leaves them in reference cycles."""

    data = _mapped(WIDE_MAP, pages=20)
    gc.collect()
    gc.disable()
    try:
        extract_text(data, kind="pdf")
        left = [f for f in gc.get_objects() if isinstance(f, Font)]
    finally:
        gc.enable()
    assert sum(len(font.character_map) > 1_000 for font in left) < 12


def test_text_in_forms_and_mapped_fonts_reads():
    data = pdfs.pdf(
        [f"{pdfs.show('page')} /X Do", pdfs.show("ab", "F2")],
        f"/Font << /F1 {pdfs.HELVETICA} /F2 11 0 R >> /XObject << /X 12 0 R >>",
        [
            pdfs.character_map("beginbfchar\n<6162> <00480069>\nendbfchar"),
            pdfs.mapped_font(10),
            pdfs.form(pdfs.show("inside"), HELVETICA),
        ],
    )
    doc = extract_text(data, kind="pdf")
    assert [s.label for s in doc.segments] == ["page 1", "page 2"]
    assert doc.text.split() == ["page", "inside", "Hi"]


def test_no_form_is_passed_over():
    # pypdf stops at 5,000 on a page, and says so only in its log.
    data = pdfs.pdf(
        ["/X Do " * 5_001 + "/Y Do"],
        "/XObject << /X 10 0 R /Y 11 0 R >>",
        [pdfs.form("n"), pdfs.form(pdfs.show("last"), HELVETICA)],
    )
    assert extract_text(data, kind="pdf").text == "last"


def test_pypdf_logs_nothing_from_the_file(caplog: pytest.LogCaptureFixture):
    data = _simple_font("/Encoding /SECRET")
    with caplog.at_level(logging.DEBUG, logger="pypdf"):
        extract_text(data, kind="pdf")
    assert "SECRET" not in caplog.text


def test_pypdf_is_a_version_the_limits_were_checked_against():
    # See the note at the top of _pdfs.py before changing this.
    assert importlib.metadata.version("pypdf").startswith("7.2.")
