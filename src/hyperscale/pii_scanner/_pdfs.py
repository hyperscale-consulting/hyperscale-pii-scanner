"""Read the text of an untrusted PDF without letting it hold the process.

A PDF of a few KB can draw one form (a drawing that pages share) a million
times, or name one font on every page, and pypdf reads each again every time.
Each page's content, forms and fonts are added up here before pypdf reads them,
over the whole file, and the file is refused when the total passes the limit.

The sums follow the code of pypdf 7.1, which is why pyproject.toml holds it
there. Before allowing another minor version, read again:
``PageObject._extract_text`` and ``extract_xform_text`` (what is read, and how
often), ``Font.from_font_resource`` and ``_cmap.get_encoding`` (what a font
costs), and time the files in tests/test_pdfs.py at the full limit.
"""

from __future__ import annotations

import gc
import logging
import sys
from collections.abc import Generator
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from typing import cast

import pypdf
from pypdf import apply_configuration
from pypdf._cmap import get_encoding
from pypdf.generic import ArrayObject
from pypdf.generic import DictionaryObject
from pypdf.generic import StreamObject

from hyperscale.pii_scanner._packages import UnreadablePackage

# Work is counted in bytes of content, which take about a microsecond each.
# These are what other things cost by the same measure.
_STRING = 15  # each string shown, besides its bytes
_FORM = 150
_FONT = 100
_MAPPED_CHARACTER = 2
_UNREADABLE_FONT = 200_000  # as much as pypdf reads of one before it gives up
# A character may map to several (a ligature, say). Past this many, the text a
# page gives can be much longer than its content.
_ORDINARY_EXPANSION = 4
# Of fonts, by the same measure: about 80 MB for each million. pypdf keeps every
# font of a page, and of the forms open on it, until it has read them.
_MAX_HELD = 2_000_000
_MAX_RELEASED = 1_000_000


def silence_log() -> None:
    """pypdf's log messages can hold text from the file. Set again each time, in
    case the app has configured logging since."""

    logging.getLogger("pypdf").setLevel(logging.CRITICAL + 1)


def page_texts(reader: pypdf.PdfReader, max_work: int) -> Iterator[str]:
    """The text of each page. Raises ``UnreadablePackage``, or whatever pypdf
    does for a damaged file."""

    work = _Work(max_work)
    # pypdf passes over the forms after its own limit. The work limit refuses
    # the file instead.
    for page in reader.pages:
        with apply_configuration(xform_maximum_invocations_per_extraction=sys.maxsize):
            text = _Page(page, work).extract_text()
        # pypdf catches what is raised inside a form, and goes on.
        if work.refusal is not None:
            raise work.refusal
        yield text


