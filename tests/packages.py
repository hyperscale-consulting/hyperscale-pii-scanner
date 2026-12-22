"""Hand-written .xlsx and .docx packages: the writers in openpyxl and
python-docx cannot produce the malformed files these tests need."""

import io
import zipfile
from collections.abc import Callable
from collections.abc import Mapping

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006"
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_OFFICE = "application/vnd.openxmlformats-officedocument"

TYPES = "[Content_Types].xml"
BOOK = "xl/workbook.xml"
BOOK_RELS = "xl/_rels/workbook.xml.rels"
STYLES = "xl/styles.xml"
STRINGS = "xl/sharedStrings.xml"
SHEET = "xl/worksheets/sheet1.xml"
SHEET2 = "xl/worksheets/sheet2.xml"

Parts = Mapping[str, str | bytes]


def zipped(parts: Parts) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in parts.items():
            archive.writestr(name, body)
    return out.getvalue()


def edited(data: bytes, part: str, change: Callable[[str], str]) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as source:
        parts = {name: source.read(name) for name in source.namelist()}
    changed = change(parts[part].decode()).encode()
    assert changed != parts[part]
    return zipped({**parts, part: changed})


def _override(name: str, kind: str) -> str:
    return f'<Override PartName="/{name}" ContentType="{_OFFICE}.{kind}+xml"/>'


def relationship(id_: str, type_: str, target: str) -> str:
    return f'<Relationship Id="{id_}" Type="{REL}/{type_}" Target="{target}"/>'


def relationships(items: str) -> str:
    return f'<Relationships xmlns="{PKG}/relationships">{items}</Relationships>'


# --- Excel ---


def styles(
    formats: str = "",
    *,
    xfs: str = '<xf numFmtId="164"/>',
    fonts: str = "<font/>",
    cell_styles: str = '<cellStyle name="Normal" xfId="0" builtinId="0"/>',
) -> str:
    return (
        f'<styleSheet xmlns="{MAIN}"><numFmts>{formats}</numFmts>'
        f"<fonts>{fonts}</fonts><fills><fill><patternFill/></fill></fills>"
        "<borders><border/></borders><cellStyleXfs><xf/></cellStyleXfs>"
        f"<cellXfs>{xfs}</cellXfs><cellStyles>{cell_styles}</cellStyles></styleSheet>"
    )


def number_format(code: str, number: int = 164) -> str:
    return f'<numFmt numFmtId="{number}" formatCode="{code}"/>'


FIRST = '<sheet name="One" sheetId="1" r:id="rId1"/>'
SECOND = '<sheet name="Two" sheetId="2" r:id="rId2"/>'


def book(names: str = "", *, sheets: str = FIRST + SECOND, extra: str = "") -> str:
    return (
        f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>{sheets}</sheets>'
        f"{extra}<definedNames>{names}</definedNames></workbook>"
    )


def defined_name(name: str, text: str, attributes: str = 'localSheetId="0"') -> str:
    return f'<definedName name="{name}" {attributes}>{text}</definedName>'


BOOK_RELATIONSHIPS = (
    relationship("rId1", "worksheet", "worksheets/sheet1.xml")
    + relationship("rId2", "worksheet", "worksheets/sheet2.xml")
    + relationship("rId3", "sharedStrings", "sharedStrings.xml")
    + relationship("rId4", "styles", "styles.xml")
)


def text_cell(text: str, attributes: str = "") -> str:
    return f'<c t="str" {attributes}><v>{text}</v></c>'


def sheet(
    rows: str = "", *, before: str = "", after: str = "", attributes: str = ""
) -> str:
    return (
        f'<worksheet xmlns="{MAIN}"{attributes}>{before}<sheetData>'
        f"<row>{text_cell('first')}</row>{rows}</sheetData>{after}</worksheet>"
    )


def xlsx(parts: Parts | None = None) -> bytes:
    """A workbook of two sheets, whose only cells read "first" and "second".
    ``parts`` replaces or adds parts by name."""

    return zipped(
        {
            TYPES: (
                f'<Types xmlns="{PKG}/content-types">'
                '<Default Extension="xml" ContentType="application/xml"/>'
                + _override(BOOK, "spreadsheetml.sheet.main")
                + _override(SHEET, "spreadsheetml.worksheet")
                + _override(SHEET2, "spreadsheetml.worksheet")
                + _override(STRINGS, "spreadsheetml.sharedStrings")
                + _override(STYLES, "spreadsheetml.styles")
                + "</Types>"
            ),
            BOOK: book(),
            BOOK_RELS: relationships(BOOK_RELATIONSHIPS),
            STYLES: styles(),
            STRINGS: f'<sst xmlns="{MAIN}"><si><t>shared</t></si></sst>',
            SHEET: sheet(),
            SHEET2: sheet().replace("first", "second"),
            **(parts or {}),
        }
    )


# --- Word ---


def paragraph(text: str = "x") -> str:
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def cell(content: str) -> str:
    return f"<w:tc>{content}</w:tc>"


def row(*cells: str) -> str:
    return "<w:tr>" + "".join(cell(c) for c in cells) + "</w:tr>"


def table(*rows: str) -> str:
    return f"<w:tbl>{''.join(rows)}</w:tbl>"


def control(content: str) -> str:
    return f"<w:sdt><w:sdtContent>{content}</w:sdtContent></w:sdt>"


def section(references: str = "") -> str:
    """The last paragraph of a section, holding its properties."""

    return f"<w:p><w:pPr><w:sectPr>{references}</w:sectPr></w:pPr></w:p>"


def header_reference(id_: str, type_: str = "default") -> str:
    return f'<w:headerReference w:type="{type_}" r:id="{id_}"/>'


def docx(
    body: str,
    *,
    headers: Mapping[str, str] | None = None,
    extra_relationships: str = "",
    parts: Parts | None = None,
) -> bytes:
    """A document with ``body``, and a header part for each of ``headers``, by
    relationship id."""

    headers = headers or {}
    word = "wordprocessingml"
    return zipped(
        {
            TYPES: (
                f'<Types xmlns="{PKG}/content-types">'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Default Extension="bin" ContentType="application/octet-stream"/>'
                + _override("word/document.xml", f"{word}.document.main")
                + "".join(_override(f"word/{h}.xml", f"{word}.header") for h in headers)
                + "</Types>"
            ),
            "_rels/.rels": relationships(
                relationship("r1", "officeDocument", "word/document.xml")
            ),
            "word/_rels/document.xml.rels": relationships(
                "".join(relationship(h, "header", f"{h}.xml") for h in headers)
                + extra_relationships
            ),
            "word/document.xml": (
                f'<w:document xmlns:w="{WORD}" xmlns:r="{REL}">'
                f"<w:body>{body}</w:body></w:document>"
            ),
            **{
                f"word/{h}.xml": f'<w:hdr xmlns:w="{WORD}">{content}</w:hdr>'
                for h, content in headers.items()
            },
            **(parts or {}),
        }
    )
