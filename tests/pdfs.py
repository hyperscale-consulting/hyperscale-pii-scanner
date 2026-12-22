"""Hand-written PDFs, for shapes ``testing.pdf_bytes`` does not make."""

import zlib
from collections.abc import Sequence

HELVETICA = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"


def stream(content: str, entries: str = "") -> bytes:
    data = zlib.compress(content.encode("latin-1"), 9)
    head = f"<< {entries} /Filter /FlateDecode /Length {len(data)} >>\nstream\n"
    return head.encode("latin-1") + data + b"\nendstream"


def show(text: str, font: str = "F1") -> str:
    return f"BT /{font} 12 Tf 72 720 Td ({text}) Tj ET"


def form(content: str, resources: str = "") -> bytes:
    return stream(
        content,
        "/Type /XObject /Subtype /Form /BBox [0 0 612 792] "
        f"/Resources << {resources} >>",
    )


def character_map(entries: str) -> bytes:
    return stream(f"begincmap\n{entries}\nendcmap")


def mapped_font(to_unicode: int) -> str:
    """A font that takes its characters from the map in object ``to_unicode``."""

    return (
        "<< /Type /Font /Subtype /Type0 /BaseFont /X /Encoding /Identity-H "
        f"/ToUnicode {to_unicode} 0 R >>"
    )


def pdf(
    contents: Sequence[str], resources: str, objects: Sequence[str | bytes] = ()
) -> bytes:
    """A page for each of ``contents``, all with ``resources``. ``objects`` are
    numbered from 10. Pages with equal contents share one stream."""

    numbered: dict[int, bytes] = {
        10 + i: o.encode("latin-1") if isinstance(o, str) else o
        for i, o in enumerate(objects)
    }
    free = 10 + len(objects)
    shared: dict[str, int] = {}
    for content in contents:
        if content not in shared:
            shared[content] = free
            numbered[free] = stream(content)
            free += 1
    kids: list[str] = []
    for content in contents:
        numbered[free] = (
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << {resources} >> /Contents {shared[content]} 0 R >>"
        ).encode("latin-1")
        kids.append(f"{free} 0 R")
        free += 1
    numbered[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    numbered[2] = (
        f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()
    )
    out = bytearray(b"%PDF-1.4\n")
    xref = b"xref\n"
    for number in sorted(numbered):
        xref += b"%d 1\n%010d 00000 n \n" % (number, len(out))
        out += b"%d 0 obj\n" % number + numbered[number] + b"\nendobj\n"
    start = len(out)
    out += xref + b"trailer\n<< /Size %d /Root 1 0 R >>\n" % free
    return bytes(out + b"startxref\n%d\n%%%%EOF\n" % start)