class _Work:
    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._done = 0
        self.refusal: UnreadablePackage | None = None
        # By id, with the font itself so that no other object takes the id.
        self._fonts: dict[int, tuple[object, int, int]] = {}
        self._held = 0
        self._released = 0

    def _add(self, amount: int) -> None:
        self._done += amount
        if self._done > self._limit:
            raise UnreadablePackage("too much work to read")

    @contextmanager
    def reading(
        self, content: bytes, owner: DictionaryObject, extra: int = 0
    ) -> Generator[None]:
        """Adds ``content`` of a page or form, and the fonts ``owner`` names:
        pypdf reads every one of them, used or not."""

        if self.refusal is not None:
            raise self.refusal
        before = self._held
        try:
            try:
                self._add(extra)
                self._add_content(content, owner)
            except UnreadablePackage as exc:
                self.refusal = exc
                raise
            yield
        finally:
            self._released += self._held - before
            self._held = before
        if self._released > _MAX_RELEASED:
            # pypdf leaves them in reference cycles, and Python may not look for
            # those until there are hundreds of MB.
            gc.collect()
            self._released = 0

    def _add_content(self, content: bytes, owner: DictionaryObject) -> None:
        strings = content.count(b"(") + content.count(b"<")
        self._add(len(content) + _STRING * strings)
        resources = _resolved(owner.get_inherited("/Resources"))
        fonts = _entry(resources, "/Font")
        longest = 1
        if isinstance(fonts, DictionaryObject):
            for name in fonts:
                longest = max(longest, self._add_font(_entry(fonts, name)))
        self._add(len(content) * (longest // _ORDINARY_EXPANSION))

    def _add_font(self, font: object) -> int:
        """Returns the most characters that one character of the font maps to."""

        if id(font) not in self._fonts:
            size = _FONT + _parts_size(font)
            self._add(size)
            mapped, longest = _mapping(font)
            self._fonts[id(font)] = (font, size + mapped, longest)
        _, size, longest = self._fonts[id(font)]
        self._add(size)
        self._held += size
        if self._held > _MAX_HELD:
            raise UnreadablePackage("too many large fonts on a page")
        return longest


class _Page(pypdf.PageObject):
    """A page that adds up its work before pypdf does it."""

    def __init__(self, page: pypdf.PageObject, work: _Work) -> None:
        super().__init__(page.pdf)
        self.indirect_reference = page.indirect_reference
        self.update(page)
        self._work = work

    def extract_text(self, *args: Any, **kwargs: Any) -> str:
        contents = self.get_contents()
        content = contents.get_data() if contents is not None else b""
        with self._work.reading(content, self):
            return super().extract_text(*args, **kwargs)

    def extract_xform_text(self, xform: Any, *args: Any, **kwargs: Any) -> str:
        with self._work.reading(xform.get_data(), xform, _FORM):
            return super().extract_xform_text(xform, *args, **kwargs)


def _resolved(value: Any) -> object:
    return value.get_object() if value is not None else None


def _entry(value: object, key: str) -> object:
    if not isinstance(value, DictionaryObject):
        return None
    return _resolved(cast("Any", value).get(key))


def _size(value: object) -> int:
    if isinstance(value, StreamObject):
        return len(value.get_data())
    if isinstance(value, ArrayObject | DictionaryObject):
        return len(cast("ArrayObject", value))
    return 0


def _parts_size(font: object) -> int:
    """The size of everything pypdf reads in full for each use of ``font``."""

    descendants = _entry(font, "/DescendantFonts")
    descendant = None
    if isinstance(descendants, ArrayObject) and descendants:
        if len(descendants) > 1:  # the format allows one; pypdf reads them all
            raise UnreadablePackage("a font with more than one descendant")
        descendant = _resolved(descendants[0])
    size = _size(_entry(font, "/ToUnicode"))
    size += _size(_entry(_entry(font, "/Encoding"), "/Differences"))
    size += _size(_entry(font, "/CharProcs")) + _size(_entry(font, "/FontBBox"))
    size += _widths(_entry(descendant, "/W"))
    for descriptor in (
        _entry(font, "/FontDescriptor"),
        _entry(descendant, "/FontDescriptor"),
    ):
        size += _size(_entry(descriptor, "/FontBBox"))
        # Parsed once, then only hashed.
        size += _size(_entry(descriptor, "/FontFile")) // 100
        size += _size(_entry(descriptor, "/FontFile3")) // 100
    return size


def _widths(widths: object) -> int:
    """How many characters a /W array gives a width: ``first [width ...]`` or
    ``first last width``. About, for one that is neither."""

    if not isinstance(widths, ArrayObject):
        return 0
    count = len(widths)
    previous: object = None
    for item in widths:
        value = _resolved(item)
        if isinstance(value, ArrayObject):
            count += len(value)
        elif isinstance(value, int | float) and isinstance(previous, int | float):
            count += max(0, int(value) - int(previous))
        previous = value
    return count


def _mapping(font: object) -> tuple[int, int]:
    """The work of a font's character map, and the most characters it gives for
    one."""

    if not isinstance(font, DictionaryObject):
        return 0, 1
    try:
        encoding, characters = get_encoding(font)
    except Exception:
        return _UNREADABLE_FONT, 1  # and what pypdf does with it is unchanged
    texts = [*characters.values()]
    if isinstance(encoding, dict):
        texts += encoding.values()
    longest = max((len(text) for text in texts), default=1)
    return _MAPPED_CHARACTER * len(characters), longest
