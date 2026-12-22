"""Check an Office file's parts before a parser is given them.

An Office file is a zip of XML parts. A file of a few KB can unpack to parts
that hold a parser for minutes, and one native call holds the GIL, so no thread
or timeout can stop it. The parts are read here first, by expat, and counted;
the parser is given a copy holding only what passed.

Every part is checked whatever its name, because the parsers find parts through
content types and relationships.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Mapping
from typing import IO
from xml.parsers import expat

MAX_PARTS = 5_000
# Of XML, over all parts. Pictures and other parts that are not XML are not
# parsed, and only the caller's limit on the whole package covers them.
MAX_XML_BYTES = 64 * 1024 * 1024
MAX_NAMESPACE = 255  # the parsers copy it for every element that uses it
# Relationships and content types, used or not: the parsers keep an object for
# each, of up to 1 KB. Every link in a document to a web page is one.
MAX_PACKAGE_ENTRIES = 200_000
# Relationships inside the package x parts: python-docx searches a list of the
# parts it has seen for each relationship. About a second at the limit.
MAX_RELATIONSHIP_WORK = 25_000_000

_CHUNK_BYTES = 64 * 1024
_PACKAGE_ENTRIES = ("Relationship", "Override", "Default")


class UnreadablePackage(ValueError):
    """The file is damaged, or would take too long to read. The message says
    which limit and never holds text from the file."""


class PartScan:
    """Reads the parts of one file and counts what costs a parser time."""

    def __init__(self, *, max_elements: int, max_depth: int) -> None:
        self._max_elements = max_elements
        self._max_depth = max_depth
        self._elements = 0
        self._bytes = 0
        self._package_entries = 0
        self._relationships = 0
        self._depth = 0
        self._parser = expat.ParserCreate()

    def read(self, part: IO[bytes]) -> bytes | None:
        """The part's content, or None if it is not well-formed XML or has a
        DOCTYPE, which no part of an Office file may (a picture in SVG can).
        Stops at the first limit it passes."""

        self._depth = 0
        # The separator xml.etree uses, so that both read a part alike.
        self._parser = parser = expat.ParserCreate(None, "}")
        parser.StartElementHandler = self.start
        parser.EndElementHandler = self.end
        parser.StartNamespaceDeclHandler = self._namespace
        parser.StartDoctypeDeclHandler = self._doctype
        chunks: list[bytes] = []
        try:
            while chunk := part.read(_CHUNK_BYTES):
                parser.Parse(chunk, False)
                self._bytes += len(chunk)
                if self._bytes > MAX_XML_BYTES:
                    raise UnreadablePackage("too large unpacked")
                chunks.append(chunk)
            parser.Parse(b"", True)
        except expat.ExpatError, _Doctype:
            return None
        return b"".join(chunks)

    def check_relationships(self, parts: int) -> None:
        if self._relationships * parts > MAX_RELATIONSHIP_WORK:
            raise UnreadablePackage("too many relationships")

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        self._depth += 1
        if self._depth > self._max_depth:
            raise UnreadablePackage("deep nesting")
        self._elements += 1
        if self._elements > self._max_elements:
            raise UnreadablePackage("too many elements")
        if tag.endswith(_PACKAGE_ENTRIES):
            self._package_entries += 1
            if self._package_entries > MAX_PACKAGE_ENTRIES:
                raise UnreadablePackage("too many relationships or content types")
            if tag.endswith("Relationship") and (
                attributes.get("TargetMode") != "External"
            ):
                self._relationships += 1

    def end(self, tag: str) -> None:
        self._depth -= 1

    def _doctype(self, *args: object) -> None:
        raise _Doctype

    def _namespace(self, prefix: str | None, uri: str | None) -> None:
        if uri and len(uri) > MAX_NAMESPACE:
            raise UnreadablePackage("a long namespace")


class _Doctype(Exception):
    pass


def checked_parts(data: bytes, scan: PartScan) -> dict[str, bytes | None]:
    """Every part of the package by name, None for one that is not XML."""

    parts: dict[str, bytes | None] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as source:
        infos = source.infolist()
        if len(infos) > MAX_PARTS:
            raise UnreadablePackage("too many parts")
        if len({info.filename for info in infos}) != len(infos):
            raise UnreadablePackage("two parts with one name")
        for info in infos:
            # zipfile reads no more of a part than the size declared here.
            with source.open(info) as part:
                parts[info.filename] = scan.read(part)
    scan.check_relationships(len(parts))
    return parts


def zipped(parts: Mapping[str, bytes]) -> io.BytesIO:
    copy = io.BytesIO()
    with zipfile.ZipFile(copy, "w") as target:
        for name, content in parts.items():
            target.writestr(name, content)
    copy.seek(0)
    return copy
